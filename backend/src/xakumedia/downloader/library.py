"""Per-folder JSON manifest of downloaded and skipped media.

Each media-kind folder (``Videos``, ``Images``, ``Audio``) keeps a small
``xakumedia-library.json`` file next to the media files. The manifest records
the provider identity of every item that was downloaded or explicitly skipped,
so a rescan (or another device sharing the folder) can tell what is already
handled without relying on the SQLite task history.

The manifest is deliberately plain JSON and is never part of the sequential
filename pattern, so it can be copied, diffed, or inspected by hand.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ..core.config import default_config
from ..core.logging import get_logger
from ..models.media import MediaItem, MediaType
from ..utils.stable_ids import url_fingerprint

logger = get_logger("downloader.library")

MANIFEST_FILENAME = "xakumedia-library.json"
MANIFEST_VERSION = 1

_REGISTRY_LOCK = threading.Lock()
_DIR_LOCKS: dict[str, threading.Lock] = {}
_MANIFEST_CACHE_LOCK = threading.Lock()
_MANIFEST_CACHE: dict[str, tuple[int, int, dict[str, Any]]] = {}
_MANIFEST_CACHE_MAX_DIRS = 2048
_PENDING_LOCK = threading.Lock()
_FLUSH_LOCK = threading.Lock()
_PENDING_RECORDS: dict[Path, list[tuple[MediaItem, str, str | None]]] = {}


def _dir_key(directory: Path | str) -> str:
    return str(manifest_path(directory).resolve())


def _dir_lock(directory: Path | str) -> threading.Lock:
    key = _dir_key(directory)
    with _REGISTRY_LOCK:
        lock = _DIR_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _DIR_LOCKS[key] = lock
        return lock

_GENERIC_URL_STEMS = {
    "video",
    "image",
    "img",
    "media",
    "index",
    "original",
    "stream",
    "playlist",
    "master",
    "audio",
    "thumbnail",
    "thumb",
    "preview",
    "avatar",
    "videoplayback",
    "play",
    "download",
    "watch",
    "file",
    "get",
    "fetch",
    "proxy",
    "redirect",
    "clip",
    "dl",
    "view",
}
_TRAILING_SLOT_RE = re.compile(r"^(.+):(\d+)$")
_IG_POST_RE = re.compile(r"^/(?:[^/]+/)?(?:p|reel|reels|tv)/([^/?#]+)", re.IGNORECASE)
_FB_VIDEO_RE = re.compile(r"/(?:reel|videos?)/(\d+)", re.IGNORECASE)
_X_STATUS_RE = re.compile(r"/(?:[^/]+|i(?:/web)?)/status/(\d+)", re.IGNORECASE)
_TT_POST_RE = re.compile(r"/@[^/]+/(?:video|photo)/(\d+)", re.IGNORECASE)
_YT_PATH_ID_RE = re.compile(r"^/(?:shorts|live)/([A-Za-z0-9_-]{11})", re.IGNORECASE)
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def _pid_base(pid: str | None) -> str | None:
    if not pid:
        return None
    match = _TRAILING_SLOT_RE.match(pid)
    return match.group(1) if match else pid


def canonical_single_post_key(url: str | None) -> str | None:
    """Return a platform-wide key for single post/video/photo URLs (never collections)."""
    if not url or not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host.startswith(("www.", "m.", "mobile.")):
        host = host.split(".", 1)[1]
    path = parts.path or ""
    query = parse_qs(parts.query)

    if host in ("instagram.com", "instagr.am"):
        m = _IG_POST_RE.match(path)
        if m:
            return f"ig:post:{m.group(1)}"
        return None

    if host in ("facebook.com", "fb.com", "fb.watch"):
        m_vid = _FB_VIDEO_RE.search(path)
        if m_vid:
            return f"fb:video:{m_vid.group(1)}"
        v_param = (query.get("v") or query.get("video_id") or [""])[0].strip()
        if v_param.isdigit():
            return f"fb:video:{v_param}"
        fbid = (query.get("fbid") or [""])[0].strip()
        if fbid.isdigit() and "/photo" in path.lower():
            return f"fb:photo:{fbid}"
        return None

    if host in ("x.com", "twitter.com"):
        m = _X_STATUS_RE.search(path)
        if m:
            return f"x:status:{m.group(1)}"
        return None

    if host == "tiktok.com":
        m = _TT_POST_RE.match(path)
        if m:
            return f"tt:post:{m.group(1)}"
        return None

    if host == "youtu.be":
        vid = path.strip("/").split("/", 1)[0]
        if _YT_ID_RE.match(vid):
            return f"yt:video:{vid}"
        return None

    if host in ("youtube.com", "music.youtube.com"):
        v_param = (query.get("v") or [""])[0].strip()
        if _YT_ID_RE.match(v_param):
            return f"yt:video:{v_param}"
        m = _YT_PATH_ID_RE.match(path)
        if m:
            return f"yt:video:{m.group(1)}"
        return None

    return None


def url_asset_tokens(url: str | None) -> set[str]:
    """Extract query-independent CDN path and filename stem tokens for a media URL."""
    tokens: set[str] = set()
    if not url or not isinstance(url, str):
        return tokens
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return tokens
    host = (parts.hostname or "").lower()
    path = (parts.path or "").rstrip("/")
    if not path:
        return tokens

    basename = path.rsplit("/", 1)[-1]
    stem = basename.rsplit(".", 1)[0] if "." in basename else basename
    stem_low = stem.lower()
    path_low = path.lower()
    # Query-addressed API playback routes (e.g. TikTok /aweme/v1/play/?file_id=...)
    # share one host+path across unrelated creators' videos and must never emit
    # path-only asset tokens.
    if "/aweme/" in path_low or (parts.query and len(stem) <= 5):
        return tokens
    if stem_low and stem_low not in _GENERIC_URL_STEMS:
        if host and "googlevideo.com" not in host:
            tokens.add(f"hp:{host}{path}")
            if path.count("/") >= 2 and len(stem) >= 10:
                tokens.add(f"p:{path}")
        if len(stem) >= 12:
            tokens.add(f"stem:{stem}")
    return tokens


def _item_candidate_urls(item: MediaItem) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    format_urls: list[str] = []
    for fmt in item.available_formats:
        if item.media_type == MediaType.VIDEO:
            fmt_id_low = (fmt.format_id or "").lower()
            vcodec_low = (fmt.video_codec or "").lower()
            acodec_low = (fmt.audio_codec or "").lower()
            is_audio_only = (
                fmt_id_low == "audio"
                or vcodec_low == "none"
                or (
                    not fmt.resolution
                    and not vcodec_low
                    and ("aac" in acodec_low or "mp4a" in acodec_low or "mp3" in acodec_low)
                )
            )
            if is_audio_only:
                continue
        if fmt.url:
            format_urls.append(fmt.url)
    for raw in [item.original_url, *format_urls]:
        if raw and raw not in seen:
            seen.add(raw)
            urls.append(raw)
    return urls


def media_identity(item: MediaItem) -> str:
    """Return a stable identity key for an item across rescans and restarts."""
    provider = (item.provider or "").lower()
    kind = str(item.media_type)
    if item.provider_media_id:
        key = f"{provider}:{kind}:{item.provider_media_id}"
        if item.attachment_index:
            key = f"{key}:{item.attachment_index}"
        return key
    fallback_url = item.original_url or item.source_url
    return f"url:{url_fingerprint(fallback_url)}"


def manifest_path(directory: Path | str) -> Path:
    """Return the manifest path inside a media-kind folder."""
    return Path(directory) / MANIFEST_FILENAME


def load_manifest(directory: Path | str) -> dict[str, Any]:
    """Read a folder manifest, returning an empty structure when absent/corrupt."""
    dir_path = Path(directory)
    if _PENDING_RECORDS:
        flush_manifest_writes(dir_path)
    path = manifest_path(dir_path)
    try:
        st = path.stat()
    except OSError:
        return {"version": MANIFEST_VERSION, "items": {}}

    cache_key = str(path.resolve())
    with _MANIFEST_CACHE_LOCK:
        cached = _MANIFEST_CACHE.get(cache_key)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            cached_data = cached[2]
            return {**cached_data, "items": dict(cached_data["items"])}

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning(f"Could not read library manifest {path}: {exc}")
        return {"version": MANIFEST_VERSION, "items": {}}
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        return {"version": MANIFEST_VERSION, "items": {}}
    data.setdefault("version", MANIFEST_VERSION)
    snapshot = {**data, "items": dict(data["items"])}
    with _MANIFEST_CACHE_LOCK:
        while len(_MANIFEST_CACHE) >= _MANIFEST_CACHE_MAX_DIRS:
            oldest = next(iter(_MANIFEST_CACHE))
            _MANIFEST_CACHE.pop(oldest, None)
        _MANIFEST_CACHE[cache_key] = (st.st_mtime_ns, st.st_size, snapshot)
    return data


def _summarize_counts(items: dict[str, Any]) -> dict[str, int]:
    downloaded = 0
    skipped = 0
    for entry in items.values():
        if not isinstance(entry, dict):
            continue
        status = entry.get("status")
        if status == "downloaded":
            downloaded += 1
        elif status == "skipped":
            skipped += 1
    return {
        "downloaded": downloaded,
        "skipped": skipped,
        "total": downloaded + skipped,
    }


def _write_manifest(directory: Path | str, data: dict[str, Any]) -> None:
    """Atomically replace a folder manifest without leaving a partial file."""
    path = manifest_path(directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    data["version"] = MANIFEST_VERSION
    data["updated_at"] = datetime.now(UTC).isoformat()
    data["counts"] = _summarize_counts(data.get("items") or {})
    temp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
    try:
        temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        for attempt in range(5):
            try:
                os.replace(temp, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.01 * (attempt + 1))
        try:
            st = path.stat()
            cache_key = str(path.resolve())
            snapshot = {**data, "items": dict(data["items"])}
            with _MANIFEST_CACHE_LOCK:
                while len(_MANIFEST_CACHE) >= _MANIFEST_CACHE_MAX_DIRS:
                    oldest = next(iter(_MANIFEST_CACHE))
                    _MANIFEST_CACHE.pop(oldest, None)
                _MANIFEST_CACHE[cache_key] = (st.st_mtime_ns, st.st_size, snapshot)
        except OSError:
            pass
    except OSError as exc:
        logger.warning(f"Could not write library manifest {path}: {exc}")
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _entry(item: MediaItem, status: str, filename: str | None) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    entry: dict[str, Any] = {
        "identity": media_identity(item),
        "status": status,
        "media_type": str(item.media_type),
        "provider": item.provider,
        "provider_media_id": item.provider_media_id,
        "attachment_index": item.attachment_index,
        "title": item.title,
        "author": item.author,
        "source_url": item.source_url,
        "original_url": item.original_url,
        "post_url": item.post_url,
        "filename": filename,
        "updated_at": now,
    }
    pub_ts = (item.metadata_extra or {}).get("published_timestamp")
    if isinstance(pub_ts, (int, float)) and pub_ts > 0:
        entry["published_timestamp"] = float(pub_ts)
    return entry


def manifest_timestamps_by_filename(directory: Path | str) -> dict[str, float]:
    """Return ``{filename: published_timestamp}`` from the folder manifest."""
    data = load_manifest(directory)
    result: dict[str, float] = {}
    for entry in (data.get("items") or {}).values():
        if not isinstance(entry, dict) or entry.get("status") != "downloaded":
            continue
        fname = entry.get("filename")
        ts = entry.get("published_timestamp")
        if isinstance(fname, str) and fname and isinstance(ts, (int, float)) and ts > 0:
            result[fname] = float(ts)
    return result


def _record(directory: Path, item: MediaItem, status: str, filename: str | None) -> str:
    identity = media_identity(item)
    with _dir_lock(directory):
        data = load_manifest(directory)
        previous = data["items"].get(identity)
        entry = _entry(item, status, filename)
        if isinstance(previous, dict) and previous.get("updated_at"):
            first_seen = previous.get("first_seen_at") or previous["updated_at"]
            entry.setdefault("first_seen_at", first_seen)
        else:
            entry["first_seen_at"] = entry["updated_at"]
        data["items"][identity] = entry
        _write_manifest(directory, data)
    return identity


def record_download(item: MediaItem, file_path: Path | str) -> str:
    """Record a completed download in its media-kind folder manifest."""
    path = Path(file_path)
    identity = media_identity(item)
    try:
        _record(path.parent, item, "downloaded", path.name)
    except Exception as exc:  # a manifest failure must never fail a download
        logger.warning(f"Could not record download in library manifest: {exc}")
    return identity


def record_downloads_batch(
    pairs: Iterable[tuple[MediaItem, Path | str]],
) -> list[str]:
    """Batch-record multiple completed downloads grouped by destination directory."""
    by_directory: dict[Path, list[tuple[MediaItem, str]]] = {}
    identities: list[str] = []
    for item, file_path in pairs:
        path = Path(file_path)
        identities.append(media_identity(item))
        by_directory.setdefault(path.parent, []).append((item, path.name))

    if not by_directory:
        return identities

    from .._native import get_native_module

    native = get_native_module()
    if native is not None:
        native_entries: list[tuple[str, str, str]] = []
        for directory, entries in by_directory.items():
            dir_str = str(directory)
            for item, fname in entries:
                identity = media_identity(item)
                payload = _entry(item, "downloaded", fname)
                native_entries.append(
                    (dir_str, identity, json.dumps(payload, ensure_ascii=False))
                )
        try:
            native.record_manifest_entries_batch(native_entries)
            with _MANIFEST_CACHE_LOCK:
                for directory in by_directory:
                    _MANIFEST_CACHE.pop(str(manifest_path(directory).resolve()), None)
            return identities
        except Exception as exc:
            logger.debug(f"Native batch manifest write fell back to Python: {exc}")

    for directory, entries in by_directory.items():
        try:
            with _dir_lock(directory):
                data = load_manifest(directory)
                for item, fname in entries:
                    identity = media_identity(item)
                    previous = data["items"].get(identity)
                    entry = _entry(item, "downloaded", fname)
                    if isinstance(previous, dict) and previous.get("updated_at"):
                        entry["first_seen_at"] = (
                            previous.get("first_seen_at") or previous["updated_at"]
                        )
                    else:
                        entry["first_seen_at"] = entry["updated_at"]
                    data["items"][identity] = entry
                _write_manifest(directory, data)
        except Exception as exc:
            logger.warning(f"Could not batch-record downloads in manifest: {exc}")
    return identities


def enqueue_record_download(item: MediaItem, file_path: Path | str) -> str:
    """Queue a completed download for coalesced manifest flush."""
    path = Path(file_path)
    identity = media_identity(item)
    with _PENDING_LOCK:
        _PENDING_RECORDS.setdefault(path.parent, []).append(
            (item, "downloaded", path.name)
        )
    return identity


def flush_manifest_writes(directory: Path | str | None = None) -> int:
    """Flush queued manifest updates immediately for one directory or all pending folders."""
    with _FLUSH_LOCK:
        with _PENDING_LOCK:
            if not _PENDING_RECORDS:
                return 0
            if directory is not None:
                target = Path(directory)
                pending_items = _PENDING_RECORDS.pop(target, None)
                if not pending_items:
                    return 0
                drained: dict[Path, list[tuple[MediaItem, str, str | None]]] = {
                    target: pending_items
                }
            else:
                drained = dict(_PENDING_RECORDS)
                _PENDING_RECORDS.clear()

        pairs: list[tuple[MediaItem, Path]] = []
        for folder, entries in drained.items():
            for item, status, fname in entries:
                if status == "downloaded" and fname:
                    pairs.append((item, folder / fname))
        if pairs:
            record_downloads_batch(pairs)
        return len(pairs)


def record_skipped(items: Iterable[MediaItem]) -> list[str]:
    """Record explicitly skipped items and return their identities."""
    from .layout import destination_directory

    by_directory: dict[Path, list[MediaItem]] = {}
    identities: list[str] = []
    for item in items:
        try:
            directory = destination_directory(item)
            by_directory.setdefault(directory, []).append(item)
        except Exception as exc:
            logger.warning(f"Could not resolve destination for skipped media: {exc}")

    for directory, dir_items in by_directory.items():
        try:
            with _dir_lock(directory):
                data = load_manifest(directory)
                for item in dir_items:
                    identity = media_identity(item)
                    previous = data["items"].get(identity)
                    entry = _entry(item, "skipped", None)
                    if isinstance(previous, dict) and previous.get("updated_at"):
                        entry["first_seen_at"] = (
                            previous.get("first_seen_at") or previous["updated_at"]
                        )
                    else:
                        entry["first_seen_at"] = entry["updated_at"]
                    data["items"][identity] = entry
                    identities.append(identity)
                _write_manifest(directory, data)
        except Exception as exc:
            logger.warning(f"Could not record skipped media in library manifest: {exc}")
    return identities


def _pop_matching_skipped(
    data: dict[str, Any],
    items: list[MediaItem],
    *,
    require_global: bool,
) -> tuple[list[str], list[MediaItem]]:
    """Pop all matching ``skipped`` entries for ``items`` from one manifest dict."""
    removed_keys: list[str] = []
    remaining: list[MediaItem] = []
    raw_items = data.get("items")
    if not isinstance(raw_items, dict) or not raw_items:
        return removed_keys, list(items)

    index = _ManifestIndex(data)
    for item in items:
        matched_any_skipped = False
        while True:
            matched_key = index.match_key(item, require_global=require_global)
            if matched_key is None:
                break
            entry = raw_items.get(matched_key)
            if not (isinstance(entry, dict) and entry.get("status") == "skipped"):
                break
            raw_items.pop(matched_key, None)
            removed_keys.append(matched_key)
            matched_any_skipped = True
            index = _ManifestIndex(data)
        if not matched_any_skipped:
            remaining.append(item)
    return removed_keys, remaining


def unskip_items(items: Iterable[MediaItem]) -> list[str]:
    """Remove ``skipped`` manifest entries so items show as new again."""
    from .layout import destination_directory

    item_list = list(items)
    by_directory: dict[Path, list[MediaItem]] = {}
    for item in item_list:
        try:
            directory = _resolve_existing_manifest_dir(destination_directory(item))
            by_directory.setdefault(directory, []).append(item)
        except Exception as exc:
            logger.warning(f"Could not resolve destination for unskip media: {exc}")

    removed: list[str] = []
    unmatched: list[MediaItem] = []
    for directory, dir_items in by_directory.items():
        try:
            with _dir_lock(directory):
                data = load_manifest(directory)
                popped, rem = _pop_matching_skipped(data, dir_items, require_global=False)
                if popped:
                    for key in popped:
                        if key not in removed:
                            removed.append(key)
                    _write_manifest(directory, data)
                unmatched.extend(rem)
        except Exception as exc:
            logger.warning(f"Could not unskip media in library manifest: {exc}")

    if unmatched:
        # Also remove skipped records stored inside moved/nested/duplicate child-folder manifests.
        checked_dirs = set(by_directory.keys())
        for folder in _discover_manifest_dirs(default_config.download_dir):
            if folder in checked_dirs:
                continue
            try:
                with _dir_lock(folder):
                    data = load_manifest(folder)
                    popped, _ = _pop_matching_skipped(data, unmatched, require_global=True)
                    if popped:
                        for key in popped:
                            if key not in removed:
                                removed.append(key)
                        _write_manifest(folder, data)
            except Exception as exc:
                logger.warning(f"Could not unskip media in child library manifest: {exc}")
    return removed


def _resolve_existing_manifest_dir(directory: Path) -> Path:
    """Resolve ``directory`` case-insensitively when its manifest already exists."""
    if manifest_path(directory).exists() or directory.exists():
        return directory
    try:
        user_dir = directory.parent
        platform_dir = user_dir.parent
        if platform_dir.is_dir():
            target_user = user_dir.name.lower()
            target_kind = directory.name.lower()
            for child in platform_dir.iterdir():
                if child.is_dir() and child.name.lower() == target_user:
                    for sub in child.iterdir():
                        if sub.is_dir() and sub.name.lower() == target_kind:
                            return sub
    except OSError:
        pass
    return directory


def _entry_platform_tag(entry: dict[str, Any]) -> str | None:
    """Infer a canonical platform tag (``instagram``, ``facebook``...) for a manifest entry."""
    from .layout import _host_platform, _normalize_platform

    for raw_url in (entry.get("post_url"), entry.get("source_url"), entry.get("original_url")):
        tag = _host_platform(raw_url if isinstance(raw_url, str) else None)
        if tag:
            return tag
    return _normalize_platform(
        str(entry.get("provider")) if isinstance(entry.get("provider"), str) else None
    )


class _ManifestIndex:
    """Fast O(1) lookup index over one folder's ``xakumedia-library.json``."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.items: dict[str, dict[str, Any]] = {}
        self.by_pid_exact: dict[tuple[str, str, int], str] = {}
        self.by_provider_pid_exact: dict[tuple[str, str, str, int], str] = {}
        self.by_platform_pid_exact: dict[tuple[str, str, str, int], str] = {}
        self.by_url_exact: dict[str, str] = {}
        self.by_asset_token: dict[tuple[str, str], str] = {}
        self.by_post_slot: dict[tuple[str, str, int], str] = {}
        self.by_post_unique: dict[tuple[str, str], str | None] = {}

        raw_items = data.get("items") or {}
        for key, entry in raw_items.items():
            if not isinstance(entry, dict):
                continue
            status = entry.get("status")
            if status not in ("downloaded", "skipped"):
                continue
            self.items[key] = entry
            kind = str(entry.get("media_type") or "")
            idx = int(entry.get("attachment_index") or 0)
            provider_low = str(entry.get("provider") or "").lower()
            platform_tag = _entry_platform_tag(entry)

            pid = entry.get("provider_media_id")
            if isinstance(pid, str) and pid:
                self._put_prefer_downloaded(self.by_pid_exact, (kind, pid, idx), key)
                if provider_low:
                    self._put_prefer_downloaded(
                        self.by_provider_pid_exact, (provider_low, kind, pid, idx), key
                    )
                if platform_tag:
                    self._put_prefer_downloaded(
                        self.by_platform_pid_exact, (platform_tag, kind, pid, idx), key
                    )
                base = _pid_base(pid)
                if (
                    base
                    and not base.isdigit()
                    and len(base) >= 12
                    and base.lower() not in _GENERIC_URL_STEMS
                ):
                    self._put_prefer_downloaded(
                        self.by_asset_token, (kind, f"stem:{base}"), key
                    )

            orig_url = entry.get("original_url")
            if isinstance(orig_url, str) and orig_url:
                self._put_prefer_downloaded(self.by_url_exact, orig_url, key)
                for tok in url_asset_tokens(orig_url):
                    self._put_prefer_downloaded(self.by_asset_token, (kind, tok), key)

            post_key = canonical_single_post_key(entry.get("post_url"))
            if post_key:
                self._put_prefer_downloaded(self.by_post_slot, (kind, post_key, idx), key)
                self._put_unique(self.by_post_unique, (kind, post_key), key)

    def _is_downloaded(self, key: str) -> bool:
        entry = self.items.get(key)
        return isinstance(entry, dict) and entry.get("status") == "downloaded"

    def _put_prefer_downloaded(self, table: dict[Any, str], lookup_key: Any, item_key: str) -> None:
        existing = table.get(lookup_key)
        if existing is None or (
            self._is_downloaded(item_key) and not self._is_downloaded(existing)
        ):
            table[lookup_key] = item_key

    def _put_unique(self, table: dict[Any, str | None], lookup_key: Any, item_key: str) -> None:
        if lookup_key not in table:
            table[lookup_key] = item_key
            return
        prev = table[lookup_key]
        if prev is None:
            return
        prev_entry = self.items.get(prev) or {}
        cur_entry = self.items.get(item_key) or {}
        # Keep unique when pids match; clear to None when distinct slides share one post.
        if prev_entry.get("provider_media_id") != cur_entry.get("provider_media_id") or (
            (prev_entry.get("attachment_index") or 0) != (cur_entry.get("attachment_index") or 0)
        ):
            table[lookup_key] = None
        elif self._is_downloaded(item_key) and not self._is_downloaded(prev):
            table[lookup_key] = item_key

    @staticmethod
    def _numeric_pid_base(pid: Any) -> str | None:
        base = _pid_base(str(pid)) if pid else None
        if base and base.isdigit() and len(base) >= 5:
            return base
        return None

    def _same_numeric_pid_base(self, entry_key: str, item: MediaItem) -> bool:
        entry = self.items.get(entry_key) or {}
        e_base = self._numeric_pid_base(entry.get("provider_media_id"))
        i_base = self._numeric_pid_base(item.provider_media_id)
        return bool(e_base and i_base and e_base == i_base)

    def _entry_conflicts_for_post_fallback(self, entry_key: str, item: MediaItem) -> bool:
        """Return True when manifest entry and scanned item clearly represent distinct assets."""
        entry = self.items.get(entry_key) or {}
        e_base = self._numeric_pid_base(entry.get("provider_media_id"))
        i_base = self._numeric_pid_base(item.provider_media_id)
        if e_base and i_base and e_base != i_base:
            return True

        e_url = entry.get("original_url")
        i_url = item.original_url
        if isinstance(e_url, str) and e_url and isinstance(i_url, str) and i_url:
            e_stems = {t for t in url_asset_tokens(e_url) if t.startswith("stem:")}
            i_stems = {t for t in url_asset_tokens(i_url) if t.startswith("stem:")}
            if e_stems and i_stems and e_stems.isdisjoint(i_stems):
                return True
        return False

    def match_key(self, item: MediaItem, *, require_global: bool = False) -> str | None:
        ident = media_identity(item)
        if ident in self.items:
            return ident

        target_kind = str(item.media_type)
        target_pid = item.provider_media_id
        target_idx = int(item.attachment_index or 0)

        if target_pid:
            if require_global:
                provider_low = (item.provider or "").lower()
                if provider_low:
                    hit = self.by_provider_pid_exact.get(
                        (provider_low, target_kind, target_pid, target_idx)
                    )
                    if hit:
                        return hit
                from .layout import platform_key

                plat = platform_key(item)
                if plat and plat != "other":
                    hit = self.by_platform_pid_exact.get(
                        (plat, target_kind, target_pid, target_idx)
                    )
                    if hit:
                        return hit
            else:
                hit = self.by_pid_exact.get((target_kind, target_pid, target_idx))
                if hit:
                    return hit

        candidate_urls = _item_candidate_urls(item)
        for url in candidate_urls:
            hit = self.by_url_exact.get(url)
            if hit:
                return hit

        for url in candidate_urls:
            for tok in url_asset_tokens(url):
                hit = self.by_asset_token.get((target_kind, tok))
                if hit:
                    return hit

        post_key = canonical_single_post_key(item.post_url)
        if post_key:
            hit = self.by_post_slot.get((target_kind, post_key, target_idx))
            if hit and not self._entry_conflicts_for_post_fallback(hit, item):
                return hit
            u_hit = self.by_post_unique.get((target_kind, post_key))
            if u_hit and not self._entry_conflicts_for_post_fallback(u_hit, item):
                u_entry = self.items.get(u_hit) or {}
                u_idx = int(u_entry.get("attachment_index") or 0)
                if (target_idx == 0 and u_idx == 0) or self._same_numeric_pid_base(
                    u_hit, item
                ):
                    return u_hit

        return None


