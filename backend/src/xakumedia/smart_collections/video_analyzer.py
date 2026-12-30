"""Bounded FFprobe / FFmpeg streaming video fingerprint extraction for Smart Collections."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from .._native import get_native_module
from ..core.logging import get_logger
from ..processor.ffmpeg import find_ffmpeg, find_ffprobe
from .analyzer import compute_frame_hashes_python
from .models import SC_ALGO_VERSION

logger = get_logger("smart_collections.video")

FRAME_ANALYSIS_SIZE = 64
_BYTES_PER_RGB_FRAME = FRAME_ANALYSIS_SIZE * FRAME_ANALYSIS_SIZE * 3
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


class VideoProcessRegistry:
    """Tracks active FFmpeg/FFprobe subprocesses so cancellation/shutdown leaves no orphans."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._procs: set[subprocess.Popen[Any]] = set()

    def register(self, proc: subprocess.Popen[Any]) -> None:
        with self._lock:
            self._procs.add(proc)

    def unregister(self, proc: subprocess.Popen[Any]) -> None:
        with self._lock:
            self._procs.discard(proc)

    def terminate_all(self) -> None:
        with self._lock:
            procs = list(self._procs)
        for proc in procs:
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass


default_video_registry = VideoProcessRegistry()


def _run_subprocess_cancellable(
    cmd: list[str],
    *,
    timeout: float,
    cancel_event: threading.Event | None = None,
    registry: VideoProcessRegistry | None = None,
) -> tuple[int, bytes, bytes]:
    reg = registry or default_video_registry
    kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "stdin": subprocess.DEVNULL,
    }
    if _CREATE_NO_WINDOW:
        kwargs["creationflags"] = _CREATE_NO_WINDOW

    proc = subprocess.Popen(cmd, **kwargs)
    reg.register(proc)
    holder: dict[str, bytes] = {"out": b"", "err": b""}

    def _drain() -> None:
        # Drain stdout/stderr concurrently via communicate() to prevent OS pipe buffer deadlocks
        try:
            out_b, err_b = proc.communicate()
            holder["out"] = out_b or b""
            holder["err"] = err_b or b""
        except Exception:
            pass

    drain_thread = threading.Thread(target=_drain, daemon=True)
    drain_thread.start()
    try:
        start = time.monotonic()
        while drain_thread.is_alive():
            if cancel_event is not None and cancel_event.is_set():
                proc.kill()
                drain_thread.join(timeout=1.5)
                raise InterruptedError("Video analysis cancelled")
            if time.monotonic() - start > timeout:
                proc.kill()
                drain_thread.join(timeout=1.5)
                raise TimeoutError(f"Subprocess timed out after {timeout:.0f}s")
            drain_thread.join(timeout=0.05)
        return int(proc.returncode or 0), holder["out"], holder["err"]
    finally:
        reg.unregister(proc)


