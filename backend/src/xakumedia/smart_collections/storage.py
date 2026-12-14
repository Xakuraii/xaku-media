"""Smart Collections safe filesystem storage, naming counters, linking, and recovery."""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import shutil
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Any

from ..core.config import default_config
from ..core.logging import get_logger
from ..exceptions.base import InvalidDestinationError
from ..models.media import MediaType
from ..utils.naming import sanitize_username
from ..utils.paths import WINDOWS_RESERVED_NAMES, validate_destination_path
from .models import StorageMode

logger = get_logger("smart_collections.storage")

COLLECTIONS_ROOT_DIRNAME = "Collections"
QUARANTINE_DIRNAME = ".xakumedia-quarantine"
_IMG_SEQ_RE = re.compile(r"^.+_img_(\d+)\.[^.]+$", re.IGNORECASE)
_VDO_SEQ_RE = re.compile(r"^.+_vdo_(\d+)\.[^.]+$", re.IGNORECASE)


class SmartCollectionStorageError(RuntimeError):
    """Raised when a filesystem storage, link, copy, move, or recovery check fails."""


def get_collections_root(download_dir: Path | None = None) -> Path:
    """Return ``<download_dir>/Collections`` path."""
    root = Path(download_dir) if download_dir else default_config.download_dir
    return root / COLLECTIONS_ROOT_DIRNAME


def sanitize_collection_folder_name(name: str) -> str:
    """Return a Windows-safe directory name preserving user readability."""
    cleaned = sanitize_username(name, fallback="Collection")
    if cleaned.lower() == COLLECTIONS_ROOT_DIRNAME.lower():
        cleaned = f"{cleaned}_Archive"
    return cleaned[:96].strip(" ._") or "Collection"


def sanitize_collection_file_prefix(name: str) -> str:
    """Return a clean underscore-delimited prefix matching ``Creator_Real_Name``."""
    base = sanitize_collection_folder_name(name)
    pref = re.sub(r"\s+", "_", base)
    pref = re.sub(r"_+", "_", pref).strip("._")
    if not pref or pref.upper() in WINDOWS_RESERVED_NAMES:
        return "Collection"
    return pref[:64]


def to_relative_posix(path: Path, download_dir: Path | None = None) -> str:
    """Convert an authorized path inside ``download_dir`` to portable POSIX relative form."""
    base = (Path(download_dir) if download_dir else default_config.download_dir).resolve()
    target = validate_destination_path(Path(path), base)
    return target.relative_to(base).as_posix()