def _find_manifest_entry_key(data: dict[str, Any], item: MediaItem) -> str | None:
    return _ManifestIndex(data).match_key(item)


def _sibling_kind_indexes(
    directory: Path,
    index_cache: dict[Path, _ManifestIndex],
    sibling_cache: dict[tuple[Path, str], list[_ManifestIndex]],
) -> list[_ManifestIndex]:
    """Load other user manifests within the same platform and media-kind folder."""
    kind_name = directory.name.lower()
    platform_dir = directory.parent.parent
    cache_key = (platform_dir, kind_name)
    cached = sibling_cache.get(cache_key)
    if cached is not None:
        return cached

    results: list[_ManifestIndex] = []
    try:
        if platform_dir.is_dir():
            for user_dir in platform_dir.iterdir():
                if not user_dir.is_dir() or user_dir.name.startswith("."):
                    continue
                for sub in user_dir.iterdir():
                    if (
                        sub.is_dir()
                        and sub.name.lower() == kind_name
                        and sub != directory
                        and manifest_path(sub).exists()
                    ):
                        idx = index_cache.get(sub)
                        if idx is None:
                            idx = _ManifestIndex(load_manifest(sub))
                            index_cache[sub] = idx
                        if idx.items:
                            results.append(idx)
    except OSError:
        pass
    sibling_cache[cache_key] = results
    return results


