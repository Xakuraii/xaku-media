"""Local media thumbnail generation and disk caching using Pillow and FFmpeg."""

import io
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from ..core.config import default_config
from ..core.logging import get_logger
from ..exceptions.base import MediaProcessingError
from .ffmpeg import find_ffmpeg

logger = get_logger("processor.thumbnail")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
# Bound concurrent FFmpeg thumbnail extractions so scrolling grids never starve RPC workers
_THUMBNAIL_FFMPEG_SEM = threading.BoundedSemaphore(3)


def _unique_temp_webp(output_path: Path) -> Path:
    return output_path.with_name(
        f"{output_path.stem}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp.webp"
    )


def _atomic_replace(src: Path, dst: Path) -> None:
    for attempt in range(6):
        try:
            src.replace(dst)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.02 * (attempt + 1))


def get_cached_thumbnail_path(item_id: str) -> Path:
    """Return the deterministic cache path for a media item's thumbnail."""
    default_config.thumbnails_dir.mkdir(parents=True, exist_ok=True)
    safe_id = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in item_id)
    return default_config.thumbnails_dir / f"{safe_id}.webp"


def generate_image_thumbnail(
    image_path: Path,
    output_path: Path,
    max_size: tuple[int, int] = (360, 360),
    quality: int = 85,
) -> Path:
    """Generate a lightweight WebP thumbnail from an existing local image using Pillow."""
    if not image_path.exists():
        raise FileNotFoundError(f"Source image '{image_path}' not found.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_output = _unique_temp_webp(output_path)

    try:
        with Image.open(image_path) as img:
            # Handle orientation if present in EXIF
            try:
                from PIL import ImageOps

                img = ImageOps.exif_transpose(img)
            except Exception:
                pass

            # Convert to RGB or RGBA depending on transparency
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                thumb = img.convert("RGBA")
            else:
                thumb = img.convert("RGB")

            thumb.thumbnail(max_size, Image.Resampling.LANCZOS)
            thumb.save(temp_output, format="WEBP", quality=quality, method=4)

        _atomic_replace(temp_output, output_path)
        size = output_path.stat().st_size
        logger.info(f"Generated image thumbnail: {output_path} ({size} bytes)")
        return output_path
    except Exception as err:
        if temp_output.exists():
            temp_output.unlink(missing_ok=True)
        if isinstance(err, FileNotFoundError):
            raise
        msg = f"Failed to generate image thumbnail for '{image_path}': {err}"
        raise MediaProcessingError(msg) from err


def generate_video_thumbnail(
    video_path: Path,
    output_path: Path,
    timestamp_sec: float = 1.0,
    max_width: int = 480,
    quality: int = 85,
) -> Path:
    """Extract a representative video frame and encode as a WebP thumbnail using FFmpeg."""
    if not video_path.exists():
        raise FileNotFoundError(f"Source video '{video_path}' not found.")

    ffmpeg_bin = find_ffmpeg()
    if not ffmpeg_bin:
        raise MediaProcessingError("FFmpeg binary is required to generate video thumbnails.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_output = _unique_temp_webp(output_path)

    # Command: seek to timestamp, grab 1 frame (skip audio/subtitles, normalize SAR & 10-bit)
    cmd = [
        str(ffmpeg_bin),
        "-y",
        "-threads",
        "2",
        "-ss",
        f"{max(0.0, timestamp_sec):.2f}",
        "-i",
        str(video_path),
        "-an",
        "-sn",
        "-dn",
        "-vframes",
        "1",
        "-vf",
        f"scale='min({max_width},iw)':-2,setsar=1,format=yuv420p",
        "-q:v",
        str(quality),
        str(temp_output),
    ]
    run_kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "check": False,
        "shell": False,
        "timeout": 25,
    }
    pipe_kwargs: dict[str, Any] = {
        "capture_output": True,
        "check": False,
        "shell": False,
        "timeout": 25,
    }
    if _CREATE_NO_WINDOW:
        run_kwargs["creationflags"] = _CREATE_NO_WINDOW
        pipe_kwargs["creationflags"] = _CREATE_NO_WINDOW

    def _pipe_png_to_webp(seek_sec: float) -> bool:
        """Fallback: decode 1 frame via FFmpeg PNG pipe and encode WebP cleanly with Pillow."""
        pipe_cmd = [
            str(ffmpeg_bin),
            "-v",
            "error",
            "-threads",
            "2",
        ]
        if seek_sec > 0:
            pipe_cmd.extend(["-ss", f"{seek_sec:.2f}"])
        pipe_cmd.extend(
            [
                "-i",
                str(video_path),
                "-an",
                "-sn",
                "-dn",
                "-vframes",
                "1",
                "-vf",
                f"scale='min({max_width},iw)':-2:flags=bilinear,setsar=1",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "pipe:1",
            ]
        )
        p = subprocess.run(pipe_cmd, **pipe_kwargs)
        if p.returncode != 0 or not p.stdout:
            return False
        with Image.open(io.BytesIO(p.stdout)) as img:
            frame = ImageOps.exif_transpose(img).convert("RGB")
            frame.save(temp_output, format="WEBP", quality=quality, method=4)
        return temp_output.exists() and temp_output.stat().st_size > 0

    try:
        with _THUMBNAIL_FFMPEG_SEM:
            proc = subprocess.run(cmd, **run_kwargs)
            if proc.returncode != 0 or not temp_output.exists() or temp_output.stat().st_size == 0:
                # Fallback 1: seek to frame 0 if timestamp was past short video duration
                if timestamp_sec > 0:
                    cmd[cmd.index("-ss") + 1] = "0.00"
                    proc = subprocess.run(cmd, **run_kwargs)

            # Fallback 2: pipe PNG -> Pillow WebP for ByteVC1/HEVC/muxer edge cases
            if proc.returncode != 0 or not temp_output.exists() or temp_output.stat().st_size == 0:
                if not _pipe_png_to_webp(max(0.0, timestamp_sec)) and not _pipe_png_to_webp(0.0):
                    err_msg = proc.stderr.strip() if proc.stderr else "Unknown FFmpeg error"
                    raise MediaProcessingError(f"FFmpeg thumbnail extraction failed: {err_msg}")

        _atomic_replace(temp_output, output_path)
        size = output_path.stat().st_size
        logger.info(f"Generated video thumbnail: {output_path} ({size} bytes)")
        return output_path
    except Exception as err:
        if temp_output.exists():
            temp_output.unlink(missing_ok=True)
        if isinstance(err, (FileNotFoundError, MediaProcessingError)):
            raise
        msg = f"Failed to extract video thumbnail for '{video_path}': {err}"
        raise MediaProcessingError(msg) from err


def generate_media_thumbnail(
    source_path: Path | str,
    item_id: str,
    media_type: str = "image",
    force_regenerate: bool = False,
    timestamp_sec: float = 1.0,
) -> dict[str, Any]:
    """Generate or retrieve a cached thumbnail for a local media file."""
    src = Path(source_path)
    if not src.exists():
        raise FileNotFoundError(f"Media source file '{src}' does not exist.")

    cached_path = get_cached_thumbnail_path(item_id)
    if not force_regenerate and cached_path.exists() and cached_path.stat().st_size > 0:
        return {
            "item_id": item_id,
            "thumbnail_path": str(cached_path),
            "cached": True,
            "size_bytes": cached_path.stat().st_size,
        }

    mtype = media_type.lower()
    if mtype == "video":
        out = generate_video_thumbnail(src, cached_path, timestamp_sec=timestamp_sec)
    else:
        out = generate_image_thumbnail(src, cached_path)

    return {
        "item_id": item_id,
        "thumbnail_path": str(out),
        "cached": False,
        "size_bytes": out.stat().st_size,
    }
