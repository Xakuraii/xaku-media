"""Destination folder layout for downloaded media.

Every download lands in a per-platform, per-user library so files from
different accounts never mix:

    <download_dir>/Youtube/<username>/Videos/<username>-vdo-1.mp4
    <download_dir>/Youtube/<username>/Images/<username>-img-1.jpg
    <download_dir>/Facebook/<username>/Videos/...
    <download_dir>/Instagram/<username>/Videos/...
    <download_dir>/Tiktok/<username>/Images/...
    <download_dir>/X/<username>/Videos/...

Platform folders use their public display names (``Youtube``, ``Tiktok``,
``X``). Every other site shares one mixed ``Others`` folder so unnamed sources
never scatter into one-off directories.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from ..core.config import default_config
from ..models.media import MediaItem, MediaType
from ..utils.naming import sanitize_username

_PLATFORM_ALIASES = {
    "tiktok": "tiktok",
    "facebook": "facebook",
    "fb": "facebook",
    "instagram": "instagram",
    "insta": "instagram",
    "twitter": "x",
    "x": "x",
    "x.com": "x",
    "youtube": "youtube",
}

_HOST_ALIASES = {
    "tiktok.com": "tiktok",
    "facebook.com": "facebook",
    "fb.com": "facebook",
    "fb.watch": "facebook",
    "instagram.com": "instagram",
    "instagr.am": "instagram",
    "x.com": "x",
    "twitter.com": "x",
    "youtube.com": "youtube",
    "youtu.be": "youtube",
}

# Public folder names shown in the download library.
_PLATFORM_FOLDERS = {
    "tiktok": "Tiktok",
    "facebook": "Facebook",
    "instagram": "Instagram",
    "x": "X",
    "youtube": "Youtube",
}

_KIND_FOLDERS = {
    MediaType.VIDEO: "Videos",
    MediaType.IMAGE: "Images",
    MediaType.AUDIO: "Audio",
}

_GENERIC_PLATFORMS = {
    "",
    "gallery",
    "direct",
    "ytdlp",
    "gallerydl",
    "media",
    "unknown",
    "web",
    "generic",
    "html",
    "other",
    "others",
}


def _normalize_platform(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = value.strip().lower()
    if cleaned in _PLATFORM_ALIASES:
        return _PLATFORM_ALIASES[cleaned]
    # Only longer markers are matched inside a label (e.g. "TikTok - videos").
    # Short ones like "x" or "fb" would otherwise match any host ("example").
    for marker, platform in _PLATFORM_ALIASES.items():
        if len(marker) >= 4 and marker in cleaned:
            return platform
    if cleaned in _GENERIC_PLATFORMS:
        return None
    # A provider-specific category such as "artstation" is still a useful
    # browse folder. Keep it filesystem-safe and bounded.
    safe = sanitize_username(cleaned, fallback="")
    return safe or None


def _host_platform(url: str | None) -> str | None:
    if not url:
        return None
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return None
    if host.startswith(("www.", "m.")):
        host = host.split(".", 1)[1]
    for domain, platform in _HOST_ALIASES.items():
        if host == domain or host.endswith(f".{domain}"):
            return platform
    # Any non-focus host belongs to Others rather than substring-matching focus aliases.
    safe = sanitize_username(host.split(".", 1)[0], fallback="")
    return safe or "other"


def platform_key(media_item: MediaItem) -> str:
    """Return the normalized platform key (``youtube``, ``x``, ``tiktok``...)."""
    extra = media_item.metadata_extra or {}
    for candidate in (
        extra.get("extractor"),
        extra.get("platform"),
        extra.get("site"),
    ):
        normalized = _normalize_platform(str(candidate) if candidate else None)
        if normalized:
            return normalized

    for url in (
        media_item.post_url,
        media_item.source_url,
        media_item.original_url,
    ):
        normalized = _host_platform(url)
        if normalized:
            return normalized
    return "other"


def platform_folder(media_item: MediaItem) -> str:
    """Return the display folder for the media item's platform."""
    key = platform_key(media_item)
    if key in _PLATFORM_FOLDERS:
        return _PLATFORM_FOLDERS[key]
    # Every unlisted site shares one mixed library instead of a per-site folder.
    return "Others"


_FB_RESERVED_PATH_SEGMENTS = frozenset(
    {
        "watch",
        "reel",
        "reels",
        "share",
        "photo",
        "photos",
        "video",
        "videos",
        "stories",
        "story",
        "groups",
        "events",
        "marketplace",
        "gaming",
        "profile.php",
        "permalink.php",
        "story.php",
        "ajax",
        "plugins",
        "sharer",
        "media",
    }
)


def _dir_has_entries(path: Path) -> bool:
    try:
        if not path.is_dir():
            return False
        with os.scandir(path) as entries:
            return any(True for _ in entries)
    except OSError:
        return False