def _discover_manifest_dirs(
    base_dir: Path | str | None = None,
    max_depth: int = 5,
) -> list[Path]:
    """Walk ``base_dir`` (bounded depth via os.scandir) for ``xakumedia-library.json``."""
    root = Path(base_dir) if base_dir else default_config.download_dir
    if not root.is_dir():
        return []
    from .._native import get_native_module

    native = get_native_module()
    if native is not None:
        try:
            return [Path(p) for p in native.discover_manifest_dirs(str(root), max_depth)]
        except Exception as exc:
            logger.debug(f"Native manifest discovery fell back to Python: {exc}")
    discovered: list[Path] = []
    skip_dirs = {"node_modules", "__pycache__", ".git", ".venv", "venv"}
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        cur, depth = stack.pop()
        subdirs: list[Path] = []
        has_manifest = False
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    name = entry.name
                    if name == MANIFEST_FILENAME and entry.is_file(follow_symlinks=False):
                        has_manifest = True
                    elif (
                        depth < max_depth
                        and not name.startswith(".")
                        and name not in skip_dirs
                        and not (depth == 0 and name.lower() == "collections")
                        and entry.is_dir(follow_symlinks=False)
                    ):
                        subdirs.append(Path(entry.path))
        except OSError:
            continue
        if has_manifest:
            discovered.append(cur)
        for sub in sorted(subdirs, key=lambda p: p.name.lower(), reverse=True):
            stack.append((sub, depth + 1))
    return sorted(discovered, key=lambda p: str(p).lower())