def resolve_safe_relative(rel_path: str, download_dir: Path | None = None) -> Path:
    """Validate and resolve a stored relative POSIX path strictly inside ``download_dir``."""
    raw = (rel_path or "").strip()
    if not raw or raw.startswith(("/", "\\")) or ":" in raw or "\0" in raw:
        raise InvalidDestinationError(f"Unsafe relative path rejected: '{rel_path}'")
    base = (Path(download_dir) if download_dir else default_config.download_dir).resolve()
    parts = [p for p in Path(raw).parts if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise InvalidDestinationError(f"Path traversal rejected in relative path: '{rel_path}'")
    candidate = base.joinpath(*parts)
    return validate_destination_path(candidate, base)


def validate_source_folder_link(
    folder_path: Path | str,
    download_dir: Path | None = None,
) -> tuple[Path, str]:
    """Ensure source folder is inside ``download_dir`` and outside ``Collections``."""
    base = (Path(download_dir) if download_dir else default_config.download_dir).resolve()
    raw_input = Path(folder_path)
    target = raw_input if raw_input.is_absolute() else (base / raw_input)
    resolved = validate_destination_path(target, base)
    rel = resolved.relative_to(base)
    if not rel.parts:
        raise SmartCollectionStorageError("Cannot link the Download Root directory itself.")
    if rel.parts[0].lower() == COLLECTIONS_ROOT_DIRNAME.lower():
        raise SmartCollectionStorageError(
            "Cannot link the Collections folder or another Smart Collection as a source."
        )
    if not resolved.exists() or not resolved.is_dir():
        raise SmartCollectionStorageError(f"Source folder does not exist: '{resolved}'")
    if resolved.is_symlink():
        raise SmartCollectionStorageError(
            f"Symlink source folders are blocked for safety: '{resolved}'"
        )
    return resolved, rel.as_posix()


def ensure_collection_dirs(
    folder_name: str,
    download_dir: Path | None = None,
) -> tuple[Path, Path, Path]:
    """Create ``<download_dir>/Collections/<folder_name>/{images,videos}`` safely."""
    base = (Path(download_dir) if download_dir else default_config.download_dir).resolve()
    cols_root = validate_destination_path(get_collections_root(base), base)
    cols_root.mkdir(parents=True, exist_ok=True)
    col_dir = validate_destination_path(
        cols_root / sanitize_collection_folder_name(folder_name),
        cols_root,
    )
    images_dir = validate_destination_path(col_dir / "images", col_dir)
    videos_dir = validate_destination_path(col_dir / "videos", col_dir)
    col_dir.mkdir(parents=True, exist_ok=True)
    images_dir.mkdir(parents=True, exist_ok=True)
    videos_dir.mkdir(parents=True, exist_ok=True)
    return col_dir, images_dir, videos_dir


def _scan_highest_sequence(folder: Path, is_video: bool) -> int:
    if not folder.is_dir():
        return 0
    pattern = _VDO_SEQ_RE if is_video else _IMG_SEQ_RE
    highest = 0
    try:
        with os.scandir(folder) as it:
            for entry in it:
                m = pattern.match(entry.name)
                if m:
                    try:
                        val = int(m.group(1))
                        if val > highest:
                            highest = val
                    except ValueError:
                        continue
    except OSError:
        return highest
    return highest


def allocate_next_collection_path(
    col_dir: Path,
    collection_name: str,
    media_type: str,
    extension: str,
    image_counter: int,
    video_counter: int,
) -> tuple[Path, int, int]:
    """Allocate a non-colliding sequential file path under ``images/`` or ``videos/``."""
    is_video = str(media_type).lower() == MediaType.VIDEO.value
    sub_dir = validate_destination_path(col_dir / ("videos" if is_video else "images"), col_dir)
    sub_dir.mkdir(parents=True, exist_ok=True)

    prefix = sanitize_collection_file_prefix(collection_name)
    tag = "vdo" if is_video else "img"
    clean_ext = (extension or ("mp4" if is_video else "jpg")).lstrip(".").lower()
    if not re.fullmatch(r"[a-z0-9]{1,8}", clean_ext):
        clean_ext = "mp4" if is_video else "jpg"

    highest_disk = _scan_highest_sequence(sub_dir, is_video)
    current = max(video_counter if is_video else image_counter, highest_disk) + 1
    while True:
        filename = f"{prefix}_{tag}_{current:04d}.{clean_ext}"
        candidate = validate_destination_path(sub_dir / filename, sub_dir)
        if not candidate.exists():
            if is_video:
                return candidate, image_counter, current
            return candidate, current, video_counter
        current += 1


def stream_file_sha256_or_blake3(path: Path) -> str:
    """Fast file digest verification helper (uses native BLAKE3 if available, else SHA-256)."""
    try:
        from .._native import get_native_module

        native = get_native_module()
        if native is not None and hasattr(native, "sc_hash_files_batch_json"):
            import json

            raw = native.sc_hash_files_batch_json([str(path)])
            parsed = json.loads(raw)
            if isinstance(parsed, list) and parsed and parsed[0].get("blake3"):
                return str(parsed[0]["blake3"])
    except Exception:
        pass

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(262_144):
            h.update(chunk)
    return f"sha256:{h.hexdigest()}"


def _are_paths_hardlinked(a: Path, b: Path) -> bool:
    try:
        sa = os.stat(a)
        sb = os.stat(b)
        return sa.st_dev == sb.st_dev and sa.st_ino != 0 and sa.st_ino == sb.st_ino
    except OSError:
        return False


def _mark_library_manifest_skipped(
    source_file: Path,
    *,
    reason: str = "smart_collection_cleanup",
) -> None:
    """Update existing ``xakumedia-library.json`` entry cleanly once settled."""
    try:
        from ..downloader.library import MANIFEST_FILENAME, _dir_lock, _invalidate_manifest_cache

        parent_dir = source_file.parent
        manifest_file = parent_dir / MANIFEST_FILENAME
        if not manifest_file.is_file():
            return
        import json
        from datetime import UTC, datetime

        with _dir_lock(parent_dir):
            data = json.loads(manifest_file.read_text(encoding="utf-8"))
            items = data.get("items")
            if not isinstance(items, dict):
                return
            changed = False
            fname = source_file.name
            now_iso = datetime.now(UTC).isoformat()
            for entry in items.values():
                if not isinstance(entry, dict):
                    continue
                matches_file = (
                    entry.get("filename") == fname
                    or str(entry.get("file_path") or "").endswith(fname)
                )
                if matches_file:
                    entry["status"] = "skipped"
                    entry["updated_at"] = now_iso
                    entry["smart_collection_note"] = reason
                    changed = True
            if changed:
                data["updated_at"] = now_iso
                tmp = manifest_file.with_name(f".{manifest_file.name}.sc.tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, manifest_file)
                _invalidate_manifest_cache(parent_dir)
    except Exception as exc:
        logger.debug(f"Non-fatal manifest skip update skipped for {source_file}: {exc}")


def import_asset_to_collection(
    src_path: Path,
    dest_path: Path,
    storage_mode: StorageMode = "hardlink",
) -> tuple[StorageMode, int]:
    """Import ``src_path`` to ``dest_path`` safely without silent fallback or overwrites."""
    if not src_path.is_file():
        raise SmartCollectionStorageError(f"Source file is missing or not a file: '{src_path}'")
    if dest_path.exists():
        raise SmartCollectionStorageError(f"Refusing to overwrite existing file: '{dest_path}'")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    src_size = int(src_path.stat().st_size)

    if storage_mode == "hardlink":
        src_drive = os.path.splitdrive(str(src_path.resolve()))[0].lower()
        dest_drive = os.path.splitdrive(str(dest_path.resolve()))[0].lower()
        if src_drive and dest_drive and src_drive != dest_drive:
            raise SmartCollectionStorageError(
                f"Cannot create Hard Link across volumes ({src_drive} -> {dest_drive}). "
                "Switch collection storage mode to Copy or keep folders on the same drive."
            )
        try:
            os.link(src_path, dest_path)
            return "hardlink", src_size
        except OSError as exc:
            raise SmartCollectionStorageError(
                f"Hard Link failed ({exc}). Filesystem may not support hard links; "
                "use Copy mode explicitly instead of silent fallback."
            ) from exc

    # Copy and Move both stage cleanly through a temporary file + content verify first
    usage = shutil.disk_usage(dest_path.parent)
    if usage.free < src_size + (1024 * 1024):
        raise SmartCollectionStorageError(
            f"Insufficient disk space to import '{src_path.name}' "
            f"({src_size} bytes required, {usage.free} bytes free)."
        )

    expected_digest = stream_file_sha256_or_blake3(src_path)
    tmp_path = dest_path.with_name(f".{dest_path.name}.{uuid.uuid4().hex[:8]}.scpart")
    try:
        shutil.copy2(src_path, tmp_path)
        actual_digest = stream_file_sha256_or_blake3(tmp_path)
        if actual_digest != expected_digest or tmp_path.stat().st_size != src_size:
            raise SmartCollectionStorageError(
                f"Copied file verification failed for '{src_path.name}'."
            )
        os.replace(tmp_path, dest_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise

    if storage_mode == "move":
        # Verify destination exists & matches before touching original source
        if not dest_path.is_file() or stream_file_sha256_or_blake3(dest_path) != expected_digest:
            raise SmartCollectionStorageError(
                f"Move aborted: destination verification failed for '{dest_path}'."
            )
        src_path.unlink()
        _mark_library_manifest_skipped(src_path, reason="moved_to_smart_collection")
        return "move", src_size

    return "copy", src_size


def _send_to_windows_recycle_bin(target_path: Path) -> bool:
    """Move a file to Windows Recycle Bin using SHFileOperationW (recoverable)."""
    if os.name != "nt":
        return False
    try:
        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("wFunc", ctypes.c_uint),
                ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR),
                ("fFlags", ctypes.c_ushort),
                ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        fo_delete = 3
        fof_allowundo = 0x0040
        fof_noconfirmation = 0x0010
        fof_silent = 0x0004
        fof_noerrorui = 0x0400

        op = SHFILEOPSTRUCTW()
        op.wFunc = fo_delete
        op.pFrom = f"{os.path.abspath(str(target_path))}\0\0"
        op.fFlags = fof_allowundo | fof_noconfirmation | fof_silent | fof_noerrorui
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        return rc == 0 and not bool(op.fAnyOperationsAborted) and not target_path.exists()
    except Exception as exc:
        logger.debug(f"SHFileOperationW recycle bin failed for '{target_path}': {exc}")
        return False


def remove_file_safely(
    target_path: Path,
    *,
    download_dir: Path,
    operation_id: str,
    use_recycle_bin: bool = True,
) -> tuple[str, Path | None]:
    """Safely remove a verified redundant original via Recycle Bin or quarantine."""
    if not target_path.is_file():
        raise SmartCollectionStorageError(f"Target file does not exist: '{target_path}'")

    if use_recycle_bin and os.name == "nt":
        if _send_to_windows_recycle_bin(target_path):
            return "recycle_bin", None

    rel = to_relative_posix(target_path, download_dir)
    q_root = validate_destination_path(
        download_dir / QUARANTINE_DIRNAME / operation_id,
        download_dir,
    )
    q_dest = validate_destination_path(q_root.joinpath(*Path(rel).parts), q_root)
    q_dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(target_path), str(q_dest))
    return "quarantine", q_dest


def rename_collection_folder_on_disk(
    old_folder_name: str,
    new_folder_name: str,
    download_dir: Path | None = None,
) -> Path:
    """Safely rename a physical collection folder while keeping all files/manifests intact."""
    base = (Path(download_dir) if download_dir else default_config.download_dir).resolve()
    cols_root = get_collections_root(base)
    old_dir = validate_destination_path(cols_root / old_folder_name, cols_root)
    new_dir = validate_destination_path(cols_root / new_folder_name, cols_root)
    if old_dir == new_dir:
        return old_dir
    if new_dir.exists():
        raise SmartCollectionStorageError(
            f"Destination collection directory already exists: '{new_dir.name}'"
        )
    if old_dir.exists():
        old_dir.rename(new_dir)
    else:
        ensure_collection_dirs(new_folder_name, base)
    return new_dir


def is_readable_media_file(path: Path) -> bool:
    """Quick readability + non-zero verification check before trusting a retained copy."""
    try:
        if not path.is_file():
            return False
        if path.stat().st_size <= 0:
            return False
        with open(path, "rb") as fh:
            return len(fh.read(16)) > 0
    except OSError:
        return False


def get_link_count(path: Path) -> int:
    try:
        return max(1, int(os.stat(path).st_nlink))
    except OSError:
        return 1


def compute_physical_extra_bytes(
    items: list[dict[str, Any]],
    download_dir: Path,
) -> tuple[int, int]:
    """Return ``(logical_bytes, additional_physical_bytes)`` accounting for hardlinks."""
    logical = 0
    additional = 0
    seen_inodes: set[tuple[int, int]] = set()
    for it in items:
        try:
            col_path = resolve_safe_relative(str(it["collection_relative_path"]), download_dir)
        except Exception:
            continue
        if not col_path.is_file():
            continue
        try:
            st = os.stat(col_path)
        except OSError:
            continue
        sz = int(st.st_size)
        logical += sz
        key = (int(st.st_dev), int(st.st_ino))
        if st.st_ino and key in seen_inodes:
            continue
        if st.st_ino:
            seen_inodes.add(key)
        # If nlink == 1, the collection owns its own physical copy; if > 1, it shares blocks
        if st.st_nlink <= 1:
            additional += sz
    return logical, additional