def _extract_fb_url_slug(url: str | None) -> str | None:
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if not (
        host == "facebook.com"
        or host.endswith(".facebook.com")
        or host in ("fb.com", "fb.watch")
    ):
        return None
    segs = [seg for seg in (parts.path or "").split("/") if seg]
    if not segs:
        return None
    first = segs[0]
    if first.lower() in _FB_RESERVED_PATH_SEGMENTS:
        return None
    if len(segs) >= 2 and segs[0].lower() == "people":
        return segs[1]
    return first


def _facebook_folder_candidates(media_item: MediaItem, primary: str) -> list[str]:
    extra = media_item.metadata_extra or {}
    candidates: list[str] = [primary]

    def _add(raw: Any) -> None:
        if not isinstance(raw, str):
            return
        cleaned = raw.strip()
        if not cleaned or cleaned.lower() in _FB_RESERVED_PATH_SEGMENTS:
            return
        safe = sanitize_username(cleaned, fallback="")
        if safe and safe not in candidates:
            candidates.append(safe)

    _add(extra.get("profile_slug"))
    _add(_extract_fb_url_slug(media_item.source_url))
    _add(_extract_fb_url_slug(media_item.post_url))
    _add(extra.get("author_display_name"))
    return candidates


def user_folder(media_item: MediaItem, base_dir: Path | str | None = None) -> str:
    """Return the sanitized author folder name for the media item.

    For Facebook creators whose past downloads used either their vanity slug or
    display name, reuses an existing non-empty folder under ``<root>/Facebook``
    so one creator does not split across two directories.
    """
    primary = sanitize_username(media_item.author or "media")
    if platform_key(media_item) != "facebook":
        return primary

    candidates = _facebook_folder_candidates(media_item, primary)
    if len(candidates) <= 1:
        return primary

    root = Path(base_dir) if base_dir else default_config.download_dir
    plat_dir = root / platform_folder(media_item)
    if not plat_dir.is_dir():
        return primary

    if _dir_has_entries(plat_dir / primary):
        return primary

    try:
        existing_dirs = {
            entry.name.lower(): entry
            for entry in os.scandir(plat_dir)
            if entry.is_dir()
        }
    except OSError:
        return primary

    for candidate in candidates:
        matched = existing_dirs.get(candidate.lower())
        if matched and _dir_has_entries(Path(matched.path)):
            return matched.name

    return primary


_RESERVED_ALBUM_NAMES = frozenset({"images", "videos", "audio", "collections"})


def album_rule_key(source_url: str) -> str:
    """Return a stable canonical key for saved album destination rules."""
    from ..scanning.favorite_cache import canonical_source_cache_key

    base = canonical_source_cache_key(source_url)
    if not base:
        return ""
    try:
        parts = urlsplit((source_url or "").strip())
        host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("m.")
        path = (parts.path or "").rstrip("/").lower()
        query = parse_qs(parts.query)
        if host in ("facebook.com", "fb.com"):
            extra: dict[str, str] = {}
            if path in ("/media/set", "/photo", "/photo.php"):
                set_id = (query.get("set") or [None])[0]
                if set_id:
                    extra["set"] = set_id
            elif path == "/permalink.php":
                fbid = (query.get("story_fbid") or [None])[0]
                uid = (query.get("id") or [None])[0]
                if fbid:
                    extra["story_fbid"] = fbid
                if uid:
                    extra["id"] = uid
            if extra:
                # Replace any partial query suffix from base when permalink params differ
                root_base = base.split("?", 1)[0]
                return f"{root_base}?{urlencode(sorted(extra.items()))}"
    except ValueError:
        pass
    return base


def album_folder(media_item: MediaItem) -> str | None:
    """Return the sanitized optional album subfolder name for a media item."""
    extra = media_item.metadata_extra or {}
    raw = extra.get("album_folder")
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or cleaned in (".", ".."):
        return None
    safe = sanitize_username(cleaned, fallback="")
    if not safe or safe in (".", "..") or safe.lower() in _RESERVED_ALBUM_NAMES:
        return None
    return safe


def media_kind_folder(media_item: MediaItem) -> str:
    """Return the media-kind subfolder (``Videos``, ``Images``, ``Audio``)."""
    return _KIND_FOLDERS.get(media_item.media_type, "Images")


def destination_directory(media_item: MediaItem, base_dir: Path | str | None = None) -> Path:
    """Build the destination directory for one media item.

    ``base_dir`` is treated as the download root, not the final folder, so an
    explicit target still receives the platform/user/[album/]media-type structure.
    """
    root = Path(base_dir) if base_dir else default_config.download_dir
    base = root / platform_folder(media_item) / user_folder(media_item, base_dir=root)
    album = album_folder(media_item)
    if album:
        return base / album / media_kind_folder(media_item)
    return base / media_kind_folder(media_item)


__all__ = [
    "album_folder",
    "album_rule_key",
    "destination_directory",
    "media_kind_folder",
    "platform_folder",
    "platform_key",
    "user_folder",
]