class LibraryLookupContext:
    """Per-scan manifest cache avoiding repeated os.walk/JSON scans across posts."""

    def __init__(self, base_dir: Path | str | None = None) -> None:
        self.base_dir = Path(base_dir) if base_dir else None
        self.index_cache: dict[Path, _ManifestIndex] = {}
        self.folder_sigs: dict[Path, tuple[int, int] | None] = {}
        self.sibling_cache: dict[tuple[Path, str], list[_ManifestIndex]] = {}
        self.root_dirs_cache: list[Path] | None = None

    def get_index(self, directory: Path) -> _ManifestIndex:
        path = manifest_path(directory)
        try:
            st = path.stat()
            sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None

        cached = self.index_cache.get(directory)
        if cached is not None and self.folder_sigs.get(directory) == sig:
            return cached

        idx = _ManifestIndex(load_manifest(directory))
        self.index_cache[directory] = idx
        self.folder_sigs[directory] = sig
        return idx


def _lookup_manifest_entry(
    item: MediaItem,
    index_cache: dict[Path, _ManifestIndex],
    sibling_cache: dict[tuple[Path, str], list[_ManifestIndex]],
    root_dirs_cache: list[Path] | None,
    context: LibraryLookupContext | None = None,
) -> tuple[dict[str, Any] | None, list[Path]]:
    """Find a matching manifest entry across primary, sibling, and any child folders."""
    from .layout import destination_directory

    directory = _resolve_existing_manifest_dir(destination_directory(item))
    if context is not None:
        index = context.get_index(directory)
    else:
        index = index_cache.get(directory)
        if index is None:
            index = _ManifestIndex(load_manifest(directory))
            index_cache[directory] = index

    matched_key = index.match_key(item, require_global=False)
    if matched_key:
        return index.items.get(matched_key), root_dirs_cache

    checked = {directory}
    for sib_index in _sibling_kind_indexes(directory, index_cache, sibling_cache):
        sib_key = sib_index.match_key(item, require_global=True)
        if sib_key:
            return sib_index.items.get(sib_key), root_dirs_cache

    if root_dirs_cache is None:
        root_dirs_cache = _discover_manifest_dirs(
            context.base_dir if context is not None else default_config.download_dir
        )

    for folder in root_dirs_cache:
        if folder in checked:
            continue
        f_index = context.get_index(folder) if context is not None else index_cache.get(folder)
        if f_index is None:
            f_index = _ManifestIndex(load_manifest(folder))
            index_cache[folder] = f_index
        if not f_index.items:
            continue
        r_key = f_index.match_key(item, require_global=True)
        if r_key:
            return f_index.items.get(r_key), root_dirs_cache

    return None, root_dirs_cache


def annotate_items(
    items: Iterable[MediaItem],
    context: LibraryLookupContext | None = None,
) -> None:
    """Attach ``downloaded``/``skipped`` status from folder and moved child-folder manifests."""
    ctx = context or LibraryLookupContext()
    for item in items:
        try:
            matched_entry, ctx.root_dirs_cache = _lookup_manifest_entry(
                item, ctx.index_cache, ctx.sibling_cache, ctx.root_dirs_cache, context=ctx
            )
            if isinstance(matched_entry, dict):
                status = matched_entry.get("status")
                item.library_status = (
                    status if status in {"downloaded", "skipped"} else None
                )
            else:
                item.library_status = None
        except Exception as exc:
            logger.debug(f"Could not annotate media library status: {exc}")