def probe_video_metadata(
    video_path: Path,
    *,
    cancel_event: threading.Event | None = None,
    registry: VideoProcessRegistry | None = None,
) -> dict[str, Any]:
    """Single FFprobe call extracting dimensions, duration, fps, bitrate, codecs, audio."""
    ffprobe_bin = find_ffprobe()
    if not ffprobe_bin:
        raise RuntimeError("FFprobe binary not found; cannot inspect video streams.")

    cmd = [
        ffprobe_bin,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    code, out, err = _run_subprocess_cancellable(
        cmd,
        timeout=30.0,
        cancel_event=cancel_event,
        registry=registry,
    )
    if code != 0 or not out:
        msg = err.decode("utf-8", errors="replace").strip()[:300]
        raise RuntimeError(f"FFprobe failed ({code}): {msg or 'invalid video container'}")

    data = json.loads(out.decode("utf-8", errors="replace"))
    streams = data.get("streams") or []
    fmt = data.get("format") or {}

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video_stream:
        raise RuntimeError("No video stream detected in file.")

    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    def _parse_rate(rate_str: Any) -> float | None:
        if not rate_str or str(rate_str) in ("0/0", "0"):
            return None
        text = str(rate_str)
        if "/" in text:
            num, den = text.split("/", 1)
            try:
                d = float(den)
                return round(float(num) / d, 3) if d > 0 else None
            except ValueError:
                return None
        try:
            return float(text)
        except ValueError:
            return None

    dur_raw = video_stream.get("duration") or fmt.get("duration")
    try:
        duration_seconds = max(0.0, float(dur_raw)) if dur_raw is not None else 0.0
    except (TypeError, ValueError):
        duration_seconds = 0.0

    bitrate_raw = video_stream.get("bit_rate") or fmt.get("bit_rate")
    try:
        bitrate_bps = int(float(bitrate_raw)) if bitrate_raw is not None else None
    except (TypeError, ValueError):
        bitrate_bps = None

    width = int(video_stream.get("width") or 0) or None
    height = int(video_stream.get("height") or 0) or None
    fps = _parse_rate(video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate"))

    return {
        "width": width,
        "height": height,
        "duration_seconds": round(duration_seconds, 3) if duration_seconds > 0 else None,
        "fps": fps,
        "bitrate_bps": bitrate_bps,
        "has_audio": audio_stream is not None,
        "video_codec": video_stream.get("codec_name"),
        "audio_codec": audio_stream.get("codec_name") if audio_stream else None,
    }


def _choose_sample_step(duration_seconds: float) -> tuple[float, int]:
    """Choose harmonic sampling intervals (0.25s / 0.5s / 1.0s / Ns) capped at <= 48 frames.

    Harmonic intervals keep short cut clips (0.25s) in phase with medium (0.5s) and long
    (1.0s+) source videos so trimmed reposts align without sample-grid phase drift.
    """
    if duration_seconds <= 0.5:
        return 0.25, 2
    if duration_seconds <= 6.0:
        return 0.25, 24
    if duration_seconds <= 24.0:
        return 0.5, 48
    if duration_seconds <= 48.0:
        return 1.0, 48
    step = float(max(2, round(duration_seconds / 48.0)))
    return step, 48


def extract_video_frame_fingerprints(
    video_path: Path,
    *,
    duration_seconds: float | None,
    cancel_event: threading.Event | None = None,
    registry: VideoProcessRegistry | None = None,
) -> list[dict[str, Any]]:
    """Decode scaled 64x64 RGB24 frames in ONE FFmpeg subprocess and hash in Rust."""
    ffmpeg_bin = find_ffmpeg()
    if not ffmpeg_bin:
        raise RuntimeError("FFmpeg binary not found; cannot extract video fingerprints.")

    dur = float(duration_seconds or 0.0)
    step_sec, max_frames = _choose_sample_step(dur)

    # Use `select` + `-vsync 0` instead of `fps=` so sampled frames land directly on
    # exact harmonic timestamps (0.0, step, 2*step...) instead of anti-phase midpoints.
    vf_expr = (
        f"select=isnan(prev_selected_t)+gte(t-prev_selected_t\\,{step_sec:.4f}),"
        f"scale={FRAME_ANALYSIS_SIZE}:{FRAME_ANALYSIS_SIZE}:flags=bilinear"
    )
    cmd = [
        ffmpeg_bin,
        "-v",
        "error",
        "-threads",
        "1",
        "-i",
        str(video_path),
        "-an",
        "-sn",
        "-dn",
        "-vf",
        vf_expr,
        "-vsync",
        "0",
        "-frames:v",
        str(max_frames),
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "pipe:1",
    ]
    code, raw_rgb, err = _run_subprocess_cancellable(
        cmd,
        timeout=max(45.0, min(180.0, dur * 0.6 + 30.0)),
        cancel_event=cancel_event,
        registry=registry,
    )

    frame_count = len(raw_rgb) // _BYTES_PER_RGB_FRAME
    if frame_count == 0:
        # Retry single representative first frame for ultra-short or unusual clips
        single_cmd = [
            ffmpeg_bin,
            "-v",
            "error",
            "-threads",
            "1",
            "-i",
            str(video_path),
            "-an",
            "-sn",
            "-dn",
            "-vf",
            f"scale={FRAME_ANALYSIS_SIZE}:{FRAME_ANALYSIS_SIZE}:flags=bilinear",
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
        code, raw_rgb, err = _run_subprocess_cancellable(
            single_cmd,
            timeout=30.0,
            cancel_event=cancel_event,
            registry=registry,
        )
        frame_count = len(raw_rgb) // _BYTES_PER_RGB_FRAME
        if frame_count == 0 or code != 0:
            msg = err.decode("utf-8", errors="replace").strip()[:300]
            raise RuntimeError(f"FFmpeg decoded 0 frames: {msg or 'corrupted video stream'}")
        timestamps = [0.0]
    else:
        timestamps = [round(i * step_sec, 3) for i in range(frame_count)]

    trimmed_bytes = raw_rgb[: frame_count * _BYTES_PER_RGB_FRAME]
    native = get_native_module()
    if native is not None and hasattr(native, "sc_hash_video_frames_raw_json"):
        raw_json = native.sc_hash_video_frames_raw_json(
            FRAME_ANALYSIS_SIZE,
            FRAME_ANALYSIS_SIZE,
            json.dumps(timestamps),
            trimmed_bytes,
        )
        return json.loads(raw_json)
    return compute_frame_hashes_python(
        FRAME_ANALYSIS_SIZE,
        FRAME_ANALYSIS_SIZE,
        timestamps,
        trimmed_bytes,
    )


def analyze_single_video(
    asset_id: str,
    abs_path: Path,
    exact_blake3: str,
    *,
    cancel_event: threading.Event | None = None,
    registry: VideoProcessRegistry | None = None,
) -> dict[str, Any]:
    """Inspect video metadata + temporal frame fingerprints cleanly."""
    try:
        meta = probe_video_metadata(
            abs_path,
            cancel_event=cancel_event,
            registry=registry,
        )
        frames = extract_video_frame_fingerprints(
            abs_path,
            duration_seconds=meta.get("duration_seconds"),
            cancel_event=cancel_event,
            registry=registry,
        )
        if not frames:
            raise RuntimeError("No video frame fingerprints generated.")
        return {
            "asset_id": asset_id,
            "ok": True,
            "error": None,
            "algo_version": SC_ALGO_VERSION,
            "exact_blake3": exact_blake3,
            **meta,
            "video_frames": frames,
        }
    except InterruptedError:
        raise
    except Exception as exc:
        return {
            "asset_id": asset_id,
            "ok": False,
            "error": str(exc),
            "algo_version": SC_ALGO_VERSION,
            "exact_blake3": exact_blake3,
            "video_frames": [],
        }


def analyze_videos_batch(
    items: list[dict[str, Any]],
    *,
    cancel_event: threading.Event | None = None,
    pause_event: threading.Event | None = None,
    on_item_done: Callable[[dict[str, Any]], None] | None = None,
    registry: VideoProcessRegistry | None = None,
) -> list[dict[str, Any]]:
    """Analyze a batch of videos using bounded FFmpeg concurrency."""
    if not items:
        return []

    cpu_cnt = os.cpu_count() or 4
    workers = min(4, max(2, cpu_cnt // 3))
    results: list[dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sc-video") as pool:
        futures = {}
        for it in items:
            if cancel_event is not None and cancel_event.is_set():
                break
            while pause_event is not None and pause_event.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    break
                time.sleep(0.15)
            fut = pool.submit(
                analyze_single_video,
                str(it["asset_id"]),
                Path(str(it["abs_path"])),
                str(it.get("exact_blake3") or ""),
                cancel_event=cancel_event,
                registry=registry,
            )
            futures[fut] = it["asset_id"]

        for fut in as_completed(futures):
            if cancel_event is not None and cancel_event.is_set():
                continue
            try:
                res = fut.result()
            except InterruptedError:
                continue
            except Exception as exc:
                res = {
                    "asset_id": futures[fut],
                    "ok": False,
                    "error": str(exc),
                    "video_frames": [],
                }
            results.append(res)
            if on_item_done is not None:
                on_item_done(res)

    return results