def collect_manifest_settled_for_source(
    source_url: str,
    *,
    context: LibraryLookupContext | None = None,
) -> tuple[set[str], set[str]]:
    """Return ``(settled_item_keys, settled_post_keys)`` from manifests for ``source_url``.

    Collects item identities/URLs and post-level keys whose manifest ``status``
    is ``downloaded`` or ``skipped`` under directories discovered in ``context``
    (or the configured download directory).
    """
    from ..scanning.favorite_cache import canonical_source_cache_key

    source_key = canonical_source_cache_key(source_url)
    if not source_key:
        return set(), set()

    host = (urlsplit(source_key).hostname or "").lower()
    host_prefix = host.split(".")[0] if host else ""
    platform_aliases: set[str] = set()
    if host_prefix in ("x", "twitter"):
        platform_aliases.update({"x", "twitter"})
    elif host_prefix == "youtu":
        platform_aliases.add("youtube")
    elif host_prefix:
        platform_aliases.add(host_prefix)

    base_dir = (
        Path(context.base_dir)
        if context is not None and context.base_dir is not None
        else Path(default_config.download_dir)
    )
    if context is not None and context.root_dirs_cache is not None:
        dirs = [
            d
            for d in context.root_dirs_cache
            if not platform_aliases
            or any(part.lower() in platform_aliases for part in d.parts)
        ]
    else:
        scoped_roots = [
            base_dir / p_name
            for p_name in sorted(platform_aliases)
            if (base_dir / p_name).is_dir()
        ]
        if scoped_roots:
            dirs = []
            for scoped in scoped_roots:
                dirs.extend(_discover_manifest_dirs(scoped))
        else:
            dirs = _discover_manifest_dirs(base_dir)

    settled_items: set[str] = set()
    settled_posts: set[str] = set()
    for directory in dirs:
        try:
            if context is not None:
                cached_idx = context.index_cache.get(_dir_key(directory))
                if cached_idx is not None:
                    raw_items = cached_idx.items
                else:
                    raw_items = (load_manifest(directory).get("items") or {})
            else:
                raw_items = (load_manifest(directory).get("items") or {})
        except Exception:
            continue
        if not isinstance(raw_items, dict):
            continue
        for entry in raw_items.values():
            if not isinstance(entry, dict):
                continue
            if entry.get("status") not in ("downloaded", "skipped"):
                continue
            entry_source = entry.get("source_url")
            if not isinstance(entry_source, str) or not entry_source:
                continue
            if canonical_source_cache_key(entry_source) != source_key:
                continue

            for key_val in (
                entry.get("identity"),
                entry.get("provider_media_id"),
                entry.get("original_url"),
            ):
                if isinstance(key_val, str) and key_val:
                    settled_items.add(key_val)

            post_url_val = entry.get("post_url")
            if isinstance(post_url_val, str) and post_url_val:
                settled_items.add(post_url_val)
                canon_post = canonical_single_post_key(post_url_val)
                if canon_post:
                    settled_items.add(canon_post)
                    settled_posts.add(canon_post)

            pid = entry.get("provider_media_id")
            if isinstance(pid, str) and pid:
                settled_posts.add(pid)
                if ":" in pid:
                    prefix, suffix = pid.rsplit(":", 1)
                    if (
                        suffix.isdigit()
                        and len(suffix) <= 3
                        and prefix
                        and prefix.lower()
                        not in {
                            "tt:post",
                            "yt:video",
                            "fb:video",
                            "fb:photo",
                            "ig:post",
                            "x:status",
                        }
                    ):
                        settled_posts.add(prefix)

    return settled_items, settled_posts


def remove_file(file_path: Path | str) -> bool:
    """Forget a file's manifest entry after its media file is deleted."""
    return remove_files([file_path]) > 0


def remove_files(
    file_paths: Iterable[Path | str],
    identities_by_dir: dict[Path, set[str]] | None = None,
    *,
    removed_entries_out: list[dict[str, Any]] | None = None,
) -> int:
    """Remove manifest entries for multiple deleted files, writing each folder JSON once.

    Flushes queued manifest writes first so a pending write cannot resurrect a
    deleted entry, and matches by both case-insensitive ``filename`` and
    optional ``identity`` keys so no stale record remains in JSON.
    """
    flush_manifest_writes()

    by_dir: dict[Path, set[str]] = {}
    for raw in file_paths:
        path = Path(raw)
        if not path.name:
            continue
        by_dir.setdefault(path.parent, set()).add(path.name.lower())

    extra_ids: dict[Path, set[str]] = {}
    if identities_by_dir:
        for folder, ids in identities_by_dir.items():
            if ids:
                extra_ids.setdefault(Path(folder), set()).update(ids)

    all_dirs = set(by_dir.keys()) | set(extra_ids.keys())
    total_removed = 0
    for directory in all_dirs:
        names_lower = by_dir.get(directory, set())
        target_ids = extra_ids.get(directory, set())
        with _dir_lock(directory):
            data = load_manifest(directory)
            raw_items = data.get("items")
            if not isinstance(raw_items, dict) or not raw_items:
                continue
            stale = [
                identity
                for identity, entry in raw_items.items()
                if identity in target_ids
                or (
                    isinstance(entry, dict)
                    and isinstance(entry.get("filename"), str)
                    and entry["filename"].lower() in names_lower
                )
            ]
            for identity in stale:
                entry = raw_items.pop(identity, None)
                if removed_entries_out is not None and isinstance(entry, dict):
                    removed_entries_out.append(entry)
            if stale:
                _write_manifest(directory, data)
                total_removed += len(stale)
    return total_removed


def purge_deleted_db_records(
    repository: Any,
    target_paths: Iterable[Path | str] = (),
    removed_entries: Iterable[dict[str, Any]] = (),
) -> int:
    """Remove completed ``download_tasks`` and settled cache rows for deleted media.

    Ensures deleted files immediately show up as NEW again on subsequent scans
    across all 5 main platforms and ``Others`` (including ``Only new`` and
    Favorites rescans).
    """
    from ..db.connection import get_db_session
    from ..scanning.favorite_cache import canonical_source_cache_key

    norm_paths = {
        str(Path(p)).replace("/", "\\").lower()
        for p in target_paths
        if p
    }
    orig_urls: set[str] = set()
    settled_by_source: dict[str, set[str]] = {}
    for entry in removed_entries:
        if not isinstance(entry, dict):
            continue
        orig_u = entry.get("original_url")
        if isinstance(orig_u, str) and orig_u.strip():
            orig_urls.add(orig_u.strip())
        src_u = entry.get("source_url")
        if isinstance(src_u, str) and src_u.strip():
            src_key = canonical_source_cache_key(src_u)
            if src_key:
                tokens = settled_by_source.setdefault(src_key, set())
                for tok_key in (
                    "post_id",
                    "provider_media_id",
                    "media_id",
                    "original_url",
                    "post_url",
                ):
                    tv = entry.get(tok_key)
                    if isinstance(tv, str) and tv.strip():
                        clean_tv = tv.strip()
                        tokens.add(clean_tv)
                        base_tv = _pid_base(clean_tv)
                        if base_tv:
                            tokens.add(base_tv)

    if not norm_paths and not orig_urls and not settled_by_source:
        return 0

    removed_tasks = 0
    try:
        with get_db_session(repository.db_path) as conn:
            # Also collect post_ids from media_items for any deleted original_url
            for url in orig_urls:
                for row in conn.execute(
                    "SELECT source_url, post_id FROM media_items WHERE original_url = ?",
                    (url,),
                ).fetchall():
                    r_src, r_pid = row[0], row[1]
                    if r_src and r_pid:
                        sk = canonical_source_cache_key(str(r_src))
                        if sk:
                            settled_by_source.setdefault(sk, set()).add(str(r_pid).strip())

            for np in norm_paths:
                cur = conn.execute(
                    "DELETE FROM download_tasks "
                    "WHERE LOWER(REPLACE(destination_path, '/', '\\')) = ?",
                    (np,),
                )
                removed_tasks += max(cur.rowcount or 0, 0)

            for url in orig_urls:
                cur = conn.execute(
                    "DELETE FROM download_tasks "
                    "WHERE status = 'completed' "
                    "  AND media_id IN (SELECT id FROM media_items WHERE original_url = ?)",
                    (url,),
                )
                removed_tasks += max(cur.rowcount or 0, 0)

            for src_key, tokens in settled_by_source.items():
                if not tokens:
                    continue
                for tok in tokens:
                    conn.execute(
                        "DELETE FROM favorite_scan_cache "
                        "WHERE source_key = ? AND state = 'settled' "
                        "  AND (post_key = ? OR post_key LIKE ?)",
                        (src_key, tok, f"%:{tok}"),
                    )
    except Exception as exc:
        logger.debug("Could not purge DB records for deleted library media: %s", exc)
    return removed_tasks


def apply_renames(renamed: Iterable[tuple[Path, Path]]) -> None:
    """Keep manifest filenames in sync after a sequence compaction rename."""
    by_directory: dict[Path, dict[str, str]] = {}
    for old, new in renamed:
        if old.parent != new.parent:
            continue
        by_directory.setdefault(old.parent, {})[old.name] = new.name

    for directory, names in by_directory.items():
        with _dir_lock(directory):
            data = load_manifest(directory)
            changed = False
            for entry in data["items"].values():
                if not isinstance(entry, dict):
                    continue
                filename = entry.get("filename")
                if filename in names:
                    entry["filename"] = names[filename]
                    changed = True
            if changed:
                _write_manifest(directory, data)


def status_for(item: MediaItem) -> str | None:
    """Return the manifest status for one item without mutating it."""
    entry, _ = _lookup_manifest_entry(item, {}, {}, None)
    if isinstance(entry, dict):
        status = entry.get("status")
        if status in {"downloaded", "skipped"}:
            return status
    return None


def unskip_entry_by_id(directory: Path | str, identity: str) -> bool:
    """Remove a single ``skipped`` entry from a folder manifest by identity."""
    folder = Path(directory)
    with _dir_lock(folder):
        data = load_manifest(folder)
        entry = data["items"].get(identity)
        if isinstance(entry, dict) and entry.get("status") == "skipped":
            data["items"].pop(identity, None)
            _write_manifest(folder, data)
            return True
    return False


_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif", ".svg"}
_VIDEO_EXTS = {".mp4", ".webm", ".mkv", ".mov", ".avi", ".flv", ".ts", ".m4v"}
_AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".opus"}
_MEDIA_EXTS = _IMAGE_EXTS | _VIDEO_EXTS | _AUDIO_EXTS


def _infer_media_type(folder_name: str, suffix: str) -> str:
    ext = suffix.lower()
    if ext in _VIDEO_EXTS:
        return "video"
    if ext in _AUDIO_EXTS:
        return "audio"
    if ext in _IMAGE_EXTS:
        return "image"
    lowered = folder_name.lower()
    if lowered == "videos":
        return "video"
    if lowered == "audio":
        return "audio"
    return "image"


def _scan_kind_folder(
    folder: Path,
    platform_name: str,
    user_name: str,
    include_items: bool = True,
) -> dict[str, Any]:
    """Read one media-kind leaf folder (disk files + xakumedia-library.json)."""
    manifest = load_manifest(folder)
    manifest_items = manifest.get("items") or {}

    by_filename: dict[str, dict[str, Any]] = {}
    skipped_entries: list[dict[str, Any]] = []
    skipped_count = 0

    for identity, entry in manifest_items.items():
        if not isinstance(entry, dict):
            continue
        status = entry.get("status")
        filename = entry.get("filename")
        if status == "skipped":
            skipped_count += 1
            if include_items:
                skipped_entries.append(
                    {
                        "identity": entry.get("identity") or identity,
                        "status": "skipped",
                        "media_type": entry.get("media_type")
                        or _infer_media_type(folder.name, ""),
                        "filename": None,
                        "file_path": None,
                        "size_bytes": None,
                        "extension": None,
                        "title": entry.get("title")
                        or entry.get("provider_media_id")
                        or "Skipped item",
                        "author": entry.get("author") or user_name,
                        "platform": platform_name,
                        "provider": entry.get("provider"),
                        "provider_media_id": entry.get("provider_media_id"),
                        "attachment_index": entry.get("attachment_index") or 0,
                        "source_url": entry.get("source_url"),
                        "original_url": entry.get("original_url"),
                        "post_url": entry.get("post_url"),
                        "updated_at": entry.get("updated_at") or entry.get("first_seen_at"),
                    }
                )
        elif status == "downloaded" and isinstance(filename, str) and filename:
            by_filename[filename] = entry

    disk_entries: list[dict[str, Any]] = []
    downloaded_count = 0
    videos = 0
    images = 0
    size_bytes = 0
    if folder.is_dir():
        dir_entries: list[os.DirEntry[str]] = []
        try:
            with os.scandir(folder) as it:
                for de in it:
                    if de.is_file(follow_symlinks=False):
                        dir_entries.append(de)
        except OSError:
            dir_entries = []
        if include_items:
            dir_entries.sort(key=lambda d: d.name.lower())

        for de in dir_entries:
            name = de.name
            if name == MANIFEST_FILENAME or name.startswith(".xakumedia-"):
                continue
            dot = name.rfind(".")
            suffix = name[dot:].lower() if dot != -1 else ""
            if suffix in (".part", ".tmp") or suffix not in _MEDIA_EXTS:
                continue
            entry = by_filename.get(name, {})
            media_type = entry.get("media_type") or _infer_media_type(folder.name, suffix)
            downloaded_count += 1
            if media_type == "video":
                videos += 1
            elif media_type == "image":
                images += 1
            if not include_items:
                continue
            try:
                stat = de.stat(follow_symlinks=False)
                file_size = stat.st_size
                mtime_iso = (
                    None
                    if entry.get("updated_at")
                    else datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat()
                )
            except OSError:
                file_size = 0
                mtime_iso = None
            size_bytes += file_size
            stem = name[:dot] if dot > 0 else name
            disk_entries.append(
                {
                    "identity": entry.get("identity") or f"file:{name}",
                    "status": "downloaded",
                    "media_type": media_type,
                    "filename": name,
                    "file_path": de.path,
                    "size_bytes": file_size,
                    "extension": suffix.lstrip("."),
                    "title": entry.get("title") or stem,
                    "author": entry.get("author") or user_name,
                    "platform": platform_name,
                    "provider": entry.get("provider"),
                    "provider_media_id": entry.get("provider_media_id"),
                    "attachment_index": entry.get("attachment_index") or 0,
                    "source_url": entry.get("source_url"),
                    "original_url": entry.get("original_url"),
                    "post_url": entry.get("post_url"),
                    "updated_at": entry.get("updated_at") or mtime_iso,
                }
            )

    all_items = disk_entries + skipped_entries if include_items else []
    return {
        "name": folder.name,
        "media_type": _infer_media_type(folder.name, ""),
        "path": str(folder),
        "downloaded_count": downloaded_count,
        "skipped_count": skipped_count,
        "video_count": videos,
        "image_count": images,
        "size_bytes": size_bytes,
        "items": all_items,
    }


def _classify_manifest_rel(
    rel_parts: tuple[str, ...], root_name: str
) -> tuple[str, str, str]:
    """Map a manifest folder's relative path to ``(platform, user, kind_folder)``."""
    if len(rel_parts) >= 3:
        return rel_parts[0], rel_parts[1], "/".join(rel_parts[2:])
    if len(rel_parts) == 2:
        return rel_parts[0], rel_parts[1], "Files"
    if len(rel_parts) == 1:
        return rel_parts[0], rel_parts[0], "Files"
    return root_name or "Library", "Root", "Files"


def scan_download_library(
    base_dir: Path | str | None = None,
    include_items: bool = True,
) -> dict[str, Any]:
    """Scan ``download_dir`` by detecting all ``xakumedia-library.json`` files.

    Builds the real folder hierarchy (Platform -> User -> Videos/Images/Audio)
    from every directory containing a ``xakumedia-library.json`` manifest,
    including both real media files on disk in those folders and skipped items
    recorded in each manifest. Unrelated folders without a manifest are ignored.
    """
    root = Path(base_dir) if base_dir else default_config.download_dir
    if _PENDING_RECORDS:
        flush_manifest_writes()
    if root.exists() and root.is_dir():
        from .._native import get_native_module

        native = get_native_module()
        if native is not None:
            try:
                raw_json = native.scan_download_library_json(str(root), include_items)
                return json.loads(raw_json)
            except Exception as exc:
                logger.debug(f"Native library scan fell back to Python: {exc}")
    platforms: list[dict[str, Any]] = []
    total_users = 0
    total_downloaded = 0
    total_skipped = 0
    total_videos = 0
    total_images = 0
    total_size = 0

    if root.exists() and root.is_dir():
        manifest_dirs = _discover_manifest_dirs(root)

        # platform_name -> {"path": Path, "users": {user_name -> {"path": Path, "folders": [...]}}}
        tree: dict[str, dict[str, Any]] = {}

        for folder in manifest_dirs:
            try:
                rel_parts = folder.relative_to(root).parts
            except ValueError:
                continue
            if any(part.startswith(".") for part in rel_parts):
                continue

            platform_name, user_name, kind_label = _classify_manifest_rel(rel_parts, root.name)
            folder_info = _scan_kind_folder(
                folder,
                platform_name,
                user_name,
                include_items=include_items,
            )
            folder_info["name"] = kind_label
            if folder_info["downloaded_count"] == 0 and folder_info["skipped_count"] == 0:
                continue

            platform_path = root / platform_name if rel_parts else root
            user_path = (
                root / platform_name / user_name
                if len(rel_parts) >= 2
                else platform_path
            )

            p_bucket = tree.setdefault(
                platform_name, {"path": platform_path, "users": {}}
            )
            u_bucket = p_bucket["users"].setdefault(
                user_name, {"path": user_path, "folders": []}
            )
            u_bucket["folders"].append(folder_info)

        for platform_name in sorted(tree.keys(), key=str.lower):
            p_bucket = tree[platform_name]
            users: list[dict[str, Any]] = []

            for user_name in sorted(p_bucket["users"].keys(), key=str.lower):
                u_bucket = p_bucket["users"][user_name]
                folders = sorted(
                    u_bucket["folders"], key=lambda f: f["name"].lower()
                )
                if not folders:
                    continue

                u_dl = sum(f["downloaded_count"] for f in folders)
                u_skip = sum(f["skipped_count"] for f in folders)
                u_vid = sum(f["video_count"] for f in folders)
                u_img = sum(f["image_count"] for f in folders)
                u_size = sum(f["size_bytes"] for f in folders)
                preview_path = next(
                    (
                        item["file_path"]
                        for f in folders
                        for item in f["items"]
                        if item["status"] == "downloaded"
                        and item["media_type"] == "image"
                        and item.get("file_path")
                    ),
                    None,
                )
                users.append(
                    {
                        "name": user_name,
                        "path": str(u_bucket["path"]),
                        "downloaded_count": u_dl,
                        "skipped_count": u_skip,
                        "video_count": u_vid,
                        "image_count": u_img,
                        "size_bytes": u_size,
                        "preview_path": preview_path,
                        "folders": folders,
                    }
                )

            if not users:
                continue

            p_dl = sum(u["downloaded_count"] for u in users)
            p_skip = sum(u["skipped_count"] for u in users)
            p_vid = sum(u["video_count"] for u in users)
            p_img = sum(u["image_count"] for u in users)
            p_size = sum(u["size_bytes"] for u in users)
            total_users += len(users)
            total_downloaded += p_dl
            total_skipped += p_skip
            total_videos += p_vid
            total_images += p_img
            total_size += p_size
            platforms.append(
                {
                    "name": platform_name,
                    "path": str(p_bucket["path"]),
                    "user_count": len(users),
                    "downloaded_count": p_dl,
                    "skipped_count": p_skip,
                    "video_count": p_vid,
                    "image_count": p_img,
                    "size_bytes": p_size,
                    "users": users,
                }
            )

    return {
        "root_dir": str(root),
        "totals": {
            "platforms": len(platforms),
            "users": total_users,
            "downloaded": total_downloaded,
            "skipped": total_skipped,
            "videos": total_videos,
            "images": total_images,
            "size_bytes": total_size,
        },
        "platforms": platforms,
    }


def _invalidate_manifest_tree(folder: Path) -> None:
    """Drop cached manifest snapshots for ``folder`` and any of its subdirectories."""
    prefix = str(folder.resolve()).rstrip("\\/")
    prefix_slash = prefix + os.sep
    with _MANIFEST_CACHE_LOCK:
        stale = [
            key
            for key in _MANIFEST_CACHE
            if key == prefix or key.startswith(prefix_slash)
        ]
        for key in stale:
            _MANIFEST_CACHE.pop(key, None)


def _assert_user_folder(
    user_folder_path: Path | str,
    base_dir: Path | str | None = None,
) -> tuple[Path, Path, str, str]:
    """Validate that ``user_folder_path`` points strictly to ``<root>/<Platform>/<user>``."""
    from ..utils.paths import validate_destination_path

    root = (Path(base_dir) if base_dir else default_config.download_dir).resolve()
    validated = validate_destination_path(Path(user_folder_path), root)
    rel = validated.resolve().relative_to(root)
    if len(rel.parts) != 2:
        raise ValueError(
            "Expected a user folder path under '<download_dir>/<Platform>/<User>', "
            f"got '{validated}'."
        )
    return validated.resolve(), root, rel.parts[0], rel.parts[1]


def delete_user_folder(
    user_folder_path: Path | str,
    *,
    base_dir: Path | str | None = None,
    repository: Any | None = None,
) -> dict[str, Any]:
    """Permanently delete a whole user folder (media files, JSON manifests, and DB records)."""
    from ..db import default_repository
    from ..db.connection import get_db_session

    flush_manifest_writes()
    target, _root, platform_name, user_name = _assert_user_folder(user_folder_path, base_dir)
    repo = repository or default_repository

    prefix_norm = str(target).rstrip("\\/").replace("/", "\\").lower() + "\\"
    target_norm = str(target).rstrip("\\/").replace("/", "\\").lower()
    manifest_entries: list[dict[str, Any]] = []
    if target.is_dir():
        for m_dir in _discover_manifest_dirs(target):
            try:
                raw_items = (load_manifest(m_dir).get("items") or {}).values()
                manifest_entries.extend(e for e in raw_items if isinstance(e, dict))
            except Exception:
                pass

    removed_db = 0
    try:
        with get_db_session(repo.db_path) as conn:
            cursor = conn.execute(
                """
                DELETE FROM download_tasks
                WHERE LOWER(REPLACE(destination_path, '/', '\\')) = ?
                   OR LOWER(REPLACE(destination_path, '/', '\\')) LIKE ?
                """,
                (target_norm, f"{prefix_norm}%"),
            )
            removed_db = max(cursor.rowcount, 0)
    except Exception as exc:
        logger.debug("Could not prune download_tasks for deleted user folder %s: %s", target, exc)

    if manifest_entries:
        removed_db += purge_deleted_db_records(repo, (), manifest_entries)

    _invalidate_manifest_tree(target)
    deleted = False
    if target.exists():
        if not target.is_dir():
            raise ValueError(f"User folder path is not a directory: '{target}'.")
        shutil.rmtree(target)
        deleted = True

    return {
        "deleted": deleted,
        "user_path": str(target),
        "platform": platform_name,
        "user": user_name,
        "removed_db_tasks": removed_db,
    }


def _merge_manifest_entry(
    target_items: dict[str, dict[str, Any]],
    identity: str,
    entry: dict[str, Any],
) -> None:
    """Merge a manifest item into ``target_items``, preferring ``downloaded`` over ``skipped``."""
    incoming = dict(entry)
    existing = target_items.get(identity)
    if existing is None:
        target_items[identity] = incoming
        return
    if existing.get("status") != "downloaded" and incoming.get("status") == "downloaded":
        target_items[identity] = incoming
        return
    for key in ("original_url", "post_url", "provider_media_id", "published_timestamp", "title"):
        if existing.get(key) is None and incoming.get(key) is not None:
            existing[key] = incoming[key]


def _kind_name_to_media_type(kind_name: str, suffix: str = "") -> MediaType:
    lowered = kind_name.lower()
    if lowered == "videos":
        return MediaType.VIDEO
    if lowered == "audio":
        return MediaType.AUDIO
    if lowered == "images":
        return MediaType.IMAGE
    inferred = _infer_media_type(kind_name, suffix)
    if inferred == "video":
        return MediaType.VIDEO
    if inferred == "audio":
        return MediaType.AUDIO
    return MediaType.IMAGE


def merge_user_folders(
    user_folder_paths: list[Path | str],
    target_username: str,
    *,
    base_dir: Path | str | None = None,
    repository: Any | None = None,
) -> dict[str, Any]:
    """Merge two or more user folders under one platform into a single unified user folder.

    Moves and renames all media files using sequential naming for ``target_username``,
    merges all ``xakumedia-library.json`` manifest entries (both downloaded and skipped),
    remaps ``download_tasks.destination_path`` in SQLite, and removes merged old folders.
    """
    from ..db import default_repository
    from ..models.media import MediaType as _MediaType
    from ..utils.naming import (
        SEQUENCE_PATTERN,
        format_published_date_utc,
        format_sequential_filename,
        get_next_sequence_number,
        resequence_chronological_files,
        sanitize_username,
    )
    from ..utils.paths import validate_destination_path

    if not user_folder_paths or len(user_folder_paths) < 2:
        raise ValueError("Select at least two user folders to merge.")

    flush_manifest_writes()
    sources: list[Path] = []
    seen_resolved: set[Path] = set()
    platform_name: str | None = None
    root_path: Path | None = None

    for raw_path in user_folder_paths:
        validated, root, plat, _user = _assert_user_folder(raw_path, base_dir)
        if not validated.exists() or not validated.is_dir():
            raise FileNotFoundError(f"User folder does not exist: '{validated}'.")
        if platform_name is None:
            platform_name = plat
            root_path = root
        elif plat.lower() != platform_name.lower():
            raise ValueError(
                f"Cannot merge folders across different platforms ('{platform_name}' vs '{plat}')."
            )
        if validated not in seen_resolved:
            seen_resolved.add(validated)
            sources.append(validated)

    if len(sources) < 2 or platform_name is None or root_path is None:
        raise ValueError("Select at least two distinct user folders to merge.")

    safe_target = sanitize_username(target_username.strip(), fallback="")
    if not safe_target:
        raise ValueError("Please enter a valid target folder name.")

    target_user_dir = validate_destination_path(
        root_path / platform_name / safe_target, root_path
    ).resolve()
    target_user_dir.mkdir(parents=True, exist_ok=True)

    ordered_sources = sorted(
        sources,
        key=lambda p: (0 if p == target_user_dir else 1),
    )

    kind_names: list[str] = []
    seen_kinds: set[str] = set()
    for src_dir in ordered_sources:
        for child in sorted(src_dir.iterdir(), key=lambda p: p.name.lower()):
            if child.is_dir() and not child.name.startswith(".") and child.name not in seen_kinds:
                seen_kinds.add(child.name)
                kind_names.append(child.name)
    if target_user_dir.is_dir():
        for child in sorted(target_user_dir.iterdir(), key=lambda p: p.name.lower()):
            if child.is_dir() and not child.name.startswith(".") and child.name not in seen_kinds:
                seen_kinds.add(child.name)
                kind_names.append(child.name)

    files_moved = 0
    total_manifest_entries = 0
    old_to_new_path: dict[str, str] = {}

    for kind_name in kind_names:
        dest_kind_dir = target_user_dir / kind_name
        dest_kind_dir.mkdir(parents=True, exist_ok=True)
        merged_items: dict[str, dict[str, Any]] = {}
        timestamps_by_filename: dict[str, float] = {}

        if target_user_dir not in ordered_sources and manifest_path(dest_kind_dir).is_file():
            preexisting = load_manifest(dest_kind_dir)
            for ident, entry in (preexisting.get("items") or {}).items():
                if isinstance(entry, dict):
                    _merge_manifest_entry(merged_items, ident, entry)
                    fname = entry.get("filename")
                    ts_val = entry.get("published_timestamp")
                    if isinstance(fname, str) and isinstance(ts_val, (int, float)) and ts_val > 0:
                        timestamps_by_filename[fname] = float(ts_val)

        with _dir_lock(dest_kind_dir):
            for src_dir in ordered_sources:
                src_kind_dir = src_dir / kind_name
                if not src_kind_dir.is_dir():
                    continue
                src_manifest = load_manifest(src_kind_dir)
                src_items = src_manifest.get("items") or {}
                entries_by_file: dict[str, list[tuple[str, dict[str, Any]]]] = {}
                for ident, entry in src_items.items():
                    if not isinstance(entry, dict):
                        continue
                    fname = entry.get("filename")
                    if entry.get("status") == "skipped" or not isinstance(fname, str) or not fname:
                        _merge_manifest_entry(merged_items, ident, entry)
                    else:
                        entries_by_file.setdefault(fname, []).append((ident, entry))

                def _file_sort_key(path: Path) -> tuple[int, int, str]:
                    m = SEQUENCE_PATTERN.match(path.name)
                    if m:
                        try:
                            return (0, int(m.group("num")), path.name.lower())
                        except ValueError:
                            pass
                    return (1, 0, path.name.lower())

                disk_files = sorted(
                    (
                        p
                        for p in src_kind_dir.iterdir()
                        if p.is_file()
                        and p.name != MANIFEST_FILENAME
                        and not p.name.endswith(".part")
                    ),
                    key=_file_sort_key,
                )

                in_place_dir = src_kind_dir.resolve() == dest_kind_dir.resolve()
                for src_file in disk_files:
                    file_media_type = _kind_name_to_media_type(kind_name, src_file.suffix)
                    file_entries = entries_by_file.get(src_file.name, [])
                    seq_match = SEQUENCE_PATTERN.match(src_file.name)
                    already_target_named = (
                        in_place_dir
                        and seq_match is not None
                        and seq_match.group("username").lower() == safe_target.lower()
                    )

                    if already_target_named:
                        dest_file = src_file
                    else:
                        pub_date: str | None = (
                            seq_match.group("date")
                            if seq_match and seq_match.group("date")
                            else None
                        )
                        if not pub_date:
                            for _ident, ent in file_entries:
                                pub_date = format_published_date_utc(ent.get("published_timestamp"))
                                if pub_date:
                                    break
                        ext = src_file.suffix.lstrip(".") or "bin"
                        seq = get_next_sequence_number(dest_kind_dir, safe_target, file_media_type)
                        candidate_name = format_sequential_filename(
                            safe_target,
                            file_media_type,
                            seq,
                            ext,
                            published_date=pub_date,
                        )
                        dest_file = dest_kind_dir / candidate_name
                        while dest_file.exists():
                            seq += 1
                            candidate_name = format_sequential_filename(
                                safe_target,
                                file_media_type,
                                seq,
                                ext,
                                published_date=pub_date,
                            )
                            dest_file = dest_kind_dir / candidate_name
                        shutil.move(str(src_file), str(dest_file))
                        old_to_new_path[str(src_file)] = str(dest_file)
                        files_moved += 1

                    for ident, ent in file_entries:
                        updated_ent = dict(ent)
                        updated_ent["filename"] = dest_file.name
                        _merge_manifest_entry(merged_items, ident, updated_ent)
                        ts_val = updated_ent.get("published_timestamp")
                        if isinstance(ts_val, (int, float)) and ts_val > 0:
                            timestamps_by_filename[dest_file.name] = float(ts_val)

            if merged_items or any(
                p.is_file() and p.name != MANIFEST_FILENAME for p in dest_kind_dir.iterdir()
            ):
                _write_manifest(
                    dest_kind_dir,
                    {"version": MANIFEST_VERSION, "items": merged_items},
                )
                total_manifest_entries += len(merged_items)

        if default_config.chronological_date_naming:
            kind_mt = _kind_name_to_media_type(kind_name)
            if isinstance(kind_mt, _MediaType):
                renamed = resequence_chronological_files(
                    dest_kind_dir,
                    safe_target,
                    kind_mt,
                    timestamps_by_filename=timestamps_by_filename,
                )
                if renamed:
                    apply_renames(renamed)
                    inverse_paths = {new_s: old_s for old_s, new_s in old_to_new_path.items()}
                    for old_p, new_p in renamed:
                        old_s = str(old_p)
                        new_s = str(new_p)
                        orig_s = inverse_paths.pop(old_s, old_s)
                        old_to_new_path[orig_s] = new_s
                        inverse_paths[new_s] = orig_s

    repo = repository or default_repository
    remapped_db = 0
    if old_to_new_path:
        try:
            remapped_db = repo.remap_download_paths(old_to_new_path)
        except Exception as exc:
            logger.debug("Could not remap download_tasks during folder merge: %s", exc)

    deleted_sources: list[str] = []
    for src_dir in sources:
        if src_dir.resolve() == target_user_dir.resolve():
            continue
        _invalidate_manifest_tree(src_dir)
        if src_dir.exists() and src_dir.is_dir():
            shutil.rmtree(src_dir)
            deleted_sources.append(str(src_dir))

    _invalidate_manifest_tree(target_user_dir)
    return {
        "merged": True,
        "platform": platform_name,
        "target_username": safe_target,
        "target_path": str(target_user_dir),
        "deleted_sources": deleted_sources,
        "files_moved": files_moved,
        "manifest_entries": total_manifest_entries,
        "remapped_db_tasks": remapped_db,
    }


__all__ = [
    "MANIFEST_FILENAME",
    "annotate_items",
    "apply_renames",
    "delete_user_folder",
    "enqueue_record_download",
    "flush_manifest_writes",
    "load_manifest",
    "manifest_path",
    "media_identity",
    "merge_user_folders",
    "purge_deleted_db_records",
    "record_download",
    "record_downloads_batch",
    "record_skipped",
    "remove_file",
    "remove_files",
    "scan_download_library",
    "status_for",
    "unskip_entry_by_id",
    "unskip_items",
]
