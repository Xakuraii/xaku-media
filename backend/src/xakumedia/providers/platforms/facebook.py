"""Facebook discovery provider adapter for profiles, photos, albums, videos, and reels."""

from __future__ import annotations

import base64
import concurrent.futures
import html as html_lib
import json
import random
import re
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from gallery_dl import config as gdl_config
from gallery_dl.exception import (
    AuthenticationError,
    AuthorizationError,
    HttpError,
    NoExtractorError,
    NotFoundError,
)

from ...auth.cookies import get_cookies_dict_from_file
from ...core.config import default_config
from ...core.logging import get_logger
from ...exceptions.base import ExtractionError, UnsupportedSourceError, XakuMediaError
from ...models.media import MediaFormatInfo, MediaItem, MediaType
from ...models.post import Post, ProviderCapabilities, ScanOptions
from ...models.url import ClassifiedUrl, UrlCategory
from ...utils.security import validate_url_security
from ..base import (
    CookieAttemptWarnings,
    PageCallback,
    StageProgressTracker,
    TotalCallback,
    WarningCallback,
    host_of,
    lookup_cookie_profile,
    make_media_item,
    make_post,
)
from ..chrome_session import WINDOWS_CHROME_UA
from ..dash import parse_dash_mpd
from ..gallerydl import (
    FACEBOOK_CATEGORY,
    GalleryDlProvider,
    _DiscoveryState,
    _facebook_video_ids,
)

logger = get_logger("providers.facebook")

FACEBOOK_HOSTS = {
    "facebook.com",
    "www.facebook.com",
    "m.facebook.com",
    "fb.com",
    "www.fb.com",
    "fb.watch",
}

REELS_PAGINATION_QUERY_NAME = "ProfileCometAppCollectionReelsRendererPaginationQuery"
REELS_PAGINATION_DEFAULT_DOC_ID = "29259931620295125"

VIDEOS_PAGINATION_QUERY_NAME = "PagesCometChannelTabAllVideosCardImplPaginationQuery"
VIDEOS_PAGINATION_DEFAULT_DOC_ID = "29643863005208862"

TIMELINE_ROOT_QUERY_NAME = "ProfileCometTimelineListViewRootQuery"
TIMELINE_ROOT_DEFAULT_DOC_ID = "29875146502090540"

TIMELINE_FEED_QUERY_NAME = "ProfileCometTimelineFeedQuery"
TIMELINE_FEED_DEFAULT_DOC_ID = "29130548556616574"

TIMELINE_REFETCH_QUERY_NAME = "ProfileCometTimelineFeedRefetchQuery"
TIMELINE_REFETCH_DEFAULT_DOC_ID = "29533161072987000"

TILES_PAGINATION_QUERY_NAME = "ProfileCometTilesFeedPaginationQuery"
TILES_PAGINATION_DEFAULT_DOC_ID = "28137111635965845"

HIGHLIGHTS_VIEW_PAGINATION_QUERY_NAME = "ProfileCometFeaturedHighlightsViewPaginationQuery"
HIGHLIGHTS_VIEW_PAGINATION_DEFAULT_DOC_ID = "28107877335503332"

PHOTOS_PAGINATION_QUERY_NAME = "ProfileCometAppCollectionPhotosRendererPaginationQuery"
PHOTOS_PAGINATION_DEFAULT_DOC_ID = "27028962643386672"

ALBUMS_PAGINATION_QUERY_NAME = "ProfileCometAppCollectionAlbumsRendererPaginationQuery"
ALBUMS_PAGINATION_DEFAULT_DOC_ID = "27733032642961647"

GRID_PAGINATION_QUERY_NAME = "ProfileCometAppCollectionGridRendererPaginationQuery"
GRID_PAGINATION_DEFAULT_DOC_ID = "29456384243948155"

ALBUM_VIEW_ROOT_QUERY_NAME = "ProfileCometLegacyAlbumViewRootQuery"
ALBUM_VIEW_ROOT_DEFAULT_DOC_ID = "29787214634301043"

ALBUM_GRID_PAGINATION_QUERY_NAME = "ProfileCometLegacyAlbumGridViewPaginationQuery"
ALBUM_GRID_PAGINATION_DEFAULT_DOC_ID = "34407011978913359"

STORIES_CONTENT_QUERY_NAME = "StoriesSuspenseContentPaneRootWithEntryPointQuery"
STORIES_CONTENT_DEFAULT_DOC_ID = "29556157090686900"

_DOC_ID_CACHE: dict[str, str] = {
    REELS_PAGINATION_QUERY_NAME: REELS_PAGINATION_DEFAULT_DOC_ID,
    VIDEOS_PAGINATION_QUERY_NAME: VIDEOS_PAGINATION_DEFAULT_DOC_ID,
    TIMELINE_ROOT_QUERY_NAME: TIMELINE_ROOT_DEFAULT_DOC_ID,
    TIMELINE_FEED_QUERY_NAME: TIMELINE_FEED_DEFAULT_DOC_ID,
    TIMELINE_REFETCH_QUERY_NAME: TIMELINE_REFETCH_DEFAULT_DOC_ID,
    TILES_PAGINATION_QUERY_NAME: TILES_PAGINATION_DEFAULT_DOC_ID,
    HIGHLIGHTS_VIEW_PAGINATION_QUERY_NAME: HIGHLIGHTS_VIEW_PAGINATION_DEFAULT_DOC_ID,
    PHOTOS_PAGINATION_QUERY_NAME: PHOTOS_PAGINATION_DEFAULT_DOC_ID,
    ALBUMS_PAGINATION_QUERY_NAME: ALBUMS_PAGINATION_DEFAULT_DOC_ID,
    GRID_PAGINATION_QUERY_NAME: GRID_PAGINATION_DEFAULT_DOC_ID,
    ALBUM_VIEW_ROOT_QUERY_NAME: ALBUM_VIEW_ROOT_DEFAULT_DOC_ID,
    ALBUM_GRID_PAGINATION_QUERY_NAME: ALBUM_GRID_PAGINATION_DEFAULT_DOC_ID,
    STORIES_CONTENT_QUERY_NAME: STORIES_CONTENT_DEFAULT_DOC_ID,
}

MAX_EMPTY_CURSOR_PAGES = 8
_DOC_ID_PROBE_MISSES: set[str] = set()
_DOC_ID_BUNDLE_LOCK = threading.Lock()
_DOC_ID_DISK_LOADED = False
_DOC_ID_TTL_SECONDS = 7 * 86400.0

_FLAGGED_COOLDOWN_SECONDS = 1800.0
_WARM_ACCESS_TTL_SECONDS = 1800.0
_SAFETY_LOCK = threading.Lock()
_FLAGGED_COOKIE_COOLDOWNS: dict[str, float] = {}
_WARM_ACCESS_CACHE: dict[tuple[str, str], tuple[float, dict[str, bool]]] = {}
_COOKIE_SESSION_LOCKS: dict[str, threading.Lock] = {}


class FacebookSessionHaltedError(ExtractionError):
    """Raised immediately when Facebook signals a checkpoint, restriction, or rate limit."""

    fatal_session_halt = True


def clear_facebook_session_guards() -> None:
    """Reset in-memory session cooldowns and warm-access cache (mainly for tests)."""
    with _SAFETY_LOCK:
        _FLAGGED_COOKIE_COOLDOWNS.clear()
        _WARM_ACCESS_CACHE.clear()


def _get_cookie_session_lock(key: str) -> threading.Lock:
    with _SAFETY_LOCK:
        lock = _COOKIE_SESSION_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _COOKIE_SESSION_LOCKS[key] = lock
        return lock


def _record_cookie_cooldown(
    keys: list[str | None],
    seconds: float = _FLAGGED_COOLDOWN_SECONDS,
) -> None:
    until = time.time() + max(60.0, seconds)
    with _SAFETY_LOCK:
        for k in keys:
            if k:
                _FLAGGED_COOKIE_COOLDOWNS[k] = max(_FLAGGED_COOKIE_COOLDOWNS.get(k, 0.0), until)


def _is_cookie_in_cooldown(keys: list[str | None]) -> float:
    now = time.time()
    with _SAFETY_LOCK:
        for k in keys:
            if not k:
                continue
            until = _FLAGGED_COOKIE_COOLDOWNS.get(k, 0.0)
            if until > now:
                return until - now
            if k in _FLAGGED_COOKIE_COOLDOWNS:
                del _FLAGGED_COOKIE_COOLDOWNS[k]
    return 0.0


def _jazoest_for_dtsg(fb_dtsg: str) -> str:
    """Compute Facebook's ``jazoest`` CSRF integrity checksum from ``fb_dtsg``."""
    return "2" + str(sum(ord(ch) for ch in fb_dtsg))


def _extractor_has_c_user(extractor: Any) -> tuple[bool, str]:
    for c in getattr(extractor, "cookies", None) or ():
        if getattr(c, "name", "") == "c_user" and getattr(c, "value", ""):
            return True, str(c.value)
    cached_uid = str(getattr(extractor, "_xaku_c_user_id", "") or "")
    return bool(cached_uid), cached_uid


def _detect_facebook_integrity_signal(
    resp: Any,
    *,
    had_c_user: bool = False,
    allow_logged_out_marker: bool = True,
) -> str | None:
    """Return a clear reason when Facebook indicates automation warning, checkpoint, or 429."""
    if resp is None:
        return None
    status = int(getattr(resp, "status_code", 200) or 200)
    if status == 429:
        return "Facebook rate-limited this session (HTTP 429)."

    resp_url = str(getattr(resp, "url", "") or "").lower()
    if any(
        seg in resp_url
        for seg in ("/checkpoint", "/login/", "/recover/", "/two_step_verification", "/disabled")
    ):
        return "Facebook redirected to a security check or login verification page."

    body = getattr(resp, "text", "") or ""
    if not body:
        return None
    sample = body[:120_000].lower()

    warning_markers = (
        "we suspect automated",
        "automated behavior",
        "you can't create multiple sessions",
        "you're temporarily restricted",
        "temporarily blocked",
        "checkpoint_required",
    )
    if any(marker in sample for marker in warning_markers):
        return "Facebook flagged automated activity or a temporary restriction."

    gql_error_markers = (
        '"error":1357004',
        '"error":1357001',
        '"error":1675004',
        '"code":1675004',
        '"errorsummary":"temporarily blocked"',
    )
    compact_sample = sample.replace(" ", "")
    if any(marker in compact_sample for marker in gql_error_markers):
        return "Facebook returned an account or rate-limit security error."

    if allow_logged_out_marker and had_c_user:
        if '"account_id":"0"' in compact_sample or '"user_id":"0"' in compact_sample:
            return "Facebook logged out this session mid-scan."
    return None

_RE_NON_PROFILE_SEGMENTS = {
    "reel",
    "reels",
    "watch",
    "photo",
    "photo.php",
    "media",
    "permalink.php",
    "story.php",
    "video.php",
    "video",
    "groups",
    "events",
    "share",
    "login",
    "hashtag",
    "marketplace",
    "gaming",
    "plugins",
}

_RE_SINGLE_VIDEO_ID = re.compile(r"/(?:reel|videos?|watch)/(\d+)|[?&](?:v|video_id)=(\d+)")

parse_facebook_dash_mpd = parse_dash_mpd


@dataclass(frozen=True)
class FacebookTarget:
    """Normalized representation of a Facebook URL and its requested scope."""

    # "profile" | "reels" | "videos" | "photos" | "video" | "stories" | "gallery"
    scope: str
    profile_base: str | None
    canonical_gallery_url: str
    video_id: str | None = None


def _decode_js_escaped_url(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    if "\\u" in text or "\\/" in text:
        try:
            text = json.loads(f'"{text}"')
        except Exception:
            text = text.replace("\\/", "/")
    return html_lib.unescape(text)


def _extract_json_object_after(clean_html: str, key: str) -> dict[str, Any] | None:
    """Decode the JSON object immediately following ``"<key>":`` in SSR HTML."""
    decoder = json.JSONDecoder()
    marker = f'"{key}":'
    start = 0
    while True:
        idx = clean_html.find(marker, start)
        if idx < 0:
            return None
        brace = clean_html.find("{", idx + len(marker))
        if brace < 0 or brace - (idx + len(marker)) > 8:
            start = idx + len(marker)
            continue
        try:
            obj, _ = decoder.raw_decode(clean_html, brace)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
        start = idx + len(marker)


def _extract_connection_info(
    clean_html: str,
    field_name: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Extract a Relay connection dict (edges + page_info) and its enclosing node id.

    Works regardless of JSON key ordering inside ``page_info`` or ``edges``.
    """
    marker = f'"{field_name}":'
    decoder = json.JSONDecoder()
    idx = 0
    while True:
        pos = clean_html.find(marker, idx)
        if pos < 0:
            return None, None
        brace = clean_html.find("{", pos + len(marker))
        if brace < 0 or brace - (pos + len(marker)) > 8:
            idx = pos + len(marker)
            continue
        try:
            conn, end_pos = decoder.raw_decode(clean_html, brace)
            if isinstance(conn, dict) and "page_info" in conn:
                near_tail = clean_html[end_pos : end_pos + 250]
                m_id = re.search(r'"id"\s*:\s*"([^"]+)"', near_tail)
                if m_id is not None:
                    return conn, m_id.group(1)
                head = clean_html[max(0, pos - 600) : pos]
                head_ids = re.findall(r'"id"\s*:\s*"([^"]+)"', head)
                if head_ids:
                    return conn, head_ids[-1]
                far_tail = clean_html[end_pos + 250 : end_pos + 800]
                m_far = re.search(r'"id"\s*:\s*"([^"]+)"', far_tail)
                return conn, (m_far.group(1) if m_far else None)
        except Exception:
            # Fallback if truncated/non-JSON before full block closes: find page_info object nearby.
            window = clean_html[brace : brace + 25000]
            pinfo = _extract_json_object_after(window, "page_info")
            if pinfo is not None:
                m_id = re.search(r'\},\s*"id"\s*:\s*"([^"]+)"', window)
                if m_id is None:
                    head = clean_html[max(0, pos - 600) : pos]
                    head_ids = re.findall(r'"id"\s*:\s*"([^"]+)"', head)
                    if head_ids:
                        return {"edges": [], "page_info": pinfo}, head_ids[-1]
                return {"edges": [], "page_info": pinfo}, (m_id.group(1) if m_id else None)
        idx = pos + len(marker)


def _parse_facebook_url(url: str) -> FacebookTarget:
    """Classify any Facebook URL into a normalized scope + profile base."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return FacebookTarget(scope="gallery", profile_base=None, canonical_gallery_url=url)

    host = (parts.hostname or "").lower()
    if host == "fb.watch":
        return FacebookTarget(scope="video", profile_base=None, canonical_gallery_url=url)

    path = parts.path.strip("/")
    segments = [seg for seg in path.split("/") if seg]
    query = parse_qs(parts.query)

    # /profile.php?id=<NUM>[&sk=...]
    if segments and segments[0].lower() == "profile.php":
        pid = (query.get("id") or [""])[0].strip()
        if pid:
            base = f"https://www.facebook.com/{pid}"
            sk = (query.get("sk") or [""])[0].strip().lower()
            if sk in ("reels_tab", "reels"):
                return FacebookTarget(
                    scope="reels",
                    profile_base=base,
                    canonical_gallery_url=f"{base}/reels",
                )
            if sk in ("videos", "videos_by"):
                return FacebookTarget(
                    scope="videos",
                    profile_base=base,
                    canonical_gallery_url=f"{base}/videos",
                )
            if sk in ("photos", "photos_by", "photos_albums", "photos_all", "photos_of"):
                tab = (
                    "photos_albums"
                    if sk == "photos_albums"
                    else ("photos_by" if sk == "photos_by" else "photos")
                )
                return FacebookTarget(
                    scope="photos",
                    profile_base=base,
                    canonical_gallery_url=f"{base}/{tab}",
                )
            return FacebookTarget(
                scope="profile",
                profile_base=base,
                canonical_gallery_url=base,
            )

    # /people/<slug>/<NUM>
    if len(segments) >= 3 and segments[0].lower() == "people" and segments[2].isdigit():
        base = f"https://www.facebook.com/{segments[2]}"
        return FacebookTarget(scope="profile", profile_base=base, canonical_gallery_url=base)

    # Story / Highlight bucket URLs: /stories/<bucket_id>[/<story_id>] or /stories/highlights/<id>
    if (
        len(segments) >= 2
        and segments[0].lower() == "stories"
        and segments[1].lower() not in ("archive", "settings", "create")
    ):
        if segments[1].lower() == "highlights":
            if len(segments) < 3:
                return FacebookTarget(scope="gallery", profile_base=None, canonical_gallery_url=url)
            bucket_id = segments[2]
        else:
            bucket_id = segments[1]
        return FacebookTarget(
            scope="stories",
            profile_base=None,
            canonical_gallery_url=f"https://www.facebook.com/stories/{bucket_id}",
            video_id=bucket_id,
        )

    # Single video/reel/watch/share URLs
    vid_match = _RE_SINGLE_VIDEO_ID.search(url)
    if (
        (segments and segments[0].lower() in ("reel", "watch", "video.php"))
        or (len(segments) >= 2 and segments[1].lower() == "videos" and len(segments) >= 3)
        or (
            len(segments) >= 2
            and segments[0].lower() == "share"
            and segments[1].lower() in ("r", "v")
        )
    ):
        vid = None
        if vid_match:
            vid = vid_match.group(1) or vid_match.group(2)
        return FacebookTarget(
            scope="video",
            profile_base=None,
            canonical_gallery_url=url,
            video_id=vid,
        )

    # Non-profile gallery/photo/post/group URLs
    if (
        not segments
        or segments[0].lower() in _RE_NON_PROFILE_SEGMENTS
        or (len(segments) >= 2 and segments[1].lower() in ("posts", "permalink"))
        or "fbid" in query
        or "set" in query
    ):
        # Single photo with photo/... sub-path is gallery
        return FacebookTarget(scope="gallery", profile_base=None, canonical_gallery_url=url)

    # Profile + optional tab
    owner = segments[0]
    base = f"https://www.facebook.com/{owner}"
    if len(segments) == 1:
        return FacebookTarget(scope="profile", profile_base=base, canonical_gallery_url=base)

    tab = segments[1].lower()
    if tab in ("reels", "reels_tab", "reel"):
        return FacebookTarget(
            scope="reels",
            profile_base=base,
            canonical_gallery_url=f"{base}/reels",
        )
    if tab in ("videos", "videos_by", "video"):
        return FacebookTarget(
            scope="videos",
            profile_base=base,
            canonical_gallery_url=f"{base}/videos",
        )
    if tab in (
        "photos",
        "photos_by",
        "photos_albums",
        "photos_of",
        "photo",
        "photo_by",
        "photo_albums",
        "photo_of",
    ):
        normalized_tab = (
            "photos_albums"
            if tab in ("photos_albums", "photo_albums")
            else ("photos_by" if tab in ("photos_by", "photo_by") else "photos")
        )
        return FacebookTarget(
            scope="photos",
            profile_base=base,
            canonical_gallery_url=f"{base}/{normalized_tab}",
        )
    if len(segments) == 2 and tab in (
        "about",
        "friends",
        "followers",
        "following",
        "mentions",
        "likes",
        "groups",
        "events",
    ):
        return FacebookTarget(scope="profile", profile_base=base, canonical_gallery_url=base)

    return FacebookTarget(scope="gallery", profile_base=None, canonical_gallery_url=url)


def _extract_tokens_and_preload_vars(
    html_text: str,
) -> tuple[str | None, str | None, dict[str, Any]]:
    clean = html_text.replace("\\/", "/")
    dtsg_match = re.search(r'"DTSGInitialData",\[\],\{"token":"([^"]+)"', clean)
    lsd_match = re.search(r'"LSD",\[\],\{"token":"([^"]+)"', clean)
    preload_vars: dict[str, Any] = {}
    decoder = json.JSONDecoder()
    for m in re.finditer(r'"variables":(\{"collectionToken")', clean):
        try:
            parsed, _ = decoder.raw_decode(clean, m.start(1))
            if isinstance(parsed, dict):
                preload_vars = parsed
                break
        except Exception:
            continue
    return (
        dtsg_match.group(1) if dtsg_match else None,
        lsd_match.group(1) if lsd_match else None,
        preload_vars,
    )


def _extract_preloader_query(
    clean_html: str,
    preloader_prefix: str,
    query_name: str | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """Safely extract ``(query_id, variables_dict)`` for a Relay preloader JSON block."""
    pattern = (
        rf'"adp_{re.escape(preloader_prefix)}_[^"]+",'
        r'"queryID":"(\d+)","variables":'
    )
    decoder = json.JSONDecoder()
    for m in re.finditer(pattern, clean_html):
        try:
            variables, end_idx = decoder.raw_decode(clean_html, m.end())
        except Exception:
            continue
        if not isinstance(variables, dict):
            continue
        if query_name:
            tail = clean_html[end_idx : end_idx + len(query_name) + 32]
            if f'"queryName":"{query_name}"' not in tail:
                continue
        return m.group(1), variables
    return None


def _doc_id_cache_path() -> Path:
    return default_config.cache_dir / "fb_doc_ids.json"


def _load_persisted_doc_ids() -> None:
    global _DOC_ID_DISK_LOADED
    with _DOC_ID_BUNDLE_LOCK:
        if _DOC_ID_DISK_LOADED:
            return
        _DOC_ID_DISK_LOADED = True
        path = _doc_id_cache_path()
        try:
            if not path.is_file():
                return
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return
            now = time.time()
            for qname, entry in payload.items():
                if not isinstance(qname, str) or not isinstance(entry, dict):
                    continue
                did = entry.get("doc_id")
                ts = entry.get("ts")
                if (
                    isinstance(did, str)
                    and did.isdigit()
                    and isinstance(ts, (int, float))
                    and now - float(ts) < _DOC_ID_TTL_SECONDS
                ):
                    _DOC_ID_CACHE[qname] = did
        except Exception:
            pass


def _save_persisted_doc_ids() -> None:
    path = _doc_id_cache_path()
    now = time.time()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {q: {"doc_id": did, "ts": now} for q, did in _DOC_ID_CACHE.items()}
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass


def _resolve_doc_id_from_bundles(
    html_text: str, query_name: str, force_refresh: bool = False
) -> str:
    _load_persisted_doc_ids()
    if not force_refresh and query_name in _DOC_ID_CACHE:
        return _DOC_ID_CACHE[query_name]
    if query_name in _DOC_ID_PROBE_MISSES and not force_refresh:
        return _DOC_ID_CACHE.get(query_name, "")

    clean = html_text.replace("\\/", "/")
    js_urls = sorted(
        set(
            re.findall(
                r'https://static\.xx\.fbcdn\.net/rsrc\.php/[^"\'\s<>)]+?\.js[^"\'\s<>)]*',
                clean,
            )
        )
    )
    if js_urls:
        # Multi-module Relay bundles carry long composite filenames (>35 chars);
        # scan in bounded small chunks with Chrome UA so we stop immediately upon hit.
        long_urls = [u for u in js_urls if len(u.rsplit("/", 1)[-1]) > 35]
        other_urls = [u for u in js_urls if len(u.rsplit("/", 1)[-1]) <= 35]
        known_pattern = re.compile(
            r'__d\("([A-Za-z0-9_]+)_facebookRelayOperation",\[\],\(function\([^)]*\)\{[a-zA-Z0-9_.]+\s*=\s*"(\d+)"'
        )
        target_found: str | None = None
        client_headers = {"User-Agent": WINDOWS_CHROME_UA, "Accept": "*/*"}
        with httpx.Client(
            timeout=10.0, follow_redirects=True, headers=client_headers
        ) as client:

            def _probe(url: str) -> list[tuple[str, str]]:
                try:
                    resp = client.get(url)
                    if resp.status_code == 200 and "_facebookRelayOperation" in resp.text:
                        return known_pattern.findall(resp.text)
                except Exception:
                    return []
                return []

            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                for batch in (long_urls, other_urls[:120]):
                    if not batch:
                        continue
                    for idx in range(0, len(batch), 6):
                        chunk = batch[idx : idx + 6]
                        for matches in pool.map(_probe, chunk):
                            if not matches:
                                continue
                            with _DOC_ID_BUNDLE_LOCK:
                                for q_found, did_found in matches:
                                    if q_found in _DOC_ID_CACHE or q_found == query_name:
                                        _DOC_ID_CACHE[q_found] = did_found
                                        _DOC_ID_PROBE_MISSES.discard(q_found)
                                    if q_found == query_name:
                                        target_found = did_found
                        if target_found:
                            with _DOC_ID_BUNDLE_LOCK:
                                _save_persisted_doc_ids()
                            return target_found

        with _DOC_ID_BUNDLE_LOCK:
            _DOC_ID_PROBE_MISSES.add(query_name)

    return _DOC_ID_CACHE.get(
        query_name,
        REELS_PAGINATION_DEFAULT_DOC_ID
        if query_name == REELS_PAGINATION_QUERY_NAME
        else VIDEOS_PAGINATION_DEFAULT_DOC_ID,
    )


def _find_nested_connection(obj: Any, conn_keys: tuple[str, ...]) -> dict[str, Any] | None:
    """Locate a Relay connection dict (`edges` + `page_info`) anywhere in a response tree."""
    conn, _ = _find_nested_connection_with_id(obj, conn_keys)
    return conn


def _find_nested_connection_with_id(
    obj: Any,
    conn_keys: tuple[str, ...],
    parent_id: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Locate ``(connection_dict, enclosing_node_id)`` anywhere in a Relay response tree."""
    if isinstance(obj, list):
        for item in obj:
            conn, cid = _find_nested_connection_with_id(item, conn_keys, parent_id)
            if conn is not None:
                return conn, cid
        return None, None
    if not isinstance(obj, dict):
        return None, None
    raw_id = obj.get("id")
    current_id = str(raw_id) if isinstance(raw_id, str) and raw_id else parent_id
    for key in conn_keys:
        val = obj.get(key)
        if isinstance(val, dict) and ("page_info" in val or "edges" in val):
            return val, current_id
    for val in obj.values():
        conn, cid = _find_nested_connection_with_id(val, conn_keys, current_id)
        if conn is not None:
            return conn, cid
    return None, None


def _extract_video_ids_from_edges(edges: Any) -> list[str]:
    """Collect ordered Facebook Video IDs across edge, nested node, and attachment layouts."""
    collected: list[str] = []
    if not isinstance(edges, list):
        return collected
    for edge in edges:
        if not isinstance(edge, dict):
            continue
        node = edge.get("node")
        if not isinstance(node, dict):
            continue
        inner = node.get("node") if isinstance(node.get("node"), dict) else node
        if isinstance(inner, dict):
            typename = str(inner.get("__typename") or "")
            raw_id = inner.get("id")
            inner_url = str(inner.get("url") or "")
            if raw_id and (
                typename == "Video"
                or "/videos/" in inner_url
                or "/reel/" in inner_url
            ):
                collected.append(str(raw_id))
            for att in inner.get("attachments") or []:
                media = att.get("media") if isinstance(att, dict) else None
                if isinstance(media, dict) and media.get("id"):
                    m_type = str(media.get("__typename") or "")
                    if (
                        m_type == "Video"
                        or media.get("playable_url")
                        or media.get("browser_native_sd_url")
                        or media.get("browser_native_hd_url")
                    ):
                        collected.append(str(media["id"]))
        url_field = node.get("url") or (inner.get("url") if isinstance(inner, dict) else None)
        if isinstance(url_field, str):
            m_vid = _RE_SINGLE_VIDEO_ID.search(url_field)
            if m_vid:
                vid = m_vid.group(1) or m_vid.group(2)
                if vid:
                    collected.append(vid)
    return collected


def _parse_ndjson_chunks(text: str) -> list[dict[str, Any]]:
    chunks: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if isinstance(obj, dict) and ("data" in obj or "result" in obj):
            chunks.append(obj)
    return chunks


def _parse_ndjson_primary(text: str) -> dict[str, Any] | None:
    chunks = _parse_ndjson_chunks(text)
    return next((c for c in chunks if "data" in c), None)


_RESERVED_STORY_SEGMENTS = frozenset(
    {"highlights", "create", "archive", "settings", "graphql"}
)
_STORY_URL_RE = re.compile(
    r'(?:https?://(?:[\w.-]+\.)?facebook\.com)?/stories/(?:highlights/)?([A-Za-z0-9._=-]+)(?:[/?#"\'\\&]|$)'
)
_DECODED_BUCKET_ID_RE = re.compile(r"^(?:[A-Za-z_]*Bucket|Story[A-Za-z_]*):(\d{6,})(?::.*)?$")


def _decode_bucket_id_candidates(raw_val: str) -> list[str]:
    """Return raw token plus decoded numeric bucket ID if raw_val is base64 Relay Bucket ID."""
    out = [raw_val]
    if raw_val.isdigit() or len(raw_val) < 8 or not re.fullmatch(r"[A-Za-z0-9+/=_-]+", raw_val):
        return out
    try:
        padded = raw_val.replace("-", "+").replace("_", "/")
        padded += "=" * (-len(padded) % 4)
        decoded = base64.b64decode(padded, validate=True).decode("ascii")
    except Exception:
        return out
    m_dec = _DECODED_BUCKET_ID_RE.match(decoded)
    if m_dec and m_dec.group(1) not in out:
        out.append(m_dec.group(1))
    return out


_NON_BUCKET_RELAY_PREFIXES = (
    "User:",
    "Page:",
    "Photo:",
    "Video:",
    "Comment:",
    "Feedback:",
    "Application:",
    "Group:",
    "Event:",
    "ProfileTile",
)


def _resolve_bucket_token(raw: Any, *, allow_opaque: bool = False) -> str | None:
    """Resolve a numeric or StoryBucket-encoded token, rejecting non-bucket Relay IDs."""
    if not isinstance(raw, (str, int)):
        return None
    val = str(raw).strip()
    if not val:
        return None
    if val.isdigit():
        return val
    candidates = _decode_bucket_id_candidates(val)
    if len(candidates) > 1 and candidates[1].isdigit():
        return candidates[1]
    # Never treat base64 User/Page/Photo/Video global IDs as story buckets.
    if re.fullmatch(r"[A-Za-z0-9+/=_-]{8,}", val):
        try:
            padded = val.replace("-", "+").replace("_", "/")
            padded += "=" * (-len(padded) % 4)
            decoded = base64.b64decode(padded, validate=True).decode("ascii")
            if decoded.startswith(_NON_BUCKET_RELAY_PREFIXES):
                return None
        except Exception:
            pass
    if (
        allow_opaque
        and re.fullmatch(r"[A-Za-z0-9_=:-]{6,}", val)
        and val not in _RESERVED_STORY_SEGMENTS
    ):
        return val
    return None


def _extract_highlight_bucket_ids(
    html_text: str,
    payloads: list[Any] | None = None,
    *,
    exclude_ids: set[str] | None = None,
) -> list[str]:
    """Collect Story / Featured Highlight bucket IDs from SSR HTML and GraphQL payloads."""
    blocked = set(exclude_ids or ())
    seen: set[str] = set()
    ordered: list[str] = []

    def _record(
        candidate: Any,
        *,
        allow_excluded: bool = False,
        allow_opaque: bool = False,
    ) -> bool:
        token = _resolve_bucket_token(candidate, allow_opaque=allow_opaque)
        if not token or token in seen:
            return False
        if not allow_excluded and token in blocked:
            return False
        seen.add(token)
        ordered.append(token)
        return True

    bucket_keys = {
        "story_bucket",
        "story_buckets",
        "profile_story_bucket",
        "featured_highlights",
        "highlight_units_section",
        "highlight_units",
        "highlight_buckets",
        "profile_intro_card",
        "bucket",
        "buckets",
    }
    story_conn_keys = {"story_bucket", "story_buckets", "profile_story_bucket"}
    story_bucket_typenames = {
        "StoryBucket",
        "UserStoryBucket",
        "PageStoryBucket",
        "HighlightStoryBucket",
        "GroupStoryBucket",
        "ArchivedStoryBucket",
        "StoryRing",
    }

    non_bucket_typenames = {
        "Photo",
        "Video",
        "User",
        "Page",
        "ProfileTileSection",
        "ProfileTileView",
        "ProfileTileItem",
    }
    skip_descend_keys = {
        "story_bucket_owner",
        "owner",
        "actors",
        "delegate_page",
        "cover_card",
        "first_story_to_show",
        "attachments",
        "media",
        "image",
        "viewer_image",
        "stories_tray",
        "tray_buckets",
        "friend_story_buckets",
        "viewer_story_bucket",
        "tray_session_id",
    }

    def _walk_highlight_node(
        obj: Any,
        *,
        inside_bucket: bool,
        in_story_conn: bool = False,
        in_story_item: bool = False,
    ) -> None:
        if isinstance(obj, list):
            for entry in obj:
                _walk_highlight_node(
                    entry,
                    inside_bucket=inside_bucket,
                    in_story_conn=in_story_conn,
                    in_story_item=in_story_item,
                )
            return
        if not isinstance(obj, dict):
            return
        typename = str(obj.get("__typename") or "")
        is_dm_bucket = (
            typename == "DirectMessageThreadBucket"
            or obj.get("__isStoryBucket") == "DirectMessageThreadBucket"
        )
        is_live_camera_story = (
            str(obj.get("camera_post_type") or "").upper() == "STORY"
            or obj.get("first_story_to_show") is not None
        )
        if is_dm_bucket and not is_live_camera_story:
            return

        is_connection = isinstance(obj.get("nodes"), list) or isinstance(obj.get("edges"), list)
        unified = obj.get("unified_stories")
        empty_first_story = (
            "first_story_to_show" in obj
            and obj.get("first_story_to_show") is None
            and not obj.get("url")
            and not (isinstance(unified, dict) and unified.get("edges"))
            and "Highlight" not in typename
        )
        explicitly_empty_story = empty_first_story or (
            isinstance(unified, dict)
            and isinstance(unified.get("edges"), list)
            and len(unified["edges"]) == 0
            and not unified.get("nodes")
            and not obj.get("first_story_to_show")
            and not obj.get("url")
        )
        is_story_bucket_node = (
            not is_connection
            and not explicitly_empty_story
            and typename not in non_bucket_typenames
            and (
                typename in story_bucket_typenames
                or bool(obj.get("__isStoryBucket"))
                or in_story_item
            )
        )
        now_inside = (
            inside_bucket
            or "__isStoryBucket" in obj
            or any(tag in typename for tag in ("Bucket", "Highlight", "Featured"))
        )

        recorded_this_node = False
        can_check_bucket = not explicitly_empty_story and (
            is_story_bucket_node
            or (now_inside and typename not in non_bucket_typenames)
        )
        if not is_connection and can_check_bucket:
            recorded_this_node = _record(
                obj.get("bucket_id"),
                allow_excluded=is_story_bucket_node,
                allow_opaque=is_story_bucket_node,
            )

        for url_key in ("url", "permalink_url"):
            raw_url = obj.get(url_key)
            if not isinstance(raw_url, str):
                continue
            m_url = _STORY_URL_RE.search(raw_url)
            if not m_url:
                continue
            seg = m_url.group(1)
            if seg in _RESERVED_STORY_SEGMENTS:
                continue
            if seg.isdigit() or is_story_bucket_node:
                if _record(seg, allow_excluded=True, allow_opaque=is_story_bucket_node):
                    recorded_this_node = True
                    break

        if not recorded_this_node and not is_connection and can_check_bucket:
            _record(
                obj.get("id"),
                allow_excluded=is_story_bucket_node,
                allow_opaque=is_story_bucket_node,
            )

        for k, v in obj.items():
            if k in skip_descend_keys:
                continue
            next_story_conn = k in story_conn_keys or (in_story_conn and k == "edges")
            next_story_item = (
                (in_story_conn and k in ("nodes", "node"))
                or (in_story_item and k == "node")
            )
            _walk_highlight_node(
                v,
                inside_bucket=now_inside or (k in bucket_keys),
                in_story_conn=next_story_conn,
                in_story_item=next_story_item,
            )

    clean = html_text.replace("\\/", "/") if html_text else ""
    if clean:
        for m_href in _STORY_URL_RE.finditer(clean):
            seg = m_href.group(1)
            if seg.isdigit() and len(seg) >= 6:
                _record(seg, allow_excluded=True)
        for key in (
            "story_bucket",
            "story_buckets",
            "profile_story_bucket",
            "featured_highlights",
            "highlight_units_section",
        ):
            in_sc = key in story_conn_keys
            for m in re.finditer(rf'"{key}":', clean):
                obj = _extract_json_object_after(clean[m.start() :], key)
                if obj is not None:
                    _walk_highlight_node(obj, inside_bucket=True, in_story_conn=in_sc)

    for payload in payloads or ():
        _walk_highlight_node(payload, inside_bucket=False)

    return ordered


def _is_fb_note_story(story: dict[str, Any]) -> bool:
    """Return True for Facebook Messenger/Profile Note cards backed by a user's PFP."""
    if not isinstance(story, dict):
        return False
    for ov in story.get("story_overlays") or ():
        if not isinstance(ov, dict):
            continue
        tn = str(ov.get("__typename") or "")
        is_ov = str(ov.get("__isStoryOverlay") or "")
        if (
            "FBNotes" in tn
            or "FBNotes" in is_ov
            or isinstance(ov.get("msgr_user_rich_status"), dict)
        ):
            return True
    card_info = story.get("story_card_info")
    if isinstance(card_info, dict):
        story_card_type = str(card_info.get("story_card_type") or "").upper()
        if "NOTE" in story_card_type:
            return True
        bucket = card_info.get("bucket")
        if isinstance(bucket, dict):
            camera_type = str(bucket.get("camera_post_type") or "").upper()
            if "NOTE" in camera_type:
                return True
            if camera_type == "STORY" or story_card_type == "STORY":
                return False
            if bucket.get("__isStoryBucket") == "DirectMessageThreadBucket":
                return True
        elif story_card_type == "STORY":
            return False
    return False


def _collect_story_nodes_from_payloads(
    payloads: list[Any],
    *,
    target_bucket_id: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Collect unified story card nodes and bucket owner name from Relay payloads."""
    stories: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    owner_name: str | None = None

    def _is_other_bucket(obj: dict[str, Any]) -> bool:
        typename = str(obj.get("__typename") or "")
        bid = obj.get("id")
        if (
            typename == "DirectMessageThreadBucket"
            or obj.get("__isStoryBucket") == "DirectMessageThreadBucket"
        ) and (not target_bucket_id or str(bid or "") != target_bucket_id):
            return True
        if not target_bucket_id:
            return False
        is_bucket = (
            "__isStoryBucket" in obj
            or "Bucket" in typename
            or "story_bucket_owner" in obj
        )
        if not is_bucket:
            return False
        if isinstance(bid, (str, int)) and str(bid):
            if target_bucket_id in _decode_bucket_id_candidates(str(bid)):
                return False
        bucket_id_field = obj.get("bucket_id")
        if isinstance(bucket_id_field, (str, int)) and str(bucket_id_field) == target_bucket_id:
            return False
        owner_obj = obj.get("story_bucket_owner")
        if isinstance(owner_obj, dict) and str(owner_obj.get("id") or "") == target_bucket_id:
            return False
        raw_url = obj.get("url")
        if isinstance(raw_url, str):
            m_url = _STORY_URL_RE.search(raw_url)
            if m_url and m_url.group(1) == target_bucket_id:
                return False
        return isinstance(bid, (str, int)) and bool(str(bid))

    def _walk(obj: Any) -> None:
        nonlocal owner_name
        if isinstance(obj, list):
            for entry in obj:
                _walk(entry)
            return
        if not isinstance(obj, dict) or _is_other_bucket(obj):
            return
        bucket_owner = obj.get("story_bucket_owner")
        if isinstance(bucket_owner, dict) and not owner_name:
            name = bucket_owner.get("name") or bucket_owner.get("short_name")
            if isinstance(name, str) and name.strip():
                owner_name = name.strip()

        for conn_key in ("unified_stories", "unified_stories_with_notes"):
            conn = obj.get(conn_key)
            if isinstance(conn, dict):
                for edge in conn.get("edges") or ():
                    node = edge.get("node") if isinstance(edge, dict) else None
                    if not isinstance(node, dict):
                        continue
                    nid = str(node.get("id") or len(stories))
                    if nid in seen_ids:
                        continue
                    seen_ids.add(nid)
                    stories.append(node)

        for v in obj.values():
            _walk(v)

    for payload in payloads:
        _walk(payload)
    return stories, owner_name


def _extract_caption_and_timestamp(
    story: dict[str, Any], media: dict[str, Any]
) -> tuple[str | None, float | None]:
    caption: str | None = None
    msg = story.get("message") or media.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("text"), str):
        caption = msg["text"].strip() or None
    elif isinstance(msg, str) and msg.strip():
        caption = msg.strip()

    ts: float | None = None
    tracking_raw = story.get("tracking")
    if isinstance(tracking_raw, str) and (
        "publish_time" in tracking_raw or "creation_time" in tracking_raw
    ):
        m = re.search(r'"(?:publish_time|creation_time)":(\d+)', tracking_raw)
        if m:
            ts = float(m.group(1))
    if ts is None:
        for candidate in (
            media.get("created_time"),
            media.get("publish_time"),
            media.get("creation_time"),
            story.get("creation_time"),
            story.get("created_time"),
            story.get("publish_time"),
        ):
            if isinstance(candidate, bool) or candidate is None:
                continue
            if isinstance(candidate, (int, float)) and candidate > 0:
                ts = float(candidate)
                break
            if isinstance(candidate, str) and candidate.strip().isdigit():
                num = float(candidate.strip())
                if num > 0:
                    ts = num
                    break
    return caption, ts


def _extract_thumbnail_from_media(media: dict[str, Any]) -> str | None:
    pref = media.get("preferred_thumbnail")
    if isinstance(pref, dict):
        img = pref.get("image")
        if isinstance(img, dict) and img.get("uri"):
            return str(img["uri"])
    for key in ("first_frame_thumbnail",):
        val = media.get(key)
        if isinstance(val, str) and val.startswith("http"):
            return val
    img_obj = media.get("thumbnailImage") or media.get("image")
    if isinstance(img_obj, dict) and img_obj.get("uri"):
        return str(img_obj["uri"])
    return None


def _extract_owner_name(story: dict[str, Any], media: dict[str, Any], fallback: str) -> str:
    owner = (
        media.get("owner") or story.get("actors", [{}])[0]
        if isinstance(story.get("actors"), list) and story.get("actors")
        else media.get("owner")
    )
    if isinstance(owner, dict):
        name = owner.get("name") or owner.get("username")
        if name:
            return str(name)
    return fallback


class FacebookProvider(GalleryDlProvider):
    """Dedicated provider for Facebook profiles, photos, albums, videos, and reels."""

    platform_name = "facebook"
    label = "Facebook (gallery-dl)"

    @classmethod
    def match(cls, url: str) -> bool:
        return host_of(url) in FACEBOOK_HOSTS

    def _cookie_candidate_urls(self, url: str) -> tuple[str, ...]:
        return (url, "https://www.facebook.com/")

    def capabilities_for(self, url: str) -> ProviderCapabilities:
        target = _parse_facebook_url(url)
        has_cookies = lookup_cookie_profile(self._cookie_candidate_urls(url)) is not None
        if target.scope == "stories":
            return ProviderCapabilities(
                provider=self.name,
                label=self.label,
                source_type="gallery",
                profile_bulk=False,
                individual_posts=True,
                albums=True,
                images=True,
                videos=True,
                pagination=False,
                requires_auth=not has_cookies,
                has_cookies=has_cookies,
                notes="Facebook Stories and Featured Highlights video/photo extractor.",
            )
        if target.scope in ("profile", "reels", "videos", "photos"):
            return ProviderCapabilities(
                provider=self.name,
                label=self.label,
                source_type="profile",
                profile_bulk=True,
                individual_posts=True,
                albums=target.scope in ("profile", "photos"),
                images=target.scope in ("profile", "photos"),
                videos=target.scope in ("profile", "reels", "videos"),
                pagination=True,
                requires_auth=not has_cookies,
                has_cookies=has_cookies,
                notes=(
                    "Facebook discovery enumerates paginated Reels/Videos via GraphQL "
                    "alongside profile Highlights/Stories, photos, and albums."
                ),
            )
        caps = super().capabilities_for(target.canonical_gallery_url)
        if target.scope == "video":
            caps.source_type = "video"
            caps.videos = True
            caps.images = False
            caps.requires_auth = False if has_cookies else caps.requires_auth
        return caps

    def classify(self, url: str) -> ClassifiedUrl:
        target = _parse_facebook_url(url)
        if target.scope in ("profile", "reels", "videos", "photos"):
            parts = urlsplit(target.canonical_gallery_url)
            return ClassifiedUrl(
                raw_url=url,
                normalized_url=target.canonical_gallery_url,
                category=UrlCategory.CHANNEL,
                platform="facebook",
                domain=parts.netloc or "www.facebook.com",
                author_hint=(target.profile_base or "").rsplit("/", 1)[-1] or None,
                title_hint=(f"{(target.profile_base or '').rsplit('/', 1)[-1]} ({target.scope})"),
                is_supported=True,
                requires_auth=False,
                metadata_extra={"provider": self.name, "facebook_scope": target.scope},
            )
        if target.scope == "video":
            parts = urlsplit(url)
            return ClassifiedUrl(
                raw_url=url,
                normalized_url=url,
                category=UrlCategory.VIDEO_POST,
                platform="facebook",
                domain=parts.netloc or "www.facebook.com",
                author_hint=None,
                title_hint=target.video_id or "Facebook Video",
                is_supported=True,
                requires_auth=False,
                metadata_extra={"provider": self.name, "facebook_scope": "video"},
            )
        return super().classify(target.canonical_gallery_url)

    def _prepare_extractor(self, safe_url: str, cookie_file_override: str | None = None):
        # Pace gallery-dl's own requests comfortably for human-like single-session browsing.
        gdl_config.set(("extractor", FACEBOOK_CATEGORY), "sleep-request", (1.6, 3.2))
        ex = super()._prepare_extractor(safe_url, cookie_file_override=cookie_file_override)
        cur_override = cookie_file_override or self._current_cookie_override()
        if cur_override:
            setattr(ex, "_xaku_cookie_path", cur_override)
        return ex

    @staticmethod
    def _polite_pause(
        extractor: Any,
        cancel_event: threading.Event,
        min_s: float = 1.0,
        max_s: float = 2.2,
    ) -> None:
        """Human-like single-session delay between pages, with periodic rest breaks."""
        if cancel_event.is_set():
            return
        mod = getattr(type(extractor), "__module__", "") or ""
        if mod.startswith("gallery_dl."):
            req_count = int(getattr(extractor, "_xaku_req_count", 0) or 0) + 1
            setattr(extractor, "_xaku_req_count", req_count)
            if req_count % 15 == 0:
                cancel_event.wait(random.uniform(3.5, 6.0))
            else:
                cancel_event.wait(random.uniform(min_s, max_s))

    def _check_response_integrity(
        self,
        extractor: Any,
        resp: Any,
        *,
        allow_logged_out_marker: bool = True,
    ) -> None:
        """Abort scan immediately if Facebook raises a checkpoint, restriction, or 429."""
        had_c_user, c_user_val = _extractor_has_c_user(extractor)
        reason = _detect_facebook_integrity_signal(
            resp,
            had_c_user=had_c_user,
            allow_logged_out_marker=allow_logged_out_marker,
        )
        if not reason:
            return
        cookie_path = (
            getattr(extractor, "_xaku_cookie_path", None)
            or self._current_cookie_override()
        )
        _record_cookie_cooldown([cookie_path, c_user_val])
        setattr(extractor, "_xaku_session_halted", True)
        raise FacebookSessionHaltedError(
            f"{reason} Scan stopped immediately to protect your account. "
            "Wait at least 30 minutes and use a dedicated secondary Facebook account "
            "for bulk scanning."
        )

    @staticmethod
    def _canonical_profile_author(
        profile_base: str | None,
        display_name: str | None = None,
    ) -> tuple[str, str | None]:
        """Return ``(canonical_author, profile_slug)`` without mixing handle and display name."""
        slug = (
            profile_base.rstrip("/").rsplit("/", 1)[-1].strip()
            if profile_base
            else ""
        )
        valid_slug = bool(
            slug
            and slug.lower() not in _RE_NON_PROFILE_SEGMENTS
            and not slug.isdigit()
        )
        clean_display = (
            display_name.strip()
            if isinstance(display_name, str)
            and display_name.strip()
            and display_name.strip().lower() != "facebook"
            else None
        )
        if valid_slug:
            return slug, slug
        if clean_display:
            return clean_display, (slug or None)
        return (slug or "facebook"), (slug or None)

    def _warm_facebook_session(
        self,
        profile_base: str,
        cookie_file_override: str | None = None,
    ):
        with self._using_cookie_override(cookie_file_override):
            extractor = self._prepare_extractor(f"{profile_base}/photos")
        initial_c_user = next(
            (
                str(getattr(c, "value", "") or "")
                for c in (getattr(extractor, "cookies", None) or ())
                if getattr(c, "name", "") == "c_user" and getattr(c, "value", "")
            ),
            "",
        )
        had_c_user = bool(initial_c_user)
        warm_html = ""
        photos_by_url = f"{profile_base}/photos_by"
        try:
            resp = extractor.request(photos_by_url, fatal=False)
            self._check_response_integrity(extractor, resp, allow_logged_out_marker=False)
            if getattr(resp, "status_code", 200) < 400:
                warm_html = getattr(resp, "text", "") or ""
        except FacebookSessionHaltedError:
            raise
        except Exception:
            pass
        if warm_html:
            setattr(extractor, "_xaku_warm_photos_url", photos_by_url)
            setattr(extractor, "_xaku_warm_photos_html", warm_html)
        current_c_user = next(
            (
                str(getattr(c, "value", "") or "")
                for c in (getattr(extractor, "cookies", None) or ())
                if getattr(c, "name", "") == "c_user" and getattr(c, "value", "")
            ),
            "",
        )
        has_c_user = bool(current_c_user)
        logged_out_html = '"ACCOUNT_ID":"0"' in warm_html or '"USER_ID":"0"' in warm_html
        is_expired = bool(had_c_user and (not has_c_user or logged_out_html))
        is_logged_out = bool(is_expired or logged_out_html)
        if is_expired:
            setattr(extractor, "_xaku_session_expired", True)
        if is_logged_out:
            setattr(extractor, "_xaku_session_logged_out", True)
        setattr(extractor, "_xaku_c_user_id", current_c_user or initial_c_user)

        clean_warm = warm_html.replace("\\/", "/")
        warm_lower = clean_warm.lower()
        locked_markers = (
            "locked their profile",
            "locked his profile",
            "locked her profile",
            "this content isn't available",
            "isn't available right now",
            "you must log in",
        )
        is_locked = any(marker in warm_lower for marker in locked_markers)
        has_photo_edges = '"pageItems":{"edges":[{' in clean_warm
        is_friend = (
            '"is_viewer_friend":true' in clean_warm
            or '"friendship_status":"ARE_FRIENDS"' in clean_warm
            or '"friendship_status":"SELF"' in clean_warm
        )
        is_non_friend = (
            not is_friend
            and (
                '"is_viewer_friend":false' in clean_warm
                or '"friendship_status":"CAN_REQUEST"' in clean_warm
                or '"friendship_status":"OUTGOING_REQUEST"' in clean_warm
            )
        )
        if not is_logged_out and not is_locked and not has_photo_edges and cookie_file_override:
            # A locked or friends-only account often returns an empty /photos_by stub;
            # probe the profile root to distinguish a locked profile from an empty one.
            try:
                root_resp = extractor.request(profile_base, fatal=False)
                self._check_response_integrity(
                    extractor, root_resp, allow_logged_out_marker=False
                )
                root_text = (
                    getattr(root_resp, "text", "") or ""
                    if getattr(root_resp, "status_code", 200) < 400
                    else ""
                )
                if root_text:
                    setattr(extractor, "_xaku_warm_root_url", profile_base)
                    setattr(extractor, "_xaku_warm_root_html", root_text)
                root_clean = root_text.replace("\\/", "/")
                root_lower = root_clean.lower()
                if any(marker in root_lower for marker in locked_markers):
                    is_locked = True
                if not is_friend and (
                    '"is_viewer_friend":true' in root_clean
                    or '"friendship_status":"ARE_FRIENDS"' in root_clean
                    or '"friendship_status":"SELF"' in root_clean
                ):
                    is_friend = True
                    is_non_friend = False
                elif not is_friend and (
                    '"is_viewer_friend":false' in root_clean
                    or '"friendship_status":"CAN_REQUEST"' in root_clean
                    or '"friendship_status":"OUTGOING_REQUEST"' in root_clean
                ):
                    is_non_friend = True
            except FacebookSessionHaltedError:
                raise
            except Exception:
                pass

        setattr(extractor, "_xaku_profile_locked", bool(is_locked))
        setattr(extractor, "_xaku_has_photo_edges", bool(has_photo_edges))
        setattr(extractor, "_xaku_is_friend", bool(is_friend))
        setattr(extractor, "_xaku_non_friend", bool(is_non_friend))
        uid_key = str(getattr(extractor, "_xaku_c_user_id", "") or "")
        if uid_key and not is_logged_out:
            now_ts = time.time()
            with _SAFETY_LOCK:
                if len(_WARM_ACCESS_CACHE) >= 256:
                    expired_keys = [
                        k
                        for k, (cached_ts, _) in _WARM_ACCESS_CACHE.items()
                        if (now_ts - cached_ts) >= _WARM_ACCESS_TTL_SECONDS
                    ]
                    for k in expired_keys:
                        _WARM_ACCESS_CACHE.pop(k, None)
                    while len(_WARM_ACCESS_CACHE) >= 256:
                        _WARM_ACCESS_CACHE.pop(next(iter(_WARM_ACCESS_CACHE)), None)
                _WARM_ACCESS_CACHE[(uid_key, profile_base)] = (
                    now_ts,
                    {
                        "is_locked": bool(is_locked),
                        "has_photo_edges": bool(has_photo_edges),
                        "is_friend": bool(is_friend),
                        "is_non_friend": bool(is_non_friend),
                    },
                )
        return extractor

    def _build_video_post_from_formats(
        self,
        *,
        video_id: str,
        source_url: str,
        post_url: str,
        author: str,
        title: str | None,
        thumbnail_url: str | None,
        formats: list[MediaFormatInfo],
        duration_seconds: float | None = None,
        published_ts: float | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> Post | None:
        video_fmts = [
            fmt for fmt in formats if fmt.url and (fmt.video_codec or "none").lower() != "none"
        ]
        if not video_fmts:
            return None

        best_video = video_fmts[0]
        item_width = width or best_video.width
        item_height = height or best_video.height
        created_at = (
            datetime.fromtimestamp(published_ts, tz=UTC) if published_ts is not None else None
        )
        item_meta: dict[str, Any] = {
            "post_key": f"facebook:video:{video_id}",
            "extractor": FACEBOOK_CATEGORY,
        }
        if published_ts is not None:
            item_meta["published_timestamp"] = published_ts

        item = make_media_item(
            provider=self.name,
            source_url=source_url,
            media_url=best_video.url,
            media_type=MediaType.VIDEO,
            post_id="",
            title=title or f"Facebook Video {video_id}",
            author=author or "facebook",
            thumbnail_url=thumbnail_url,
            duration_seconds=duration_seconds,
            width=item_width,
            height=item_height,
            extension=best_video.container or "mp4",
            mime_type=f"video/{best_video.container or 'mp4'}",
            format_info=None,
            provider_media_id=video_id,
            post_url=post_url,
            attachment_index=0,
            metadata_extra=item_meta,
        )
        item.available_formats = formats

        return make_post(
            provider=self.name,
            source_url=source_url,
            post_key=f"facebook:video:{video_id}",
            provider_post_id=video_id,
            author=author or "facebook",
            title=title or f"Facebook Video {video_id}",
            media_items=[item],
            post_url=post_url,
            created_at=created_at,
            metadata_extra={
                "extractor": FACEBOOK_CATEGORY,
                "group_key": f"facebook:video:{video_id}",
            },
        )

    def _graphql_post_raw(
        self,
        extractor: Any,
        *,
        fb_dtsg: str,
        lsd: str,
        friendly_name: str,
        doc_id: str,
        variables: dict[str, Any],
        referer: str,
    ) -> str | None:
        headers = {
            "Accept": "*/*",
            "Content-Type": "application/x-www-form-urlencoded",
            "X-FB-LSD": lsd,
            "X-ASBD-ID": "129477",
            "X-FB-Friendly-Name": friendly_name,
            "Referer": referer,
            "Origin": "https://www.facebook.com",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-origin",
        }
        payload: dict[str, Any] = {
            "__a": "1",
            "__comet_req": "15",
            "fb_dtsg": fb_dtsg,
            "lsd": lsd,
            "fb_api_caller_class": "RelayModern",
            "fb_api_req_friendly_name": friendly_name,
            "variables": json.dumps(variables),
            "server_timestamps": "true",
            "doc_id": doc_id,
        }
        if fb_dtsg:
            payload["jazoest"] = _jazoest_for_dtsg(fb_dtsg)
        cookie_jar = getattr(extractor, "cookies", None)
        if cookie_jar is not None:
            try:
                viewer_uid = next(
                    (
                        str(c.value)
                        for c in cookie_jar
                        if getattr(c, "name", "") == "c_user" and getattr(c, "value", "")
                    ),
                    None,
                )
                if viewer_uid:
                    payload["av"] = viewer_uid
                    payload["__user"] = viewer_uid
            except Exception:
                pass
        for attempt in range(2):
            try:
                resp = extractor.request(
                    "https://www.facebook.com/api/graphql/",
                    method="POST",
                    headers=headers,
                    data=payload,
                    fatal=False,
                )
            except Exception:
                if attempt == 0:
                    time.sleep(2.0)
                    continue
                return None
            self._check_response_integrity(extractor, resp)
            status = getattr(resp, "status_code", 200)
            if status in (500, 502, 503, 504) and attempt == 0:
                time.sleep(2.0)
                continue
            if status >= 400:
                return None
            text = getattr(resp, "text", "") or ""
            if text or attempt == 1:
                return text
            time.sleep(1.0)
        return None

    def _graphql_post(
        self,
        extractor: Any,
        *,
        fb_dtsg: str,
        lsd: str,
        friendly_name: str,
        doc_id: str,
        variables: dict[str, Any],
        referer: str,
    ) -> dict[str, Any] | None:
        raw = self._graphql_post_raw(
            extractor,
            fb_dtsg=fb_dtsg,
            lsd=lsd,
            friendly_name=friendly_name,
            doc_id=doc_id,
            variables=variables,
            referer=referer,
        )
        return _parse_ndjson_primary(raw) if raw else None

    def _extract_formats_from_media_dict(
        self,
        media: dict[str, Any],
    ) -> tuple[list[MediaFormatInfo], float | None]:
        formats: list[MediaFormatInfo] = []
        duration: float | None = None

        vdl = media.get("videoDeliveryLegacyFields") or {}
        mpd_xml = vdl.get("dash_manifest_xml_string") or media.get("dash_manifest")
        if isinstance(mpd_xml, str) and "<MPD" in mpd_xml:
            formats, duration = parse_facebook_dash_mpd(mpd_xml)

        # Also check progressive HD/SD URLs as fallback / muxed alternatives
        progressive_candidates: list[tuple[str, int, str | None]] = []
        for key, label, height in (
            ("browser_native_hd_url", "hd", 720),
            ("playable_url_quality_hd", "hd", 720),
            ("browser_native_sd_url", "sd", 360),
            ("playable_url", "sd", 360),
        ):
            raw_url = media.get(key) or vdl.get(key)
            if isinstance(raw_url, str) and raw_url.startswith("http"):
                progressive_candidates.append((label, height, raw_url))

        vdr = (media.get("videoDeliveryResponseFragment") or {}).get(
            "videoDeliveryResponseResult"
        ) or {}
        if not formats:
            for dm in vdr.get("dash_manifests") or []:
                if not isinstance(dm, dict):
                    continue
                dm_xml = dm.get("manifest_xml")
                if isinstance(dm_xml, str) and "<MPD" in dm_xml:
                    formats, duration = parse_facebook_dash_mpd(dm_xml)
                    if formats:
                        break
        for item in vdr.get("progressive_urls") or []:
            if not isinstance(item, dict):
                continue
            p_url = item.get("progressive_url")
            if isinstance(p_url, str) and p_url.startswith("http"):
                meta = item.get("metadata") or {}
                q = str(meta.get("quality") or "").lower()
                is_hd = q == "hd"
                progressive_candidates.append(
                    ("hd" if is_hd else "sd", 720 if is_hd else 360, p_url)
                )

        existing_ids = {f.format_id for f in formats}
        existing_urls = {f.url for f in formats}
        for label, height, p_url in progressive_candidates:
            if p_url in existing_urls:
                continue
            fmt_id = label if label not in existing_ids else f"progressive-{label}"
            if fmt_id in existing_ids:
                continue
            existing_ids.add(fmt_id)
            existing_urls.add(p_url)
            formats.append(
                MediaFormatInfo(
                    format_id=fmt_id,
                    container="mp4",
                    resolution=f"{height}p",
                    video_codec="h264",
                    audio_codec="aac",
                    height=height,
                    is_direct_stream=True,
                    url=p_url,
                    requires_merge=False,
                    format_note=f"progressive {label}",
                )
            )

        if duration is None:
            ms = media.get("playable_duration_in_ms")
            if isinstance(ms, (int, float)) and ms > 0:
                duration = round(float(ms) / 1000.0, 3)

        return formats, duration

    @staticmethod
    def _clean_fb_video_title(candidate: str | None, video_id: str | None = None) -> str | None:
        if isinstance(candidate, str):
            stripped = candidate.strip()
            if (
                stripped
                and stripped.lower() not in ("facebook", "facebook watch", "watch", "reels")
                and not re.match(r"^AQ[A-Za-z0-9_-]{20,}$", stripped)
            ):
                return stripped
        return f"Facebook Video {video_id}" if video_id else None

    def _extract_target_video_ast(
        self, html_text: str, video_id: str | None
    ) -> dict[str, Any]:
        """Extract stream formats and metadata scoped strictly to ``video_id``."""
        result: dict[str, Any] = {
            "formats": [],
            "duration": None,
            "thumbnail_url": None,
            "title": None,
            "published_ts": None,
            "author": None,
            "matched": False,
        }
        if not html_text or "<script" not in html_text:
            return result

        formats: list[MediaFormatInfo] = []
        existing_urls: set[str] = set()
        existing_ids: set[str] = set()
        duration: float | None = None
        thumbnail_url: str | None = None
        title: str | None = None
        published_ts: float | None = None
        author: str | None = None
        matched = False

        def _append_prog(url_val: Any, fmt_id: str, height: int, note: str) -> None:
            if not isinstance(url_val, str):
                return
            cleaned = url_val.strip()
            if not cleaned.startswith("http") or cleaned in existing_urls:
                return
            uid = fmt_id if fmt_id not in existing_ids else f"{fmt_id}-{len(existing_ids)}"
            existing_urls.add(cleaned)
            existing_ids.add(uid)
            formats.append(
                MediaFormatInfo(
                    format_id=uid,
                    container="mp4",
                    resolution=f"{height}p",
                    video_codec="h264",
                    audio_codec="aac",
                    height=height,
                    is_direct_stream=True,
                    url=cleaned,
                    requires_merge=False,
                    format_note=note,
                )
            )

        def _consume_delivery(node: dict[str, Any]) -> None:
            nonlocal duration
            for xml_cand in (
                node.get("dash_manifest_xml_string"),
                (node.get("videoDeliveryLegacyFields") or {}).get("dash_manifest_xml_string")
                if isinstance(node.get("videoDeliveryLegacyFields"), dict)
                else None,
            ):
                if isinstance(xml_cand, str) and "<MPD" in xml_cand:
                    parsed_fmts, parsed_dur = parse_facebook_dash_mpd(xml_cand)
                    for f in parsed_fmts:
                        if f.url and f.url not in existing_urls:
                            existing_urls.add(f.url)
                            existing_ids.add(f.format_id)
                            formats.append(f)
                    if duration is None and parsed_dur is not None:
                        duration = parsed_dur

            vdr = node.get("videoDeliveryResponseFragment")
            if isinstance(vdr, dict):
                res = vdr.get("videoDeliveryResponseResult")
                if isinstance(res, dict):
                    for dm in res.get("dash_manifests") or ():
                        if not isinstance(dm, dict):
                            continue
                        mxml = dm.get("manifest_xml")
                        if isinstance(mxml, str) and "<MPD" in mxml:
                            parsed_fmts, parsed_dur = parse_facebook_dash_mpd(mxml)
                            for f in parsed_fmts:
                                if f.url and f.url not in existing_urls:
                                    existing_urls.add(f.url)
                                    existing_ids.add(f.format_id)
                                    formats.append(f)
                            if duration is None and parsed_dur is not None:
                                duration = parsed_dur

                    prog_entries: list[tuple[int, str, str]] = []
                    for entry in res.get("progressive_urls") or ():
                        if not isinstance(entry, dict):
                            continue
                        purl = entry.get("progressive_url")
                        if not isinstance(purl, str) or not purl.startswith("http"):
                            continue
                        raw_meta = entry.get("metadata")
                        meta = raw_meta if isinstance(raw_meta, dict) else {}
                        q = str(meta.get("quality") or "").upper()
                        h = 720 if "HD" in q else 360
                        prog_entries.append((h, q.lower() or ("hd" if h >= 720 else "sd"), purl))
                    prog_entries.sort(key=lambda item: item[0], reverse=True)
                    for h, qlabel, purl in prog_entries:
                        _append_prog(purl, f"progressive-{qlabel}", h, f"progressive {qlabel}")

            for key, label, h in (
                ("browser_native_hd_url", "hd", 720),
                ("playable_url_quality_hd", "hd", 720),
                ("browser_native_sd_url", "sd", 360),
                ("playable_url", "sd", 360),
            ):
                _append_prog(node.get(key), label, h, f"progressive {label}")

        def _walk(obj: Any, ancestors: list[dict[str, Any]]) -> None:
            nonlocal matched, duration, thumbnail_url, title, published_ts, author
            if isinstance(obj, list):
                for item in obj:
                    _walk(item, ancestors)
                return
            if not isinstance(obj, dict):
                return

            node_id = str(obj.get("id") or obj.get("video_id") or "")
            is_target = (
                bool(video_id and node_id == video_id)
                if video_id
                else any(
                    k in obj
                    for k in (
                        "videoDeliveryResponseFragment",
                        "dash_manifest_xml_string",
                        "browser_native_hd_url",
                        "playable_url",
                    )
                )
            )
            if is_target:
                matched = True
                _consume_delivery(obj)
                if duration is None:
                    raw_dur = obj.get("length_in_second")
                    if isinstance(raw_dur, (int, float)) and raw_dur > 0:
                        duration = float(raw_dur)
                    else:
                        dur_ms = obj.get("playable_duration_in_ms")
                        if isinstance(dur_ms, (int, float)) and dur_ms > 0:
                            duration = float(dur_ms) / 1000.0
                if not thumbnail_url:
                    pref = obj.get("preferred_thumbnail")
                    pref_uri = (
                        (pref.get("image") or {}).get("uri")
                        if isinstance(pref, dict) and isinstance(pref.get("image"), dict)
                        else None
                    )
                    thumb_img = obj.get("thumbnailImage")
                    thumb_uri = thumb_img.get("uri") if isinstance(thumb_img, dict) else None
                    for cand_thumb in (
                        pref_uri,
                        obj.get("first_frame_thumbnail"),
                        thumb_uri,
                    ):
                        if isinstance(cand_thumb, str) and cand_thumb.startswith("http"):
                            thumbnail_url = cand_thumb
                            break

                scope_dicts = [obj, *reversed(ancestors)]
                if published_ts is None:
                    for sd in scope_dicts:
                        for ts_key in ("publish_time", "created_time", "creation_time"):
                            tv = sd.get(ts_key)
                            if isinstance(tv, (int, float)) and tv > 0:
                                published_ts = float(tv)
                                break
                        cs = sd.get("creation_story")
                        if published_ts is None and isinstance(cs, dict):
                            tv = cs.get("creation_time") or cs.get("publish_time")
                            if isinstance(tv, (int, float)) and tv > 0:
                                published_ts = float(tv)
                        if published_ts is not None:
                            break
                if not title:
                    for sd in scope_dicts:
                        msg = sd.get("message")
                        if isinstance(msg, dict) and isinstance(msg.get("text"), str):
                            cleaned_t = self._clean_fb_video_title(msg["text"], None)
                            if cleaned_t:
                                title = cleaned_t
                                break
                        cs = sd.get("creation_story")
                        if isinstance(cs, dict) and isinstance(cs.get("message"), dict):
                            cleaned_t = self._clean_fb_video_title(
                                cs["message"].get("text"), None
                            )
                            if cleaned_t:
                                title = cleaned_t
                                break
                        for tkey in ("name", "title"):
                            if isinstance(sd.get(tkey), str):
                                cleaned_t = self._clean_fb_video_title(sd[tkey], None)
                                if cleaned_t:
                                    title = cleaned_t
                                    break
                        if title:
                            break
                if not author:
                    for sd in scope_dicts:
                        for okey in ("owner", "video_owner"):
                            owner_obj = sd.get(okey)
                            if isinstance(owner_obj, dict) and isinstance(
                                owner_obj.get("name"), str
                            ):
                                cand_a = owner_obj["name"].strip()
                                if cand_a and cand_a.lower() != "facebook":
                                    author = cand_a
                                    break
                        if author:
                            break

            next_ancestors = [*ancestors, obj]
            for val in obj.values():
                if isinstance(val, (dict, list)):
                    _walk(val, next_ancestors)

        for script_body in re.findall(
            r'<script[^>]+type="application/json"[^>]*>(.*?)</script>',
            html_text,
            re.DOTALL,
        ):
            if video_id and f'"{video_id}"' not in script_body:
                continue
            try:
                parsed = json.loads(script_body)
            except Exception:
                continue
            _walk(parsed, [])

        formats.sort(key=lambda f: f.height or 0, reverse=True)
        result["formats"] = formats
        result["duration"] = duration
        result["thumbnail_url"] = thumbnail_url
        result["title"] = title
        result["published_ts"] = published_ts
        result["author"] = author
        result["matched"] = matched
        return result

    def _extract_single_facebook_video(
        self,
        video_url: str,
        extractor: Any,
        *,
        fallback_author: str = "facebook",
        warn: WarningCallback | None = None,
        attempted_urls: set[str] | None = None,
        allow_ytdlp_fallback: bool = True,
    ) -> list[Post]:
        """Extract all streams/resolutions for one Facebook reel/video URL."""
        if attempted_urls is not None:
            attempted_urls.add(video_url.rstrip("/"))
        try:
            resp = extractor.request(video_url, fatal=False)
            self._check_response_integrity(extractor, resp)
            html_text = getattr(resp, "text", "") or ""
            final_url = getattr(resp, "url", video_url) or video_url
        except FacebookSessionHaltedError:
            raise
        except Exception as exc:
            html_text = ""
            final_url = video_url
            logger.debug("Direct Facebook video fetch failed for %s: %s", video_url, exc)
        if attempted_urls is not None and final_url:
            attempted_urls.add(final_url.rstrip("/"))

        formats: list[MediaFormatInfo] = []
        duration: float | None = None
        published_ts: float | None = None
        title: str | None = None
        author = fallback_author
        thumbnail_url: str | None = None

        vid_match = _RE_SINGLE_VIDEO_ID.search(final_url) or _RE_SINGLE_VIDEO_ID.search(video_url)
        video_id = (vid_match.group(1) or vid_match.group(2)) if vid_match else None

        if html_text:
            clean = html_text.replace("\\/", "/")
            if not video_id:
                m_vid = re.search(r'"video_id":"(\d+)"', clean)
                if m_vid:
                    video_id = m_vid.group(1)

            ast_data = self._extract_target_video_ast(html_text, video_id)
            if ast_data["formats"]:
                formats = ast_data["formats"]
                duration = ast_data["duration"]
                thumbnail_url = ast_data["thumbnail_url"]
                title = ast_data["title"]
                published_ts = ast_data["published_ts"]
                if ast_data["author"]:
                    author = ast_data["author"]
            else:
                if ast_data["thumbnail_url"]:
                    thumbnail_url = ast_data["thumbnail_url"]
                if ast_data["title"]:
                    title = ast_data["title"]
                if ast_data["published_ts"] is not None:
                    published_ts = ast_data["published_ts"]
                if ast_data["author"]:
                    author = ast_data["author"]

            # Regex fallback only when JSON AST yielded no formats (synthetic or legacy HTML)
            if not formats:
                for m_mpd in re.finditer(
                    r'"dash_manifest_xml_string":"(<\?xml[^"]+)"', html_text
                ):
                    try:
                        xml_str = json.loads(f'"{m_mpd.group(1)}"')
                    except Exception:
                        continue
                    parsed_fmts, parsed_dur = parse_facebook_dash_mpd(xml_str)
                    if parsed_fmts:
                        formats = parsed_fmts
                        duration = parsed_dur
                        break

            if not formats:
                for m_raw_mpd in re.finditer(r"(<MPD[\s\S]{50,25000}?</MPD>)", html_text):
                    raw_block = m_raw_mpd.group(1)
                    if "\\u003C" in raw_block or '\\"' in raw_block or "\\/" in raw_block:
                        try:
                            raw_block = json.loads(f'"{raw_block}"')
                        except Exception:
                            raw_block = (
                                raw_block.replace("\\u003C", "<")
                                .replace('\\"', '"')
                                .replace("\\/", "/")
                            )
                    parsed_fmts, parsed_dur = parse_facebook_dash_mpd(raw_block)
                    if parsed_fmts:
                        formats = parsed_fmts
                        duration = parsed_dur
                        break

            # Fallback: target-scoped JSON delivery manifest_xml (for newer Watch/Reel pages)
            if not formats and video_id and '"manifest_xml":"' in html_text:
                vdr_pat = (
                    rf'"(?:id|video_id)":"{re.escape(video_id)}"[\s\S]{{0,6000}}?'
                    r'"manifest_xml":"((?:\\u003C|<)\?xml[\s\S]{50,80000}?)"'
                )
                m_vdr = re.search(vdr_pat, html_text)
                if m_vdr:
                    try:
                        xml_str = json.loads(f'"{m_vdr.group(1)}"')
                        parsed_fmts, parsed_dur = parse_facebook_dash_mpd(xml_str)
                        if parsed_fmts:
                            formats = parsed_fmts
                            duration = parsed_dur
                    except Exception:
                        pass

            # Only scan unscoped progressive/metadata regexes when AST did not handle this video
            if not ast_data["matched"]:
                existing_urls = {f.url for f in formats}
                existing_ids = {f.format_id for f in formats}
                for key, label, h in (
                    ("browser_native_hd_url", "hd", 720),
                    ("playable_url_quality_hd", "hd", 720),
                    ("browser_native_sd_url", "sd", 360),
                    ("playable_url", "sd", 360),
                ):
                    m_prog = re.search(rf'"{key}":"([^"]+)"', html_text)
                    if m_prog:
                        p_url = _decode_js_escaped_url(m_prog.group(1))
                        if p_url.startswith("http") and p_url not in existing_urls:
                            fmt_id = (
                                label if label not in existing_ids else f"progressive-{label}"
                            )
                            existing_urls.add(p_url)
                            existing_ids.add(fmt_id)
                            formats.append(
                                MediaFormatInfo(
                                    format_id=fmt_id,
                                    container="mp4",
                                    resolution=f"{h}p",
                                    video_codec="h264",
                                    audio_codec="aac",
                                    height=h,
                                    is_direct_stream=True,
                                    url=p_url,
                                    requires_merge=False,
                                    format_note=f"progressive {label}",
                                )
                            )

            if published_ts is None:
                m_ts = re.search(r'"publish_time":(\d+)|"created_time":(\d+)', clean)
                if m_ts:
                    published_ts = float(m_ts.group(1) or m_ts.group(2))

            if not thumbnail_url:
                m_og_img = re.search(
                    r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', html_text
                )
                if m_og_img:
                    thumbnail_url = html_lib.unescape(m_og_img.group(1))
                elif not ast_data["matched"]:
                    m_thumb = re.search(
                        r'"(?:first_frame_thumbnail|thumbnailImage)":(?:\{"uri":)?\s*"(https://[^"]+)"',
                        clean,
                    )
                    if m_thumb:
                        thumbnail_url = html_lib.unescape(m_thumb.group(1))

            if not title:
                m_title = re.search(
                    r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', html_text
                )
                if m_title:
                    title = self._clean_fb_video_title(
                        html_lib.unescape(m_title.group(1)), None
                    )
                if not title and video_id:
                    title = f"Facebook Video {video_id}"

            if author == fallback_author and not ast_data["matched"]:
                m_owner = re.search(
                    r'"video_owner":\{"__typename":"(?:User|Page)","name":"([^"]+)"', clean
                )
                if m_owner:
                    try:
                        author = json.loads(f'"{m_owner.group(1)}"')
                    except Exception:
                        author = m_owner.group(1)

        if video_id and formats:
            post = self._build_video_post_from_formats(
                video_id=video_id,
                source_url=video_url,
                post_url=f"https://www.facebook.com/reel/{video_id}"
                if "/reel/" in video_url
                else video_url,
                author=author,
                title=title,
                thumbnail_url=thumbnail_url,
                formats=formats,
                duration_seconds=duration,
                published_ts=published_ts,
            )
            if post is not None:
                return [post]

        # Fallback to yt-dlp for watch/?v=, share links, or unusual embed pages
        if allow_ytdlp_fallback:
            try:
                from ..ytdlp import YtDlpProvider

                yt_prov = YtDlpProvider()
                cur_cookie = self._current_cookie_override()
                if cur_cookie:
                    yt_prov._candidate_cookie_paths = lambda _u, c=cur_cookie: [c]  # type: ignore[method-assign]
                yt_posts = list(
                    yt_prov.iter_posts(
                        video_url,
                        ScanOptions(include_videos=True, include_images=False, max_posts=5),
                        threading.Event(),
                    )
                )
                if yt_posts:
                    for p_obj in yt_posts:
                        p_obj.provider = self.name
                        for it in p_obj.media_items:
                            it.provider = self.name
                            it.metadata_extra["extractor"] = FACEBOOK_CATEGORY
                            if thumbnail_url and not it.thumbnail_url:
                                it.thumbnail_url = thumbnail_url
                    return yt_posts
            except Exception as exc:
                if warn:
                    logger.debug("yt-dlp Facebook fallback skipped for %s: %s", video_url, exc)

        # Last-resort gallery-dl single-video extractor (strictly scoped to video_id)
        try:
            state = _DiscoveryState(
                options=ScanOptions(include_videos=True, include_images=False, max_posts=5)
            )
            discovered = list(
                super()._discover(
                    video_url,
                    threading.Event(),
                    warn or (lambda _m: None),
                    None,
                    state,
                    depth=1,
                )
            )
            filtered: list[Post] = []
            for post in discovered:
                kept_items = []
                for it in post.media_items:
                    mid = str(it.provider_media_id or "")
                    if video_id and mid.isdigit() and mid != video_id:
                        continue
                    cleaned_t = self._clean_fb_video_title(it.title, video_id)
                    if cleaned_t:
                        it.title = cleaned_t
                    if thumbnail_url and not it.thumbnail_url:
                        it.thumbnail_url = thumbnail_url
                    kept_items.append(it)
                if not kept_items:
                    continue
                post.media_items = kept_items
                cleaned_pt = self._clean_fb_video_title(post.title, video_id)
                if cleaned_pt:
                    post.title = cleaned_pt
                filtered.append(post)
            return filtered
        except Exception:
            return []

    def _paginate_connection(
        self,
        *,
        extractor: Any,
        clean_html: str,
        dtsg: str | None,
        lsd: str | None,
        query_name: str,
        fallback_query_names: tuple[str, ...] = (),
        node_id: str | None,
        initial_conn: dict[str, Any] | None,
        conn_keys: tuple[str, ...],
        variables_factory: Any,
        referer: str,
        cancel_event: threading.Event,
        warn: WarningCallback,
        on_page: PageCallback | None,
        state: _DiscoveryState,
        label: str,
        start_cursor: str | None = None,
        resume_state: dict[str, str | None] | None = None,
        fetch_when_empty: bool = False,
        start_from_null_when_empty: bool = False,
    ) -> Iterator[list[dict[str, Any]]]:
        """Iterate Relay edges across SSR + GraphQL cursor pages cleanly."""
        if initial_conn is None and not start_cursor:
            return

        init_edges: list[dict[str, Any]] = []
        if initial_conn is not None and not start_cursor:
            init_edges = [
                e for e in (initial_conn.get("edges") or []) if isinstance(e, dict)
            ]
            if init_edges:
                if state.progress_tracker is not None:
                    stage_key = (
                        "videos"
                        if label == "videos_by"
                        else "photos"
                        if label == "tagged photos"
                        else "albums"
                        if label == "album"
                        else label
                    )
                    state.progress_tracker.advance(stage_key, 0.2)
                yield init_edges

        pinfo_init = (initial_conn or {}).get("page_info") or {}
        if start_cursor:
            cursor: str | None = start_cursor
            has_next = True
        elif start_from_null_when_empty and not init_edges:
            cursor = None
            has_next = bool(pinfo_init.get("has_next_page")) or fetch_when_empty
        else:
            cursor = pinfo_init.get("end_cursor")
            has_next = bool(pinfo_init.get("has_next_page")) and (
                bool(cursor) or fetch_when_empty
            )

        if not has_next:
            return

        if not (lsd and node_id):
            warn(
                f"Facebook {label} has additional older pages, but session tokens "
                "were missing; import updated Facebook cookies if older media is missing."
            )
            return

        dtsg_token = dtsg or ""

        candidate_queries = (query_name, *fallback_query_names)
        query_idx = 0
        current_query = candidate_queries[query_idx]
        doc_id = _resolve_doc_id_from_bundles(clean_html, current_query)
        refreshed_doc_ids: set[str] = set()
        seen_cursors: set[str] = set()
        if cursor:
            seen_cursors.add(cursor)
        page_index = 1 if initial_conn is not None and not start_cursor else 0
        empty_streak = 0
        page_attempts = 0

        while has_next and not cancel_event.is_set() and not state.limit_reached():
            page_index += 1
            if state.progress_tracker is not None:
                stage_key = (
                    "videos"
                    if label == "videos_by"
                    else "photos"
                    if label == "tagged photos"
                    else "albums"
                    if label == "album"
                    else label
                )
                state.progress_tracker.advance(stage_key, page_index / (page_index + 3.0))
            if resume_state is not None:
                resume_state["cursor"] = cursor

            payload = self._graphql_post(
                extractor,
                fb_dtsg=dtsg_token,
                lsd=lsd,
                friendly_name=current_query,
                doc_id=doc_id,
                variables=variables_factory(node_id, cursor),
                referer=referer,
            )
            conn = (
                _find_nested_connection(payload.get("data"), conn_keys)
                if isinstance(payload, dict) and payload.get("data") is not None
                else None
            )

            if conn is None:
                page_attempts += 1
                if current_query not in refreshed_doc_ids:
                    refreshed_doc_ids.add(current_query)
                    doc_id = _resolve_doc_id_from_bundles(
                        clean_html, current_query, force_refresh=True
                    )
                    page_index -= 1
                    continue
                if query_idx + 1 < len(candidate_queries):
                    query_idx += 1
                    current_query = candidate_queries[query_idx]
                    doc_id = _resolve_doc_id_from_bundles(clean_html, current_query)
                    page_index -= 1
                    continue
                if page_attempts < 2:
                    page_index -= 1
                    continue
                warn(
                    f"Facebook {label} pagination stopped early at page {page_index}; "
                    "older media may be incomplete."
                )
                break

            page_attempts = 0
            if on_page is not None:
                on_page(page_index)
                state.page_reported = True

            edges = [e for e in (conn.get("edges") or []) if isinstance(e, dict)]
            if edges:
                empty_streak = 0
                yield edges
            else:
                empty_streak += 1

            pinfo = conn.get("page_info") or {}
            next_cursor = pinfo.get("end_cursor")
            has_next_flag = bool(pinfo.get("has_next_page"))

            if not has_next_flag or not isinstance(next_cursor, str) or not next_cursor:
                if resume_state is not None:
                    resume_state["cursor"] = None
                break
            if next_cursor in seen_cursors:
                warn(
                    f"Facebook {label} pagination halted on repeated cursor at page "
                    f"{page_index}."
                )
                break
            if empty_streak >= MAX_EMPTY_CURSOR_PAGES:
                warn(
                    f"Facebook {label} returned {empty_streak} consecutive empty pages; "
                    "stopping pagination."
                )
                break

            seen_cursors.add(next_cursor)
            cursor = next_cursor
            if resume_state is not None:
                resume_state["cursor"] = cursor
            self._polite_pause(extractor, cancel_event)

    def _fetch_top_app_section_connection(
        self,
        clean_html: str,
        *,
        extractor: Any,
        dtsg: str | None,
        lsd: str | None,
        referer: str,
        conn_keys: tuple[str, ...],
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Resolve a deferred tab connection via ``ProfileCometTopAppSectionQuery``."""
        if not lsd:
            return None, None
        pre = _extract_preloader_query(
            clean_html,
            "ProfileCometTopAppSectionQuery",
            "ProfileCometTopAppSectionQuery",
        ) or _extract_preloader_query(
            clean_html,
            "ProfileCometTopAppSectionQuery",
        )
        if pre is None:
            return None, None
        doc_id, pre_vars = pre
        raw = self._graphql_post_raw(
            extractor,
            fb_dtsg=dtsg or "",
            lsd=lsd,
            friendly_name="ProfileCometTopAppSectionQuery",
            doc_id=doc_id,
            variables=pre_vars,
            referer=referer,
        )
        if not raw:
            return None, None
        chunks = _parse_ndjson_chunks(raw)
        conn, col_id = _find_nested_connection_with_id(chunks, conn_keys)
        if conn is not None and col_id:
            return conn, col_id
        clean_raw = raw.replace("\\/", "/")
        for key in conn_keys:
            ext_conn, ext_id = _extract_connection_info(clean_raw, key)
            if ext_conn is not None and ext_id:
                return ext_conn, ext_id
        return conn, col_id

    def _iter_paginated_reels(
        self,
        profile_base: str,
        extractor: Any,
        cancel_event: threading.Event,
        warn: WarningCallback,
        on_page: PageCallback | None,
        state: _DiscoveryState,
        seen_video_ids: set[str],
        *,
        resume_cursor: str | None = None,
        resume_state: dict[str, str | None] | None = None,
    ) -> Iterator[Post]:
        """Discover all Reels from a Facebook profile via SSR + GraphQL pagination."""
        reels_url = f"{profile_base}/reels"
        try:
            resp = extractor.request(reels_url, fatal=False)
            self._check_response_integrity(extractor, resp)
        except FacebookSessionHaltedError:
            raise
        except Exception as exc:
            warn(f"Could not fetch Facebook reels page: {exc}")
            return
        if getattr(resp, "status_code", 200) >= 400:
            warn(f"Facebook reels page returned HTTP {resp.status_code}.")
            return

        html_text = getattr(resp, "text", "") or ""
        clean = html_text.replace("\\/", "/")
        dtsg, lsd, preload_vars = _extract_tokens_and_preload_vars(clean)
        shorts_conn, col_id = _extract_connection_info(clean, "aggregated_fb_shorts")
        if (shorts_conn is None or not col_id) and lsd:
            shorts_conn, col_id = self._fetch_top_app_section_connection(
                clean,
                extractor=extractor,
                dtsg=dtsg,
                lsd=lsd,
                referer=reels_url,
                conn_keys=("aggregated_fb_shorts",),
            )

        author_fallback = profile_base.rsplit("/", 1)[-1]
        m_title = re.search(r"<title>([^<|]+)", html_text)
        if m_title:
            candidate = html_lib.unescape(m_title.group(1)).strip()
            if candidate and candidate.lower() != "facebook":
                author_fallback = candidate

        def _post_from_reel_edge(edge: dict[str, Any]) -> Post | None:
            story = (edge.get("profile_reel_node") or {}).get("node") or edge.get("node") or {}
            if not isinstance(story, dict):
                return None
            attachments = story.get("attachments") or []
            media = (
                attachments[0].get("media")
                if attachments and isinstance(attachments[0], dict)
                else story.get("media") or story
            )
            if not isinstance(media, dict):
                media = {}

            vid = str(media.get("id") or "")
            if not vid or vid in seen_video_ids:
                return None
            seen_video_ids.add(vid)

            permalink = str(
                media.get("permalink_url") or f"https://www.facebook.com/reel/{vid}"
            )
            formats, duration = self._extract_formats_from_media_dict(media)
            caption, pub_ts = _extract_caption_and_timestamp(story, media)
            thumb = _extract_thumbnail_from_media(media)
            owner_name = _extract_owner_name(story, media, author_fallback)

            post = None
            if formats:
                post = self._build_video_post_from_formats(
                    video_id=vid,
                    source_url=reels_url,
                    post_url=permalink,
                    author=owner_name,
                    title=caption,
                    thumbnail_url=thumb,
                    formats=formats,
                    duration_seconds=duration,
                    published_ts=pub_ts,
                    width=media.get("width") if isinstance(media.get("width"), int) else None,
                    height=media.get("height") if isinstance(media.get("height"), int) else None,
                )
            if post is None:
                fallback_posts = self._extract_single_facebook_video(
                    permalink,
                    extractor,
                    fallback_author=owner_name,
                    warn=warn,
                    allow_ytdlp_fallback=False,
                )
                if fallback_posts:
                    post = fallback_posts[0]
            return post

        if shorts_conn is not None and col_id:
            base_vars = {
                k: v for k, v in preload_vars.items() if k.startswith("__relay_internal__pv__")
            }
            base_vars.update(
                {
                    "count": 20,
                    "scale": 1,
                    "useDefaultActor": False,
                    "renderLocation": "TIMELINE",
                }
            )
            for edges in self._paginate_connection(
                extractor=extractor,
                clean_html=clean,
                dtsg=dtsg,
                lsd=lsd,
                query_name=REELS_PAGINATION_QUERY_NAME,
                fallback_query_names=(GRID_PAGINATION_QUERY_NAME, VIDEOS_PAGINATION_QUERY_NAME),
                node_id=col_id,
                initial_conn=shorts_conn,
                conn_keys=("aggregated_fb_shorts",),
                variables_factory=lambda nid, cur: {**base_vars, "id": nid, "cursor": cur},
                referer=reels_url,
                cancel_event=cancel_event,
                warn=warn,
                on_page=on_page,
                state=state,
                label="reels",
                start_cursor=resume_cursor,
                resume_state=resume_state,
                fetch_when_empty=True,
                start_from_null_when_empty=True,
            ):
                for edge in edges:
                    if cancel_event.is_set() or state.limit_reached():
                        return
                    post = _post_from_reel_edge(edge)
                    if post is not None:
                        state.posts_emitted += 1
                        state.media_count += len(post.media_items)
                        yield post

        # Fallback / supplement: pick up SSR HTML reel IDs missed by Relay edges
        if not resume_cursor:
            for vid in _facebook_video_ids([html_text]):
                if cancel_event.is_set() or state.limit_reached():
                    return
                if vid in seen_video_ids:
                    continue
                seen_video_ids.add(vid)
                for post in self._extract_single_facebook_video(
                    f"https://www.facebook.com/reel/{vid}",
                    extractor,
                    fallback_author=author_fallback,
                    warn=warn,
                ):
                    state.posts_emitted += 1
                    state.media_count += len(post.media_items)
                    yield post

    def _emit_video_ids(
        self,
        video_ids: list[str],
        extractor: Any,
        *,
        author_fallback: str,
        cancel_event: threading.Event,
        warn: WarningCallback,
        state: _DiscoveryState,
        seen_video_ids: set[str],
    ) -> Iterator[Post]:
        pending: list[str] = []
        for vid in video_ids:
            if not vid or vid in seen_video_ids:
                continue
            seen_video_ids.add(vid)
            pending.append(vid)
        if not pending:
            return

        def _fetch_one(vid: str, ex: Any) -> tuple[list[Post], list[str]]:
            local_warns: list[str] = []
            tried: set[str] = set()
            posts = self._extract_single_facebook_video(
                f"https://www.facebook.com/watch/?v={vid}",
                ex,
                fallback_author=author_fallback,
                warn=local_warns.append,
                attempted_urls=tried,
                allow_ytdlp_fallback=False,
            )
            reel_url = f"https://www.facebook.com/reel/{vid}"
            if not posts and reel_url.rstrip("/") not in tried:
                posts = self._extract_single_facebook_video(
                    reel_url,
                    ex,
                    fallback_author=author_fallback,
                    warn=local_warns.append,
                    attempted_urls=tried,
                    allow_ytdlp_fallback=False,
                )
            elif not posts:
                posts = self._extract_single_facebook_video(
                    f"https://www.facebook.com/watch/?v={vid}",
                    ex,
                    fallback_author=author_fallback,
                    warn=local_warns.append,
                    attempted_urls=tried,
                    allow_ytdlp_fallback=False,
                )
            return posts, local_warns

        for idx, vid in enumerate(pending, 1):
            if cancel_event.is_set() or state.limit_reached():
                return
            posts, local_warns = _fetch_one(vid, extractor)
            if state.progress_tracker is not None and (posts or idx == len(pending)):
                state.progress_tracker.advance(
                    "videos",
                    idx / max(1, len(pending)),
                    activate=bool(posts or state.posts_emitted),
                )
            for w_msg in local_warns:
                warn(w_msg)
            for post in posts:
                if cancel_event.is_set() or state.limit_reached():
                    return
                state.posts_emitted += 1
                state.media_count += len(post.media_items)
                if state.progress_tracker is not None:
                    state.progress_tracker.note_emitted(state.posts_emitted, state.media_count)
                yield post
            if idx < len(pending):
                self._polite_pause(extractor, cancel_event, 1.6, 3.0)

    def _iter_paginated_videos(
        self,
        profile_base: str,
        extractor: Any,
        cancel_event: threading.Event,
        warn: WarningCallback,
        on_page: PageCallback | None,
        state: _DiscoveryState,
        seen_video_ids: set[str],
        *,
        resume_cursor: str | None = None,
        resume_state: dict[str, str | None] | None = None,
    ) -> Iterator[Post]:
        """Discover all videos from Facebook /videos and personal /videos_by via GraphQL."""
        videos_url = f"{profile_base}/videos"
        try:
            resp = extractor.request(videos_url, fatal=False)
            self._check_response_integrity(extractor, resp)
        except FacebookSessionHaltedError:
            raise
        except Exception as exc:
            warn(f"Could not fetch Facebook videos page: {exc}")
            return
        if getattr(resp, "status_code", 200) >= 400:
            warn(f"Facebook videos page returned HTTP {resp.status_code}.")
            return

        html_text = getattr(resp, "text", "") or ""
        clean = html_text.replace("\\/", "/")
        dtsg, lsd, preload_vars = _extract_tokens_and_preload_vars(clean)
        author_fallback = profile_base.rsplit("/", 1)[-1]

        all_videos_conn, page_id = _extract_connection_info(clean, "all_videos")
        if all_videos_conn is None:
            all_videos_conn, page_id = _extract_connection_info(clean, "latest_videos")
        if all_videos_conn and page_id:
            if not resume_cursor:
                ssr_ids = [
                    vid for vid in _facebook_video_ids([html_text]) if vid not in seen_video_ids
                ]
                yield from self._emit_video_ids(
                    ssr_ids,
                    extractor,
                    author_fallback=author_fallback,
                    cancel_event=cancel_event,
                    warn=warn,
                    state=state,
                    seen_video_ids=seen_video_ids,
                )
            for edges in self._paginate_connection(
                extractor=extractor,
                clean_html=clean,
                dtsg=dtsg,
                lsd=lsd,
                query_name=VIDEOS_PAGINATION_QUERY_NAME,
                fallback_query_names=(GRID_PAGINATION_QUERY_NAME,),
                node_id=page_id,
                initial_conn=all_videos_conn,
                conn_keys=("all_videos", "latest_videos"),
                variables_factory=lambda nid, cur: {
                    "alwaysIncludeAudioRooms": False,
                    "count": 20,
                    "cursor": cur,
                    "id": nid,
                    "scale": 1,
                },
                referer=videos_url,
                cancel_event=cancel_event,
                warn=warn,
                on_page=on_page,
                state=state,
                label="videos",
                start_cursor=resume_cursor,
                resume_state=resume_state,
            ):
                page_vids = _extract_video_ids_from_edges(edges)
                yield from self._emit_video_ids(
                    page_vids,
                    extractor,
                    author_fallback=author_fallback,
                    cancel_event=cancel_event,
                    warn=warn,
                    state=state,
                    seen_video_ids=seen_video_ids,
                )
            if cancel_event.is_set() or state.limit_reached():
                return

        # Personal profiles expose uploaded videos under /videos_by (distinct pageItems
        # collection). Avoid re-scraping suggested footer IDs when /videos already ran.
        if all_videos_conn and page_id:
            return
        videos_by_url = f"{profile_base}/videos_by"
        try:
            vb_resp = extractor.request(videos_by_url, fatal=False)
            self._check_response_integrity(extractor, vb_resp)
        except FacebookSessionHaltedError:
            raise
        except Exception as exc:
            warn(f"Could not fetch Facebook personal videos page: {exc}")
            vb_resp = None

        vb_html = getattr(vb_resp, "text", "") or "" if vb_resp is not None else ""
        if vb_resp is not None and getattr(vb_resp, "status_code", 200) < 400 and vb_html:
            vb_clean = vb_html.replace("\\/", "/")
            vb_dtsg, vb_lsd, vb_preload = _extract_tokens_and_preload_vars(vb_clean)
            dtsg = vb_dtsg or dtsg
            lsd = vb_lsd or lsd
            vb_conn, vb_col_id = _extract_connection_info(vb_clean, "pageItems")
            if vb_conn is None or not vb_col_id:
                vb_conn, vb_col_id = _extract_connection_info(vb_clean, "all_videos")
            if (vb_conn is None or not vb_col_id) and lsd:
                vb_conn, vb_col_id = self._fetch_top_app_section_connection(
                    vb_clean,
                    extractor=extractor,
                    dtsg=dtsg,
                    lsd=lsd,
                    referer=videos_by_url,
                    conn_keys=("pageItems", "all_videos"),
                )

            if vb_conn and vb_col_id and vb_col_id != page_id:
                base_vb_vars = {
                    k: v
                    for k, v in (vb_preload or preload_vars).items()
                    if k.startswith("__relay_internal__pv__")
                }
                base_vb_vars.update({"count": 16, "scale": 1})
                for edges in self._paginate_connection(
                    extractor=extractor,
                    clean_html=vb_clean,
                    dtsg=dtsg,
                    lsd=lsd,
                    query_name=GRID_PAGINATION_QUERY_NAME,
                    fallback_query_names=(VIDEOS_PAGINATION_QUERY_NAME,),
                    node_id=vb_col_id,
                    initial_conn=vb_conn,
                    conn_keys=("pageItems", "all_videos"),
                    variables_factory=lambda nid, cur: {**base_vb_vars, "id": nid, "cursor": cur},
                    referer=videos_by_url,
                    cancel_event=cancel_event,
                    warn=warn,
                    on_page=on_page,
                    state=state,
                    label="videos_by",
                    start_cursor=resume_cursor,
                    resume_state=resume_state,
                ):
                    page_vids = _extract_video_ids_from_edges(edges)
                    yield from self._emit_video_ids(
                        page_vids,
                        extractor,
                        author_fallback=author_fallback,
                        cancel_event=cancel_event,
                        warn=warn,
                        state=state,
                        seen_video_ids=seen_video_ids,
                    )

        if not resume_cursor:
            fallback_vids = _facebook_video_ids([html_text, vb_html])
            yield from self._emit_video_ids(
                fallback_vids,
                extractor,
                author_fallback=author_fallback,
                cancel_event=cancel_event,
                warn=warn,
                state=state,
                seen_video_ids=seen_video_ids,
            )

    def _build_story_image_post(
        self,
        *,
        photo_id: str,
        image_url: str,
        source_url: str,
        post_url: str,
        author: str,
        title: str | None = None,
        published_ts: float | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> Post:
        path = image_url.split("?", 1)[0].rsplit("/", 1)[-1]
        ext = path.rsplit(".", 1)[-1].lower() if "." in path else "jpg"
        if ext not in ("jpg", "jpeg", "png", "webp", "gif", "avif"):
            ext = "jpg"
        created_at = (
            datetime.fromtimestamp(published_ts, tz=UTC) if published_ts is not None else None
        )
        fmt = MediaFormatInfo(
            format_id="original",
            container=ext,
            resolution=f"{width}x{height}" if width and height else None,
            width=width,
            height=height,
            is_direct_stream=True,
            url=image_url,
            requires_merge=False,
            format_note="original",
        )
        item_meta: dict[str, Any] = {
            "post_key": f"facebook:story:{photo_id}",
            "extractor": FACEBOOK_CATEGORY,
        }
        if published_ts is not None:
            item_meta["published_timestamp"] = published_ts
        item = make_media_item(
            provider=self.name,
            source_url=source_url,
            media_url=image_url,
            media_type=MediaType.IMAGE,
            post_id="",
            title=title or f"Facebook Story {photo_id}",
            author=author or "facebook",
            thumbnail_url=image_url,
            width=width,
            height=height,
            extension=ext,
            mime_type=f"image/{ext}",
            format_info=fmt,
            provider_media_id=photo_id,
            post_url=post_url,
            attachment_index=0,
            metadata_extra=item_meta,
        )
        return make_post(
            provider=self.name,
            source_url=source_url,
            post_key=f"facebook:story:{photo_id}",
            provider_post_id=photo_id,
            author=author or "facebook",
            title=title or f"Facebook Story {photo_id}",
            media_items=[item],
            post_url=post_url,
            created_at=created_at,
            metadata_extra={
                "extractor": FACEBOOK_CATEGORY,
                "group_key": f"facebook:story:{photo_id}",
            },
        )

    def _iter_story_bucket_posts(
        self,
        bucket_id: str,
        extractor: Any,
        *,
        source_url: str,
        fallback_author: str,
        options: ScanOptions,
        cancel_event: threading.Event,
        warn: WarningCallback,
        state: _DiscoveryState,
        seen_video_ids: set[str],
        seen_story_photo_ids: set[str],
    ) -> Iterator[Post]:
        """Extract all video and image cards from one Facebook Story / Highlight bucket."""
        story_bucket_url = f"https://www.facebook.com/stories/{bucket_id}"
        try:
            resp = extractor.request(story_bucket_url, fatal=False)
            self._check_response_integrity(extractor, resp)
        except FacebookSessionHaltedError:
            raise
        except Exception as exc:
            warn(f"Could not open Facebook story highlight {bucket_id}: {exc}")
            return
        if getattr(resp, "status_code", 200) >= 400:
            return

        html_text = getattr(resp, "text", "") or ""
        clean = html_text.replace("\\/", "/")
        dtsg, lsd, _ = _extract_tokens_and_preload_vars(clean)
        payloads: list[Any] = []

        # Collect preloaded Relay JSON embedded directly inside /stories/<bucket_id> HTML.
        for script_body in re.findall(
            r'<script[^>]+type="application/json"[^>]*>(.*?)</script>',
            html_text,
            re.DOTALL,
        ):
            if "unified_stories" not in script_body and "story_bucket_owner" not in script_body:
                continue
            try:
                payloads.append(json.loads(script_body))
            except Exception:
                continue

        # Fetch full Stories bucket payload if SSR HTML lacked attachments or had only nav stubs.
        initial_stories, bucket_owner = _collect_story_nodes_from_payloads(
            payloads, target_bucket_id=bucket_id
        )
        needs_gql = not initial_stories or any(
            not (s.get("attachments") or s.get("media")) for s in initial_stories
        )
        if needs_gql and lsd:
            pre_story = None
            for preloader_name in (
                "StoriesSuspenseContentPaneRootWithEntryPointQueryRelayPreloader",
                "StoriesCometSuspenseRootWithViewerQueryRelayPreloader",
            ):
                pre_story = _extract_preloader_query(
                    clean,
                    preloader_name,
                    STORIES_CONTENT_QUERY_NAME,
                )
                if pre_story is not None:
                    break
            if pre_story is not None:
                doc_id, variables = pre_story
                variables = dict(variables)
                variables["isFbNotesIncluded"] = False
            else:
                doc_id = _resolve_doc_id_from_bundles(clean, STORIES_CONTENT_QUERY_NAME)
                variables = {
                    "blur": 10,
                    "bucketID": bucket_id,
                    "feedbackSource": 65,
                    "feedLocation": "COMET_MEDIA_VIEWER",
                    "focusCommentID": None,
                    "initialBucketID": bucket_id,
                    "initialLoad": True,
                    "isFbNotesIncluded": False,
                    "isStoriesArchive": False,
                    "scale": 1,
                    "shouldDeferLoad": False,
                    "shouldEnableArmadilloStoryReply": True,
                    "shouldEnableLiveInStories": True,
                }
            raw_gql = self._graphql_post_raw(
                extractor,
                fb_dtsg=dtsg or "",
                lsd=lsd,
                friendly_name=STORIES_CONTENT_QUERY_NAME,
                doc_id=doc_id,
                variables=variables,
                referer=story_bucket_url,
            )
            if raw_gql:
                payloads.extend(_parse_ndjson_chunks(raw_gql))
            initial_stories, owner_after = _collect_story_nodes_from_payloads(
                payloads, target_bucket_id=bucket_id
            )
            bucket_owner = bucket_owner or owner_after

        author = bucket_owner or fallback_author
        for story in initial_stories:
            if cancel_event.is_set() or state.limit_reached():
                return
            if _is_fb_note_story(story):
                continue
            story_id = str(story.get("id") or "")
            attachments = story.get("attachments") or []
            media_candidates: list[dict[str, Any]] = []
            for att in attachments:
                if isinstance(att, dict) and isinstance(att.get("media"), dict):
                    media_candidates.append(att["media"])
            if not media_candidates and isinstance(story.get("media"), dict):
                media_candidates.append(story["media"])

            for media in media_candidates:
                if cancel_event.is_set() or state.limit_reached():
                    return
                typename = str(media.get("__typename") or "")
                formats, duration = self._extract_formats_from_media_dict(media)
                is_video = bool(formats) or typename == "Video"
                caption, pub_ts = _extract_caption_and_timestamp(story, media)
                thumb = _extract_thumbnail_from_media(media)
                owner_name = _extract_owner_name(story, media, author)

                if is_video:
                    if not options.include_videos:
                        continue
                    vid = str(media.get("id") or story_id)
                    if not vid or vid in seen_video_ids:
                        continue
                    seen_video_ids.add(vid)
                    card_url = str(
                        media.get("permalink_url")
                        or f"https://www.facebook.com/stories/{bucket_id}/{vid}"
                    )
                    post = None
                    if formats:
                        post = self._build_video_post_from_formats(
                            video_id=vid,
                            source_url=source_url,
                            post_url=card_url,
                            author=owner_name,
                            title=caption,
                            thumbnail_url=thumb,
                            formats=formats,
                            duration_seconds=duration,
                            published_ts=pub_ts,
                            width=media.get("width")
                            if isinstance(media.get("width"), int)
                            else None,
                            height=media.get("height")
                            if isinstance(media.get("height"), int)
                            else None,
                        )
                    if post is None and vid.isdigit():
                        fallback_posts = self._extract_single_facebook_video(
                            f"https://www.facebook.com/watch/?v={vid}",
                            extractor,
                            fallback_author=owner_name,
                            warn=warn,
                            allow_ytdlp_fallback=False,
                        )
                        if fallback_posts:
                            post = fallback_posts[0]
                    if post is not None:
                        state.posts_emitted += 1
                        state.media_count += len(post.media_items)
                        yield post
                elif options.include_images:
                    img_url = None
                    img_w = None
                    img_h = None
                    for key in ("image", "photo_image", "previewImage", "large_share_image"):
                        val = media.get(key)
                        if isinstance(val, dict) and isinstance(val.get("uri"), str):
                            img_url = val["uri"]
                            img_w = val.get("width") if isinstance(val.get("width"), int) else None
                            img_h = (
                                val.get("height") if isinstance(val.get("height"), int) else None
                            )
                            break
                        if isinstance(val, str) and val.startswith("http"):
                            img_url = val
                            break
                    if not img_url:
                        img_url = thumb
                    pid = str(media.get("id") or story_id)
                    if not img_url or not pid or pid in seen_story_photo_ids:
                        continue
                    seen_story_photo_ids.add(pid)
                    card_url = f"https://www.facebook.com/stories/{bucket_id}/{pid}"
                    post = self._build_story_image_post(
                        photo_id=pid,
                        image_url=img_url,
                        source_url=source_url,
                        post_url=card_url,
                        author=owner_name,
                        title=caption,
                        published_ts=pub_ts,
                        width=img_w,
                        height=img_h,
                    )
                    state.posts_emitted += 1
                    state.media_count += len(post.media_items)
                    yield post

    def _iter_profile_highlights(
        self,
        profile_base: str,
        extractor: Any,
        *,
        options: ScanOptions,
        cancel_event: threading.Event,
        warn: WarningCallback,
        on_page: PageCallback | None,
        state: _DiscoveryState,
        seen_video_ids: set[str],
    ) -> Iterator[Post]:
        """Discover Facebook profile Featured Highlights and active Story buckets."""
        cached_root = getattr(extractor, "_xaku_warm_root_html", None)
        if (
            isinstance(cached_root, str)
            and cached_root
            and getattr(extractor, "_xaku_warm_root_url", None) == profile_base
        ):
            html_text = cached_root
        else:
            try:
                resp = extractor.request(profile_base, fatal=False)
                self._check_response_integrity(extractor, resp)
            except FacebookSessionHaltedError:
                raise
            except Exception:
                return
            if getattr(resp, "status_code", 200) >= 400:
                return
            html_text = getattr(resp, "text", "") or ""
            if html_text:
                setattr(extractor, "_xaku_warm_root_url", profile_base)
                setattr(extractor, "_xaku_warm_root_html", html_text)
        clean = html_text.replace("\\/", "/")
        dtsg, lsd, _ = _extract_tokens_and_preload_vars(clean)

        author_fallback = profile_base.rsplit("/", 1)[-1]
        m_title = re.search(r"<title>([^<|]+)", html_text)
        if m_title:
            candidate = html_lib.unescape(m_title.group(1)).strip()
            if candidate and candidate.lower() != "facebook":
                author_fallback = candidate

        exclude_ids: set[str] = set()
        if author_fallback.isdigit():
            exclude_ids.add(author_fallback)
        tail_seg = profile_base.rsplit("/", 1)[-1]
        if tail_seg.isdigit():
            exclude_ids.add(tail_seg)
        id_pat = r'"(?:userID|delegate_page)":\s*(?:\{"[^}]*"id":)?\s*"(\d+)"'
        for m_uid in re.findall(id_pat, clean):
            exclude_ids.add(m_uid)

        payloads: list[Any] = []
        for script_body in re.findall(
            r'<script[^>]+type="application/json"[^>]*>(.*?)</script>',
            html_text,
            re.DOTALL,
        ):
            if not any(
                k in script_body
                for k in (
                    "profile_tile_sections",
                    "highlight_units_section",
                    "featured_highlights",
                    "StoryHighlightContainer",
                    "ProfileTileViewFeaturedHighlightsRenderer",
                    "profile_header_renderer",
                    "story_bucket",
                    "story_buckets",
                    "profile_story_bucket",
                    "StoryBucket",
                    "UserStoryBucket",
                    "PageStoryBucket",
                    "unified_stories",
                )
            ):
                continue
            try:
                payloads.append(json.loads(script_body))
            except Exception:
                continue

        def _find_tile_page_info(objs: list[Any]) -> tuple[bool, str | None, str | None]:
            found_has = False
            found_cur: str | None = None
            found_uid: str | None = None

            def _walk(node: Any) -> None:
                nonlocal found_has, found_cur, found_uid
                if isinstance(node, list):
                    for item in node:
                        _walk(item)
                    return
                if not isinstance(node, dict):
                    return
                pts = node.get("profile_tile_sections")
                if isinstance(pts, dict):
                    pinfo = pts.get("page_info")
                    if isinstance(pinfo, dict) and pinfo.get("end_cursor"):
                        found_has = bool(pinfo.get("has_next_page"))
                        found_cur = str(pinfo.get("end_cursor"))
                        uid_cand = node.get("id")
                        if isinstance(uid_cand, str) and uid_cand.isdigit():
                            found_uid = uid_cand
                for val in node.values():
                    _walk(val)

            _walk(objs)
            return found_has, found_cur, found_uid

        def _find_highlight_hscroll_views(objs: list[Any]) -> list[tuple[str, str]]:
            views: list[tuple[str, str]] = []

            def _walk(node: Any) -> None:
                if isinstance(node, list):
                    for item in node:
                        _walk(item)
                    return
                if not isinstance(node, dict):
                    return
                if node.get("__typename") == "ProfileTileViewFeaturedHighlightsRenderer":
                    view = node.get("view")
                    if isinstance(view, dict):
                        vid = view.get("id")
                        pti = view.get("profile_tile_items")
                        pinfo = pti.get("page_info") if isinstance(pti, dict) else None
                        if (
                            isinstance(vid, str)
                            and isinstance(pinfo, dict)
                            and pinfo.get("has_next_page")
                            and isinstance(pinfo.get("end_cursor"), str)
                        ):
                            views.append((vid, pinfo["end_cursor"]))
                for val in node.values():
                    _walk(val)

            _walk(objs)
            return views

        pre_tl_root = _extract_preloader_query(
            clean,
            "ProfileCometTimelineListViewRootQueryRelayPreloader",
            TIMELINE_ROOT_QUERY_NAME,
        )
        pre_hdr = _extract_preloader_query(
            clean,
            "ProfileCometHeaderQueryRelayPreloader",
            "ProfileCometHeaderQuery",
        )
        if lsd:
            dtsg_token = dtsg or ""
            try:
                if pre_hdr is not None:
                    hdr_raw = self._graphql_post_raw(
                        extractor,
                        fb_dtsg=dtsg_token,
                        lsd=lsd,
                        friendly_name="ProfileCometHeaderQuery",
                        doc_id=pre_hdr[0],
                        variables=pre_hdr[1],
                        referer=profile_base,
                    )
                    if hdr_raw:
                        payloads.extend(_parse_ndjson_chunks(hdr_raw))

                variables = pre_tl_root[1] if pre_tl_root is not None else {}
                target_uid = str(variables.get("userID") or "")
                has_next, cursor, ssr_uid = _find_tile_page_info(payloads)
                target_uid = ssr_uid or target_uid

                if not cursor and pre_tl_root is not None:
                    raw_gql = self._graphql_post_raw(
                        extractor,
                        fb_dtsg=dtsg_token,
                        lsd=lsd,
                        friendly_name=TIMELINE_ROOT_QUERY_NAME,
                        doc_id=pre_tl_root[0],
                        variables=variables,
                        referer=profile_base,
                    )
                    if raw_gql:
                        tl_chunks = _parse_ndjson_chunks(raw_gql)
                        payloads.extend(tl_chunks)
                        has_next, cursor, found_uid = _find_tile_page_info(tl_chunks)
                        target_uid = found_uid or target_uid

                gk_key = (
                    "__relay_internal__pv__"
                    "ProfileCometFeaturedHighlightsPortraitAspectRatioGKrelayprovider"
                )
                tiles_doc_id = _resolve_doc_id_from_bundles(clean, TILES_PAGINATION_QUERY_NAME)
                seen_tile_cursors: set[str] = set()
                for _ in range(40):
                    if not has_next or not cursor or not target_uid or cancel_event.is_set():
                        break
                    if cursor in seen_tile_cursors:
                        break
                    seen_tile_cursors.add(cursor)
                    tile_raw = self._graphql_post_raw(
                        extractor,
                        fb_dtsg=dtsg_token,
                        lsd=lsd,
                        friendly_name=TILES_PAGINATION_QUERY_NAME,
                        doc_id=tiles_doc_id,
                        variables={
                            "count": 4,
                            "cursor": cursor,
                            "id": target_uid,
                            "previousProfileId": None,
                            "renderLocation": None,
                            "scale": 1,
                            gk_key: False,
                        },
                        referer=profile_base,
                    )
                    if not tile_raw:
                        break
                    tile_chunks = _parse_ndjson_chunks(tile_raw)
                    payloads.extend(tile_chunks)
                    next_has, next_cursor, _ = _find_tile_page_info(tile_chunks)
                    if not next_cursor or next_cursor == cursor:
                        break
                    cursor = next_cursor
                    has_next = next_has

                # Paginate horizontal Featured Highlights carousel safely.
                hscroll_doc_id = _resolve_doc_id_from_bundles(
                    clean, HIGHLIGHTS_VIEW_PAGINATION_QUERY_NAME
                )
                for view_id, h_cursor in _find_highlight_hscroll_views(payloads):
                    cur_h: str | None = h_cursor
                    seen_h_cursors: set[str] = set()
                    for _ in range(40):
                        if not cur_h or cur_h in seen_h_cursors or cancel_event.is_set():
                            break
                        seen_h_cursors.add(cur_h)
                        h_raw = self._graphql_post_raw(
                            extractor,
                            fb_dtsg=dtsg_token,
                            lsd=lsd,
                            friendly_name=HIGHLIGHTS_VIEW_PAGINATION_QUERY_NAME,
                            doc_id=hscroll_doc_id,
                            variables={
                                "count": 10,
                                "cursor": cur_h,
                                "id": view_id,
                                "scale": 1,
                                gk_key: False,
                            },
                            referer=profile_base,
                        )
                        if not h_raw:
                            break
                        h_chunks = _parse_ndjson_chunks(h_raw)
                        payloads.extend(h_chunks)
                        next_h: str | None = None
                        for hc in h_chunks:
                            node = (
                                (hc.get("data") or {}).get("node")
                                if isinstance(hc, dict)
                                else None
                            )
                            pti = (
                                node.get("profile_tile_items")
                                if isinstance(node, dict)
                                else None
                            )
                            pinfo = pti.get("page_info") if isinstance(pti, dict) else None
                            if (
                                isinstance(pinfo, dict)
                                and pinfo.get("has_next_page")
                                and isinstance(pinfo.get("end_cursor"), str)
                            ):
                                next_h = pinfo["end_cursor"]
                                break
                        if not next_h or next_h == cur_h:
                            break
                        cur_h = next_h
            except Exception:
                pass

        bucket_ids = _extract_highlight_bucket_ids(
            html_text,
            payloads,
            exclude_ids=exclude_ids,
        )
        if not bucket_ids:
            return

        seen_story_photo_ids: set[str] = set()
        for idx, bucket_id in enumerate(bucket_ids, 1):
            if cancel_event.is_set() or state.limit_reached():
                return
            if on_page is not None:
                on_page(idx, len(bucket_ids))
                state.page_reported = True
            if state.progress_tracker is not None:
                state.progress_tracker.advance("highlights", idx / len(bucket_ids))
            yield from self._iter_story_bucket_posts(
                bucket_id,
                extractor,
                source_url=profile_base,
                fallback_author=author_fallback,
                options=options,
                cancel_event=cancel_event,
                warn=warn,
                state=state,
                seen_video_ids=seen_video_ids,
                seen_story_photo_ids=seen_story_photo_ids,
            )
            if idx < len(bucket_ids):
                self._polite_pause(extractor, cancel_event)

    def _dedupe_photo_post(
        self,
        post: Post,
        seen_photo_keys: set[str],
        state: _DiscoveryState,
    ) -> Post | None:
        unique_items = []
        for item in post.media_items:
            raw_id = item.provider_media_id
            url_key = item.original_url
            if (raw_id and str(raw_id) in seen_photo_keys) or (
                url_key and str(url_key) in seen_photo_keys
            ):
                continue
            if raw_id:
                seen_photo_keys.add(str(raw_id))
            if url_key:
                seen_photo_keys.add(str(url_key))
            unique_items.append(item)
        if not unique_items:
            state.posts_emitted = max(0, state.posts_emitted - 1)
            state.media_count = max(0, state.media_count - len(post.media_items))
            return None
        if len(unique_items) < len(post.media_items):
            dropped = len(post.media_items) - len(unique_items)
            state.media_count = max(0, state.media_count - dropped)
            post.media_items = unique_items
            post.post_type = Post.infer_type(unique_items)
        return post

    @staticmethod
    def _album_dedupe_key(album_url: str) -> str:
        parsed = urlsplit(album_url)
        set_vals = parse_qs(parsed.query).get("set")
        if set_vals and set_vals[0]:
            return f"set:{set_vals[0]}"
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")

    def _photo_post_from_gql_edge(
        self,
        edge: dict[str, Any],
        *,
        source_url: str,
        author_fallback: str,
        state: _DiscoveryState,
        seen_photo_keys: set[str],
    ) -> Post | None:
        """Convert one GraphQL photo edge/node into a deduplicated Post."""
        node = edge.get("node")
        if not isinstance(node, dict):
            return None
        inner = node.get("node") if isinstance(node.get("node"), dict) else node
        if not isinstance(inner, dict):
            inner = node
        pid = str(inner.get("id") or node.get("id") or "")
        img_obj = (
            inner.get("viewer_image")
            or inner.get("photo_image")
            or inner.get("image")
            or node.get("image")
            or {}
        )
        img_uri = (
            str(img_obj.get("uri"))
            if isinstance(img_obj, dict) and img_obj.get("uri")
            else ""
        )
        if not img_uri:
            return None
        if (pid and pid in seen_photo_keys) or img_uri in seen_photo_keys:
            return None
        if pid:
            seen_photo_keys.add(pid)
        seen_photo_keys.add(img_uri)

        photo_post_url = str(
            inner.get("url")
            or node.get("url")
            or (
                f"https://www.facebook.com/photo/?fbid={pid}"
                if pid
                else source_url
            )
        )
        width = (
            img_obj.get("width")
            if isinstance(img_obj, dict) and isinstance(img_obj.get("width"), int)
            else None
        )
        height = (
            img_obj.get("height")
            if isinstance(img_obj, dict) and isinstance(img_obj.get("height"), int)
            else None
        )
        caption, pub_ts = _extract_caption_and_timestamp(node, inner)
        post = self._build_story_image_post(
            photo_id=pid or str(len(seen_photo_keys)),
            image_url=img_uri,
            source_url=source_url,
            post_url=photo_post_url,
            author=author_fallback,
            title=caption or (f"Facebook Photo {pid}" if pid else "Facebook Photo"),
            published_ts=pub_ts,
            width=width,
            height=height,
        )
        group_key = f"facebook:photo:{pid}" if pid else f"facebook:photo:{img_uri}"
        post.metadata_extra["group_key"] = group_key
        post.media_items[0].metadata_extra["post_key"] = group_key
        state.posts_emitted += 1
        state.media_count += len(post.media_items)
        return post

    def _iter_paginated_album_photos(
        self,
        album_url: str,
        *,
        extractor: Any,
        author_fallback: str,
        cancel_event: threading.Event,
        warn: WarningCallback,
        on_page: PageCallback | None,
        state: _DiscoveryState,
        seen_photo_keys: set[str],
        album_status: dict[str, Any] | None = None,
    ) -> Iterator[Post]:
        """Paginate one Facebook album (``/media/set/?set=a....``) via GraphQL grid query."""
        had_warning = False
        gql_count = 0
        try:
            resp = extractor.request(album_url, fatal=False)
            self._check_response_integrity(extractor, resp)
        except FacebookSessionHaltedError:
            raise
        except Exception:
            return
        if getattr(resp, "status_code", 200) >= 400:
            return
        html_text = getattr(resp, "text", "") or ""
        if not html_text:
            return
        clean = html_text.replace("\\/", "/")
        dtsg, lsd, _ = _extract_tokens_and_preload_vars(clean)

        initial_conn: dict[str, Any] | None = None
        album_node_id: str | None = None
        pre_album = _extract_preloader_query(
            clean,
            "ProfileCometLegacyAlbumViewRootQueryRelayPreloader",
            ALBUM_VIEW_ROOT_QUERY_NAME,
        ) or _extract_preloader_query(
            clean,
            "ProfileCometLegacyAlbumViewRootQueryRelayPreloader",
        )
        if pre_album is not None and lsd:
            try:
                raw = self._graphql_post_raw(
                    extractor,
                    fb_dtsg=dtsg or "",
                    lsd=lsd,
                    friendly_name=ALBUM_VIEW_ROOT_QUERY_NAME,
                    doc_id=pre_album[0],
                    variables=pre_album[1],
                    referer=album_url,
                )
                chunks = _parse_ndjson_chunks(raw) if raw else []
                initial_conn = _find_nested_connection(chunks, ("grid_media",))

                def _find_album_id(obj: Any) -> str | None:
                    stack: list[Any] = [obj]
                    while stack:
                        cur = stack.pop()
                        if isinstance(cur, list):
                            stack.extend(cur)
                        elif isinstance(cur, dict):
                            if "grid_media" in cur and cur.get("id"):
                                return str(cur["id"])
                            for val in cur.values():
                                if isinstance(val, (dict, list)):
                                    stack.append(val)
                    return None

                album_node_id = _find_album_id(chunks)
            except Exception:
                initial_conn = None

        if initial_conn is None:
            initial_conn, col_id = _extract_connection_info(clean, "grid_media")
            album_node_id = album_node_id or col_id
        if initial_conn is None:
            initial_conn, col_id = _extract_connection_info(clean, "pageItems")
            album_node_id = album_node_id or col_id
        if not album_node_id:
            set_vals = parse_qs(urlsplit(album_url).query).get("set") or []
            if set_vals and set_vals[0].startswith("a."):
                album_node_id = set_vals[0][2:]

        if not initial_conn or not album_node_id:
            return

        def _album_warn(msg: str) -> None:
            nonlocal had_warning
            if "stopped early" in msg or "missing" in msg:
                had_warning = True
            warn(msg)

        edges_seen = 0
        for edges in self._paginate_connection(
            extractor=extractor,
            clean_html=clean,
            dtsg=dtsg,
            lsd=lsd,
            query_name=ALBUM_GRID_PAGINATION_QUERY_NAME,
            fallback_query_names=(GRID_PAGINATION_QUERY_NAME,),
            node_id=album_node_id,
            initial_conn=initial_conn,
            conn_keys=("grid_media", "media", "pageItems"),
            variables_factory=lambda nid, cur: {
                "count": 24,
                "cursor": cur,
                "id": nid,
                "scale": 1,
            },
            referer=album_url,
            cancel_event=cancel_event,
            warn=_album_warn,
            on_page=on_page,
            state=state,
            label="album",
        ):
            for edge in edges:
                edges_seen += 1
                if cancel_event.is_set() or state.limit_reached():
                    return
                post = self._photo_post_from_gql_edge(
                    edge,
                    source_url=album_url,
                    author_fallback=author_fallback,
                    state=state,
                    seen_photo_keys=seen_photo_keys,
                )
                if post is not None:
                    gql_count += 1
                    yield post

        if album_status is not None:
            initial_pinfo = (
                initial_conn.get("page_info") if isinstance(initial_conn, dict) else None
            )
            clean_empty_album = (
                isinstance(initial_pinfo, dict)
                and initial_pinfo.get("has_next_page") is False
            )
            album_status["count"] = gql_count
            album_status["complete"] = (edges_seen > 0 or clean_empty_album) and not had_warning

    def _iter_paginated_photo_collections(
        self,
        profile_base: str,
        *,
        include_photos_tab: bool,
        include_albums_tab: bool,
        cancel_event: threading.Event,
        warn: WarningCallback,
        on_page: PageCallback | None,
        state: _DiscoveryState,
        seen_photo_keys: set[str],
        seen_album_keys: set[str] | None = None,
        extractor: Any | None = None,
        photos_status: dict[str, Any] | None = None,
        albums_status: dict[str, Any] | None = None,
    ) -> Iterator[Post]:
        """Paginate Facebook `/photos_by`, `/photos_of`, and `/photos_albums` GraphQL cursors."""
        if extractor is None:
            try:
                extractor = self._warm_facebook_session(profile_base)
            except Exception as exc:
                warn(f"Could not warm Facebook session for older photo pagination: {exc}")
                return

        author_fallback = profile_base.rsplit("/", 1)[-1]
        album_keys = seen_album_keys if seen_album_keys is not None else set()

        if include_photos_tab and not cancel_event.is_set() and not state.limit_reached():
            photo_tabs = (f"{profile_base}/photos_by", f"{profile_base}/photos_of")
            for tab_idx, photos_url in enumerate(photo_tabs):
                if cancel_event.is_set() or state.limit_reached():
                    break
                is_primary_tab = tab_idx == 0
                gql_photo_count = 0
                edges_seen = 0
                gql_had_warning = False
                clean_empty_photos = False

                def _photos_warn(msg: str) -> None:
                    nonlocal gql_had_warning
                    if "stopped early" in msg or "missing" in msg:
                        gql_had_warning = True
                    if is_primary_tab:
                        warn(msg)

                try:
                    cached_photos = getattr(extractor, "_xaku_warm_photos_html", None)
                    if (
                        isinstance(cached_photos, str)
                        and cached_photos
                        and getattr(extractor, "_xaku_warm_photos_url", None) == photos_url
                    ):
                        html_text = cached_photos
                        resp_ok = True
                    else:
                        resp = extractor.request(photos_url, fatal=False)
                        self._check_response_integrity(extractor, resp)
                        resp_ok = getattr(resp, "status_code", 200) < 400
                        html_text = getattr(resp, "text", "") or ""
                    if resp_ok:
                        clean = html_text.replace("\\/", "/")
                        dtsg, lsd, preload_vars = _extract_tokens_and_preload_vars(clean)
                        conn, col_id = _extract_connection_info(clean, "pageItems")
                        if (conn is None or not col_id) and lsd:
                            conn, col_id = self._fetch_top_app_section_connection(
                                clean,
                                extractor=extractor,
                                dtsg=dtsg,
                                lsd=lsd,
                                referer=photos_url,
                                conn_keys=("pageItems",),
                            )
                        if conn and col_id:
                            init_pinfo = conn.get("page_info") if isinstance(conn, dict) else None
                            clean_empty_photos = (
                                isinstance(init_pinfo, dict)
                                and init_pinfo.get("has_next_page") is False
                            )
                            base_vars = {
                                k: v
                                for k, v in preload_vars.items()
                                if k.startswith("__relay_internal__pv__")
                            }
                            base_vars.update({"count": 24, "scale": 1})
                            for edges in self._paginate_connection(
                                extractor=extractor,
                                clean_html=clean,
                                dtsg=dtsg,
                                lsd=lsd,
                                query_name=PHOTOS_PAGINATION_QUERY_NAME,
                                fallback_query_names=(GRID_PAGINATION_QUERY_NAME,),
                                node_id=col_id,
                                initial_conn=conn,
                                conn_keys=("pageItems",),
                                variables_factory=lambda nid, cur, bv=base_vars: {
                                    **bv,
                                    "id": nid,
                                    "cursor": cur,
                                },
                                referer=photos_url,
                                cancel_event=cancel_event,
                                warn=_photos_warn,
                                on_page=on_page,
                                state=state,
                                label="photos" if is_primary_tab else "tagged photos",
                            ):
                                for edge in edges:
                                    edges_seen += 1
                                    if cancel_event.is_set() or state.limit_reached():
                                        return
                                    post = self._photo_post_from_gql_edge(
                                        edge,
                                        source_url=photos_url,
                                        author_fallback=author_fallback,
                                        state=state,
                                        seen_photo_keys=seen_photo_keys,
                                    )
                                    if post is not None:
                                        gql_photo_count += 1
                                        yield post
                except FacebookSessionHaltedError:
                    raise
                except Exception as exc:
                    gql_had_warning = True
                    if is_primary_tab:
                        warn(f"Facebook older photos pagination failed: {exc}")
                if is_primary_tab and photos_status is not None:
                    photos_status["count"] = gql_photo_count
                    photos_status["complete"] = (
                        edges_seen > 0 or clean_empty_photos
                    ) and not gql_had_warning

        if include_albums_tab and not cancel_event.is_set() and not state.limit_reached():
            albums_url = f"{profile_base}/photos_albums"
            albums_gql_warn = False
            all_albums_complete = True
            albums_seen = 0
            try:
                resp = extractor.request(albums_url, fatal=False)
                self._check_response_integrity(extractor, resp)
                if getattr(resp, "status_code", 200) < 400:
                    html_text = getattr(resp, "text", "") or ""
                    clean = html_text.replace("\\/", "/")
                    dtsg, lsd, preload_vars = _extract_tokens_and_preload_vars(clean)
                    conn, col_id = _extract_connection_info(clean, "pageItems")
                    if (conn is None or not col_id) and lsd:
                        conn, col_id = self._fetch_top_app_section_connection(
                            clean,
                            extractor=extractor,
                            dtsg=dtsg,
                            lsd=lsd,
                            referer=albums_url,
                            conn_keys=("pageItems",),
                        )
                    if conn and col_id:
                        base_vars = {
                            k: v
                            for k, v in preload_vars.items()
                            if k.startswith("__relay_internal__pv__")
                        }
                        base_vars.update({"count": 8, "scale": 1})

                        def _albums_warn(msg: str) -> None:
                            nonlocal albums_gql_warn
                            if "stopped early" in msg or "missing" in msg:
                                albums_gql_warn = True
                            warn(msg)

                        for edges in self._paginate_connection(
                            extractor=extractor,
                            clean_html=clean,
                            dtsg=dtsg,
                            lsd=lsd,
                            query_name=ALBUMS_PAGINATION_QUERY_NAME,
                            fallback_query_names=(GRID_PAGINATION_QUERY_NAME,),
                            node_id=col_id,
                            initial_conn=conn,
                            conn_keys=("pageItems",),
                            variables_factory=lambda nid, cur: {
                                **base_vars,
                                "id": nid,
                                "cursor": cur,
                            },
                            referer=albums_url,
                            cancel_event=cancel_event,
                            warn=_albums_warn,
                            on_page=on_page,
                            state=state,
                            label="albums",
                            fetch_when_empty=True,
                        ):
                            for edge in edges:
                                if cancel_event.is_set() or state.limit_reached():
                                    return
                                node = edge.get("node")
                                if not isinstance(node, dict):
                                    continue
                                inner = (
                                    node.get("node") if isinstance(node.get("node"), dict) else node
                                )
                                album_url = (
                                    (inner.get("url") if isinstance(inner, dict) else None)
                                    or node.get("url")
                                )
                                if (
                                    not isinstance(album_url, str)
                                    or not album_url.startswith("http")
                                ):
                                    continue
                                akey = self._album_dedupe_key(album_url)
                                if album_url in state.visited or akey in album_keys:
                                    continue
                                album_keys.add(akey)
                                albums_seen += 1
                                album_st: dict[str, Any] = {"count": 0, "complete": False}
                                for post in self._iter_paginated_album_photos(
                                    album_url,
                                    extractor=extractor,
                                    author_fallback=author_fallback,
                                    cancel_event=cancel_event,
                                    warn=warn,
                                    on_page=on_page,
                                    state=state,
                                    seen_photo_keys=seen_photo_keys,
                                    album_status=album_st,
                                ):
                                    yield post
                                if album_st["complete"]:
                                    continue
                                all_albums_complete = False
                                try:
                                    for post in super()._discover(
                                        album_url,
                                        cancel_event,
                                        warn,
                                        on_page,
                                        state,
                                        depth=1,
                                    ):
                                        deduped = self._dedupe_photo_post(
                                            post, seen_photo_keys, state
                                        )
                                        if deduped is not None:
                                            yield deduped
                                except XakuMediaError as exc:
                                    warn(f"Skipped Facebook album {album_url}: {exc.message}")
                                except Exception as exc:
                                    warn(f"Skipped Facebook album {album_url}: {exc}")
            except Exception as exc:
                all_albums_complete = False
                warn(f"Facebook older albums pagination failed: {exc}")
            if albums_status is not None:
                albums_status["count"] = albums_seen
                albums_status["complete"] = (
                    albums_seen > 0 and all_albums_complete and not albums_gql_warn
                )

    def _iter_profile_photos_and_albums(
        self,
        profile_base: str,
        *,
        include_photos_tab: bool,
        include_albums_tab: bool,
        include_avatar: bool,
        cancel_event: threading.Event,
        warn: WarningCallback,
        on_page: PageCallback | None,
        state: _DiscoveryState,
        extractor: Any | None = None,
        seen_photo_keys: set[str] | None = None,
    ) -> Iterator[Post]:
        """Discover profile photos, albums, and avatars quickly without dropping media."""
        if seen_photo_keys is None:
            seen_photo_keys = set()
        seen_album_keys: set[str] = set()
        photos_status: dict[str, Any] = {"count": 0, "complete": False}
        albums_status: dict[str, Any] = {"count": 0, "complete": False}

        # Run GraphQL /photos_by + /photos_of + /photos_albums first: yields full-res
        # photos incrementally instead of blocking minutes on gallery-dl's sequential fbid crawler.
        if (
            (include_albums_tab or include_photos_tab)
            and not cancel_event.is_set()
            and not state.limit_reached()
        ):
            for post in self._iter_paginated_photo_collections(
                profile_base,
                include_photos_tab=include_photos_tab,
                include_albums_tab=include_albums_tab,
                cancel_event=cancel_event,
                warn=warn,
                on_page=on_page,
                state=state,
                seen_photo_keys=seen_photo_keys,
                seen_album_keys=seen_album_keys,
                extractor=extractor,
                photos_status=photos_status,
                albums_status=albums_status,
            ):
                if post.post_url:
                    seen_album_keys.add(self._album_dedupe_key(post.post_url))
                yield post

        tab_urls: list[str] = []
        if include_photos_tab and not photos_status["complete"]:
            tab_urls.append(f"{profile_base}/photos")
        if include_albums_tab and not albums_status["complete"]:
            tab_urls.append(f"{profile_base}/photos_albums")
        warm_blob = (
            str(getattr(extractor, "_xaku_warm_root_html", "") or "")
            + "\n"
            + str(getattr(extractor, "_xaku_warm_photos_html", "") or "")
        )
        has_warm_og_avatar = bool(
            re.search(
                r'<meta[^>]+property="og:image"[^>]+content="https?://[^"]+"',
                warm_blob,
                re.IGNORECASE,
            )
        )
        if include_avatar and photos_status["count"] == 0 and not has_warm_og_avatar:
            tab_urls.append(f"{profile_base}/avatar")

        for tab_url in tab_urls:
            if cancel_event.is_set() or state.limit_reached():
                return
            try:
                for post in super()._discover(
                    tab_url,
                    cancel_event,
                    warn,
                    on_page,
                    state,
                    depth=0,
                ):
                    deduped = self._dedupe_photo_post(post, seen_photo_keys, state)
                    if deduped is not None:
                        yield deduped
            except FacebookSessionHaltedError:
                raise
            except XakuMediaError as exc:
                warn(f"Facebook {tab_url.rsplit('/', 1)[-1]} discovery ended early: {exc.message}")
            except Exception as exc:
                warn(f"Facebook {tab_url.rsplit('/', 1)[-1]} discovery ended early: {exc}")

    def _iter_profile_timeline_media(
        self,
        profile_base: str,
        extractor: Any,
        *,
        options: ScanOptions,
        cancel_event: threading.Event,
        warn: WarningCallback,
        on_page: PageCallback | None,
        state: _DiscoveryState,
        seen_video_ids: set[str],
        seen_photo_keys: set[str],
    ) -> Iterator[Post]:
        """Discover own timeline photos, albums, videos, and reels missed by tabs."""
        cached_root = getattr(extractor, "_xaku_warm_root_html", None)
        if (
            isinstance(cached_root, str)
            and cached_root
            and getattr(extractor, "_xaku_warm_root_url", None) == profile_base
        ):
            html_text = cached_root
        else:
            try:
                resp = extractor.request(profile_base, fatal=False)
                self._check_response_integrity(extractor, resp)
            except FacebookSessionHaltedError:
                raise
            except Exception:
                return
            if getattr(resp, "status_code", 200) >= 400:
                return
            html_text = getattr(resp, "text", "") or ""
        clean = html_text.replace("\\/", "/")
        dtsg, lsd, _ = _extract_tokens_and_preload_vars(clean)
        if not lsd:
            return

        pre = _extract_preloader_query(
            clean,
            "ProfileCometTimelineFeedQueryRelayPreloader",
            TIMELINE_FEED_QUERY_NAME,
        ) or _extract_preloader_query(clean, "ProfileCometTimelineFeedQuery")
        if pre is None:
            return
        feed_doc_id, feed_vars = pre

        profile_uid = str(
            feed_vars.get("userID") or feed_vars.get("id") or ""
        ).strip()
        if not profile_uid:
            m_uid = re.search(r'"userID":"(\d+)"', clean)
            profile_uid = m_uid.group(1) if m_uid else ""

        author_fallback = profile_base.rsplit("/", 1)[-1]
        m_title = re.search(r"<title>([^<|]+)", html_text)
        if m_title:
            candidate = html_lib.unescape(m_title.group(1)).strip()
            if candidate and candidate.lower() != "facebook":
                author_fallback = candidate

        _skip_feed_info_keys = {
            "feedback",
            "comments",
            "comment_rendering_instance",
            "attached_story",
            "attached_story_layout",
            "shared_from",
            "reshared_story",
            "shared_post",
        }
        _timeline_skip_keys = _skip_feed_info_keys | {
            "actors",
            "story_bucket_owner",
            "profile_header_renderer",
            "profilePhoto",
            "profilePicLarge",
            "profilePicMedium",
            "profilePicSmall",
            "profile_picture_for_sticky_bar",
            "user_avatar",
        }

        def _extract_feed_page_info(chunks: list[Any]) -> dict[str, Any] | None:
            for chunk in chunks:
                if not isinstance(chunk, dict):
                    continue
                path = chunk.get("path") or []
                if isinstance(path, list) and "timeline_list_feed_units" in path:
                    data = chunk.get("data")
                    if isinstance(data, dict):
                        pinfo = data.get("page_info")
                        if isinstance(pinfo, dict) and "has_next_page" in pinfo:
                            return pinfo
            queue: list[Any] = list(chunks)
            fallback: dict[str, Any] | None = None
            while queue:
                node = queue.pop(0)
                if isinstance(node, list):
                    queue.extend(node)
                elif isinstance(node, dict):
                    units = node.get("timeline_list_feed_units")
                    if isinstance(units, dict):
                        upinfo = units.get("page_info")
                        if isinstance(upinfo, dict) and "has_next_page" in upinfo:
                            return upinfo
                    if fallback is None:
                        pinfo = node.get("page_info")
                        if isinstance(pinfo, dict) and "has_next_page" in pinfo:
                            fallback = pinfo
                    for key, val in node.items():
                        if key in _skip_feed_info_keys:
                            continue
                        if isinstance(val, (dict, list)):
                            queue.append(val)
            return fallback

        def _collect_own_timeline_nodes(
            chunks: list[dict[str, Any]],
        ) -> Iterator[tuple[dict[str, Any], float | None, str | None]]:
            for chunk in chunks:
                path = chunk.get("path") or []
                if isinstance(path, list) and any(
                    seg in _timeline_skip_keys for seg in path
                ):
                    continue
                stack = [chunk.get("data")]
                while stack:
                    obj = stack.pop()
                    if isinstance(obj, list):
                        stack.extend(obj)
                        continue
                    if not isinstance(obj, dict):
                        continue
                    tn = obj.get("__typename")
                    if tn in ("Note", "FBNote", "StoryOverlayFBNotesSticker", "Comment"):
                        continue
                    if tn in ("Photo", "Video") and obj.get("id"):
                        owner = obj.get("owner") if isinstance(obj.get("owner"), dict) else {}
                        owner_id = str(owner.get("id") or "").strip()
                        if owner_id and profile_uid and owner_id != profile_uid:
                            continue
                        if tn == "Video":
                            has_inline_streams = bool(
                                obj.get("videoDeliveryLegacyFields")
                                or obj.get("videoDeliveryResponseFragment")
                                or obj.get("playable_url")
                                or obj.get("browser_native_hd_url")
                            )
                            if not has_inline_streams and owner_id != profile_uid:
                                continue
                        _, node_ts = _extract_caption_and_timestamp(obj, obj)
                        yield obj, node_ts, (
                            str(owner.get("name"))
                            if owner.get("name")
                            else None
                        )
                        continue
                    for k, val in obj.items():
                        if k in _timeline_skip_keys:
                            continue
                        if isinstance(val, (dict, list)):
                            stack.append(val)

        query_vars = dict(feed_vars)
        query_vars["count"] = 8
        dtsg_token = dtsg or ""
        refetch_doc_id = _resolve_doc_id_from_bundles(clean, TIMELINE_REFETCH_QUERY_NAME)

        raw = self._graphql_post_raw(
            extractor,
            fb_dtsg=dtsg_token,
            lsd=lsd,
            friendly_name=TIMELINE_FEED_QUERY_NAME,
            doc_id=feed_doc_id,
            variables=query_vars,
            referer=profile_base,
        )
        if not raw:
            return

        seen_cursors: set[str] = set()
        page_index = 0
        empty_own_pages = 0
        current_chunks = _parse_ndjson_chunks(raw)
        while current_chunks and not cancel_event.is_set() and not state.limit_reached():
            page_index += 1
            page_emitted = 0
            if on_page is not None:
                on_page(page_index)
                state.page_reported = True
            if state.progress_tracker is not None:
                state.progress_tracker.advance("timeline", page_index / (page_index + 4.0))

            for media, node_ts, owner_name in _collect_own_timeline_nodes(current_chunks):
                if cancel_event.is_set() or state.limit_reached():
                    return
                tn = media.get("__typename")
                mid = str(media.get("id") or "")
                if not mid:
                    continue
                if tn == "Video":
                    if not options.include_videos or mid in seen_video_ids:
                        continue
                    seen_video_ids.add(mid)
                    formats, duration = self._extract_formats_from_media_dict(media)
                    post_url = str(
                        media.get("permalink_url")
                        or f"https://www.facebook.com/watch/?v={mid}"
                    )
                    thumb = _extract_thumbnail_from_media(media)
                    caption, _ = _extract_caption_and_timestamp(media, media)
                    post = None
                    if formats:
                        post = self._build_video_post_from_formats(
                            video_id=mid,
                            source_url=profile_base,
                            post_url=post_url,
                            author=owner_name or author_fallback,
                            title=caption,
                            thumbnail_url=thumb,
                            formats=formats,
                            duration_seconds=duration,
                            published_ts=node_ts,
                            width=media.get("width")
                            if isinstance(media.get("width"), int)
                            else None,
                            height=media.get("height")
                            if isinstance(media.get("height"), int)
                            else None,
                        )
                    if post is None:
                        fallback_posts = self._extract_single_facebook_video(
                            post_url,
                            extractor,
                            fallback_author=owner_name or author_fallback,
                            warn=warn,
                            allow_ytdlp_fallback=False,
                        )
                        if fallback_posts:
                            post = fallback_posts[0]
                    if post is not None:
                        state.posts_emitted += 1
                        state.media_count += len(post.media_items)
                        page_emitted += 1
                        yield post
                elif tn == "Photo" and options.include_images:
                    img_obj = (
                        media.get("viewer_image")
                        or media.get("photo_image")
                        or media.get("image")
                        or {}
                    )
                    img_uri = (
                        str(img_obj.get("uri"))
                        if isinstance(img_obj, dict) and img_obj.get("uri")
                        else ""
                    )
                    if not img_uri or mid in seen_photo_keys or img_uri in seen_photo_keys:
                        continue
                    seen_photo_keys.add(mid)
                    seen_photo_keys.add(img_uri)
                    photo_url = str(
                        media.get("url")
                        or f"https://www.facebook.com/photo/?fbid={mid}"
                    )
                    caption, _ = _extract_caption_and_timestamp(media, media)
                    post = self._build_story_image_post(
                        photo_id=mid,
                        image_url=img_uri,
                        source_url=profile_base,
                        post_url=photo_url,
                        author=owner_name or author_fallback,
                        title=caption or f"Facebook Photo {mid}",
                        published_ts=node_ts,
                        width=img_obj.get("width")
                        if isinstance(img_obj, dict) and isinstance(img_obj.get("width"), int)
                        else None,
                        height=img_obj.get("height")
                        if isinstance(img_obj, dict) and isinstance(img_obj.get("height"), int)
                        else None,
                    )
                    group_key = f"facebook:photo:{mid}"
                    post.metadata_extra["group_key"] = group_key
                    post.media_items[0].metadata_extra["post_key"] = group_key
                    state.posts_emitted += 1
                    state.media_count += len(post.media_items)
                    page_emitted += 1
                    yield post

            if page_emitted == 0:
                empty_own_pages += 1
            else:
                empty_own_pages = 0

            pinfo = _extract_feed_page_info(current_chunks)
            next_cur = (pinfo or {}).get("end_cursor")
            has_next = bool((pinfo or {}).get("has_next_page"))
            if (
                not has_next
                or not isinstance(next_cur, str)
                or not next_cur
                or next_cur in seen_cursors
                or empty_own_pages >= 4
                or page_index >= 25
                or not refetch_doc_id
            ):
                break
            seen_cursors.add(next_cur)
            next_vars = {
                **query_vars,
                "cursor": next_cur,
                "id": profile_uid or query_vars.get("id"),
            }
            next_raw = self._graphql_post_raw(
                extractor,
                fb_dtsg=dtsg_token,
                lsd=lsd,
                friendly_name=TIMELINE_REFETCH_QUERY_NAME,
                doc_id=refetch_doc_id,
                variables=next_vars,
                referer=profile_base,
            )
            self._polite_pause(extractor, cancel_event)
            current_chunks = _parse_ndjson_chunks(next_raw) if next_raw else []

    def hydrate_media_timestamp(
        self,
        media_item: MediaItem,
        *,
        extractor: Any | None = None,
    ) -> float | None:
        """Lazily fetch the publish timestamp for a Facebook photo/reel when missing."""
        existing = (media_item.metadata_extra or {}).get("published_timestamp")
        if isinstance(existing, (int, float)) and existing > 0:
            return float(existing)
        target_url = media_item.post_url or ""
        if not target_url or "facebook.com" not in target_url.lower():
            return None
        try:
            active_ex = extractor or self._prepare_extractor("https://www.facebook.com/reel/0")
            resp = active_ex.request(target_url, fatal=False)
            self._check_response_integrity(active_ex, resp)
            html_text = getattr(resp, "text", "") or ""
            clean = html_text.replace("\\/", "/")
            m = re.search(
                r'"publish_time":(\d+)|"created_time":(\d+)|"creation_time":(\d+)',
                clean,
            )
            if m:
                ts = float(m.group(1) or m.group(2) or m.group(3))
                if ts > 0:
                    media_item.metadata_extra["published_timestamp"] = ts
                    return ts
        except FacebookSessionHaltedError:
            raise
        except Exception:
            return None
        return None

    @staticmethod
    def _cookie_file_c_user(cpath: str | None) -> str:
        if not cpath:
            return ""
        try:
            return str(get_cookies_dict_from_file(cpath).get("c_user") or "")
        except Exception:
            return ""

    def _iter_prioritized_facebook_cookies(
        self,
        safe_url: str,
        warm_url: str,
        cookie_paths: list[str | None],
        *,
        state: _DiscoveryState,
        cancel_event: threading.Event,
        warn: WarningCallback,
        runner: Any,
    ) -> Iterator[Post]:
        """Run ``runner`` sequentially across cookies, deferring locked/non-friend profiles."""
        last_attempt_warnings: CookieAttemptWarnings | None = None
        last_exc: Exception | None = None
        seen_account_states: set[tuple[str, int, int, int, int]] = set()
        active_tried_paths: set[str | None] = set()
        deferred_candidates: list[tuple[tuple[int, int, int, int], str | None, Any]] = []
        fallback_unauth: list[tuple[str | None, Any]] = []
        active_count = 0
        expired_count = 0
        cooldown_skipped = 0

        def _execute_candidate(cpath: str | None, ex: Any) -> Iterator[Post]:
            nonlocal last_attempt_warnings, last_exc
            state.cookie_file_path = cpath
            state.visited.clear()
            attempt_warnings = CookieAttemptWarnings(warn)
            emitted_before = state.posts_emitted
            lock_key = str(
                getattr(ex, "_xaku_c_user_id", "")
                or self._cookie_file_c_user(cpath)
                or cpath
                or "anonymous"
            )
            session_lock = _get_cookie_session_lock(lock_key)
            with session_lock:
                try:
                    with self._using_cookie_override(cpath):
                        for post in runner(cpath, ex, attempt_warnings):
                            attempt_warnings.activate_live()
                            yield post
                    if state.posts_emitted > emitted_before:
                        attempt_warnings.activate_live()
                    else:
                        last_attempt_warnings = attempt_warnings
                except FacebookSessionHaltedError as halt_exc:
                    warn(str(halt_exc))
                    raise
                except UnsupportedSourceError:
                    raise
                except (
                    AuthenticationError,
                    AuthorizationError,
                    NotFoundError,
                    HttpError,
                    NoExtractorError,
                    ExtractionError,
                ) as exc:
                    if state.posts_emitted > emitted_before:
                        attempt_warnings.activate_live()
                        raise
                    last_exc = exc
                    last_attempt_warnings = attempt_warnings

        def _warm_cookie(cpath: str | None) -> Any:
            with self._using_cookie_override(cpath):
                return (
                    self._warm_facebook_session(warm_url, cookie_file_override=cpath)
                    if (cpath and len(cookie_paths) > 1)
                    else self._warm_facebook_session(warm_url)
                )

        for idx, cpath in enumerate(cookie_paths):
            if cancel_event.is_set():
                return
            pre_c_user = self._cookie_file_c_user(cpath)
            cooldown_rem = _is_cookie_in_cooldown([cpath, pre_c_user])
            if cooldown_rem > 0:
                cooldown_skipped += 1
                logger.info(
                    "Skipping cooled-down Facebook cookie %d/%d (%ds left).",
                    idx + 1,
                    len(cookie_paths),
                    int(cooldown_rem),
                )
                continue

            if len(cookie_paths) > 1 and pre_c_user and idx + 1 < len(cookie_paths):
                with _SAFETY_LOCK:
                    cached = _WARM_ACCESS_CACHE.get((pre_c_user, warm_url))
                if cached and (time.time() - cached[0]) < _WARM_ACCESS_TTL_SECONDS:
                    access_info = cached[1]
                    if (
                        access_info.get("is_locked")
                        or not access_info.get("has_photo_edges", False)
                        or access_info.get("is_non_friend")
                    ):
                        locked_rank = 1 if access_info.get("is_locked") else 0
                        photo_rank = 0 if access_info.get("has_photo_edges") else 1
                        friend_rank = (
                            0
                            if access_info.get("is_friend")
                            else (2 if access_info.get("is_non_friend") else 1)
                        )
                        deferred_candidates.append(
                            ((locked_rank, friend_rank, photo_rank, idx), cpath, None)
                        )
                        active_count += 1
                        continue

            try:
                ex = _warm_cookie(cpath)
            except FacebookSessionHaltedError as halt_exc:
                warn(str(halt_exc))
                raise

            is_unauth = bool(
                getattr(ex, "_xaku_session_expired", False)
                or getattr(ex, "_xaku_session_logged_out", False)
            )
            unauth_rank = 1 if is_unauth else 0
            locked_rank = 1 if getattr(ex, "_xaku_profile_locked", False) else 0
            photo_rank = 0 if getattr(ex, "_xaku_has_photo_edges", False) else 1
            is_friend = bool(getattr(ex, "_xaku_is_friend", False))
            is_non_friend = bool(getattr(ex, "_xaku_non_friend", False))
            friend_rank = 0 if is_friend else (2 if is_non_friend else 1)
            c_user_id = str(getattr(ex, "_xaku_c_user_id", "") or pre_c_user)

            if is_unauth:
                expired_count += 1
                if not fallback_unauth:
                    fallback_unauth.append((cpath, ex))
                continue

            if c_user_id:
                acct_sig = (c_user_id, unauth_rank, locked_rank, photo_rank, friend_rank)
                if acct_sig in seen_account_states:
                    continue
                seen_account_states.add(acct_sig)

            active_count += 1
            if (
                locked_rank == 1 or photo_rank == 1 or is_non_friend
            ) and idx + 1 < len(cookie_paths):
                deferred_candidates.append(
                    ((locked_rank, friend_rank, photo_rank, idx), cpath, ex)
                )
                self._polite_pause(ex, cancel_event, 2.5, 4.5)
                continue

            active_tried_paths.add(cpath)
            yield from _execute_candidate(cpath, ex)
            if state.posts_emitted > 0:
                return
            if idx + 1 < len(cookie_paths):
                logger.info(
                    "Facebook cookie %d/%d yielded no media for %s; trying next profile.",
                    idx + 1,
                    len(cookie_paths),
                    warm_url or safe_url,
                )
                self._polite_pause(ex, cancel_event, 2.5, 4.5)

        deferred_candidates.sort(key=lambda item: item[0])
        for idx, (_rank, cpath, ex) in enumerate(deferred_candidates):
            if cancel_event.is_set():
                return
            if cpath in active_tried_paths:
                continue
            if ex is None:
                try:
                    ex = _warm_cookie(cpath)
                except FacebookSessionHaltedError as halt_exc:
                    warn(str(halt_exc))
                    raise
                if bool(
                    getattr(ex, "_xaku_session_expired", False)
                    or getattr(ex, "_xaku_session_logged_out", False)
                ):
                    expired_count += 1
                    continue
            active_tried_paths.add(cpath)
            yield from _execute_candidate(cpath, ex)
            if state.posts_emitted > 0:
                return
            if idx + 1 < len(deferred_candidates):
                self._polite_pause(ex, cancel_event, 2.5, 4.5)

        if active_count == 0 and fallback_unauth and not cancel_event.is_set():
            cpath, ex = fallback_unauth[0]
            yield from _execute_candidate(cpath, ex)
            if state.posts_emitted > 0:
                return

        if state.posts_emitted == 0:
            if cooldown_skipped > 0 and active_count == 0:
                raise FacebookSessionHaltedError(
                    "Facebook cookie profile is temporarily paused after a recent rate-limit or "
                    "restriction warning. Wait 30 minutes or import a secondary account cookie."
                )
            if active_count == 0 and expired_count > 0:
                warn(
                    "Imported Facebook session cookies expired or were logged out by "
                    "Facebook; re-import fresh cookies in Settings → Cookies & Sessions to "
                    "restore full Reels, Videos, and Story Highlights."
                )
            elif active_count > 0 and expired_count > 0:
                warn(
                    f"Checked {active_count} active Facebook cookie profile(s) "
                    f"({expired_count} other saved profile(s) expired or logged out), "
                    "but Facebook returned no accessible media for this URL."
                )
            elif last_attempt_warnings is not None:
                last_attempt_warnings.flush()
            if last_exc is not None:
                raise last_exc
            raise self._no_media_error(safe_url)

    def iter_posts(
        self,
        url: str,
        options: ScanOptions,
        cancel_event: threading.Event,
        on_page: PageCallback | None = None,
        on_warning: WarningCallback | None = None,
        on_total: TotalCallback | None = None,
    ) -> Iterator[Post]:
        safe_url = validate_url_security(url)
        warn = on_warning or (lambda _msg: None)
        target = _parse_facebook_url(safe_url)
        state = _DiscoveryState(options=options)
        seen_video_ids: set[str] = set()
        cookie_paths: list[str | None] = list(self._candidate_cookie_paths(safe_url)) or [None]

        def _normalize_fb_post_author(post: Post, profile_base: str | None) -> Post:
            if not profile_base:
                return post
            canonical, slug = self._canonical_profile_author(profile_base, post.author)
            raw_author = (post.author or "").strip()
            for item in post.media_items:
                meta = getattr(item, "metadata_extra", None)
                if isinstance(meta, dict):
                    if slug and not meta.get("profile_slug"):
                        meta["profile_slug"] = slug
                    if (
                        raw_author
                        and raw_author.lower() != canonical.lower()
                        and not meta.get("author_display_name")
                    ):
                        meta["author_display_name"] = raw_author
                if hasattr(item, "author"):
                    item.author = canonical
            post.author = canonical
            return post

        def _prep_reel_extractor(cpath: str | None):
            with self._using_cookie_override(cpath):
                return self._prepare_extractor("https://www.facebook.com/reel/0")

        if target.scope == "video":
            if not options.include_videos:
                return
            if on_total is not None:
                on_total(1, None)
            last_attempt_warnings: CookieAttemptWarnings | None = None
            for idx, cpath in enumerate(cookie_paths):
                if cancel_event.is_set():
                    return
                state.cookie_file_path = cpath
                attempt_warnings = CookieAttemptWarnings(warn)
                with self._using_cookie_override(cpath):
                    extractor = _prep_reel_extractor(cpath)
                    posts = self._extract_single_facebook_video(
                        safe_url, extractor, warn=attempt_warnings
                    )
                if posts:
                    attempt_warnings.activate_live()
                    for post in posts:
                        state.posts_emitted += 1
                        yield post
                    return
                last_attempt_warnings = attempt_warnings
                if idx + 1 < len(cookie_paths):
                    logger.info(
                        "Facebook cookie %d/%d found no video for %s; trying next.",
                        idx + 1,
                        len(cookie_paths),
                        safe_url,
                    )
            if last_attempt_warnings is not None:
                last_attempt_warnings.flush()
            raise self._no_media_error(safe_url)

        if target.scope == "stories" and target.video_id:
            seen_story_photo_ids: set[str] = set()
            last_attempt_warnings = None
            for idx, cpath in enumerate(cookie_paths):
                if cancel_event.is_set():
                    return
                state.cookie_file_path = cpath
                emitted_before = state.posts_emitted
                attempt_warnings = CookieAttemptWarnings(warn)
                with self._using_cookie_override(cpath):
                    extractor = _prep_reel_extractor(cpath)
                    for post in self._iter_story_bucket_posts(
                        target.video_id,
                        extractor,
                        source_url=safe_url,
                        fallback_author="facebook",
                        options=options,
                        cancel_event=cancel_event,
                        warn=attempt_warnings,
                        state=state,
                        seen_video_ids=seen_video_ids,
                        seen_story_photo_ids=seen_story_photo_ids,
                    ):
                        attempt_warnings.activate_live()
                        yield post
                if state.posts_emitted > emitted_before:
                    attempt_warnings.activate_live()
                    return
                last_attempt_warnings = attempt_warnings
            if last_attempt_warnings is not None and state.posts_emitted == 0:
                last_attempt_warnings.flush()
            if state.posts_emitted == 0:
                raise self._no_media_error(safe_url)
            return

        if target.scope in ("reels", "videos", "profile") and target.profile_base:
            seen_photo_keys: set[str] = set()
            if target.scope == "profile":
                stages: list[tuple[str, float]] = [("highlights", 22.0)]
                if options.include_videos:
                    stages.extend([("reels", 14.0), ("videos", 14.0)])
                if options.include_images:
                    stages.extend([("photos", 32.0), ("albums", 11.0)])
                stages.append(("timeline", 6.0))
            elif target.scope == "reels":
                stages = [("reels", 100.0)]
            else:
                stages = [("videos", 100.0)]
            tracker = StageProgressTracker(stages, on_total, options=options)
            state.progress_tracker = tracker

            def _run_candidate_with_extractor(
                _cpath: str | None, extractor: Any, attempt_warnings: WarningCallback
            ) -> Iterator[Post]:
                def _iter_candidate_posts() -> Iterator[Post]:
                    if (
                        target.scope == "profile"
                        and not cancel_event.is_set()
                        and not state.limit_reached()
                    ):
                        try:
                            yield from tracker.track(
                                "highlights",
                                self._iter_profile_highlights(
                                    target.profile_base,
                                    extractor,
                                    options=options,
                                    cancel_event=cancel_event,
                                    warn=attempt_warnings,
                                    on_page=on_page,
                                    state=state,
                                    seen_video_ids=seen_video_ids,
                                ),
                                state,
                            )
                        except FacebookSessionHaltedError:
                            raise
                        except Exception as exc:
                            logger.debug(
                                "Facebook highlights skipped for %s: %s",
                                target.profile_base,
                                exc,
                            )

                    if options.include_videos:
                        if target.scope in ("reels", "profile") and not state.limit_reached():
                            yield from tracker.track(
                                "reels",
                                self._iter_paginated_reels(
                                    target.profile_base,
                                    extractor,
                                    cancel_event,
                                    attempt_warnings,
                                    on_page,
                                    state,
                                    seen_video_ids,
                                ),
                                state,
                            )
                        if target.scope in ("videos", "profile") and not state.limit_reached():
                            yield from tracker.track(
                                "videos",
                                self._iter_paginated_videos(
                                    target.profile_base,
                                    extractor,
                                    cancel_event,
                                    attempt_warnings,
                                    on_page,
                                    state,
                                    seen_video_ids,
                                ),
                                state,
                            )

                    if (
                        target.scope == "profile"
                        and options.include_images
                        and not state.limit_reached()
                    ):
                        yield from tracker.track(
                            "photos",
                            self._iter_profile_photos_and_albums(
                                target.profile_base,
                                include_photos_tab=True,
                                include_albums_tab=True,
                                include_avatar=True,
                                cancel_event=cancel_event,
                                warn=attempt_warnings,
                                on_page=on_page,
                                state=state,
                                extractor=extractor,
                                seen_photo_keys=seen_photo_keys,
                            ),
                            state,
                        )

                    if (
                        target.scope == "profile"
                        and not cancel_event.is_set()
                        and not state.limit_reached()
                    ):
                        try:
                            yield from tracker.track(
                                "timeline",
                                self._iter_profile_timeline_media(
                                    target.profile_base,
                                    extractor,
                                    options=options,
                                    cancel_event=cancel_event,
                                    warn=attempt_warnings,
                                    on_page=on_page,
                                    state=state,
                                    seen_video_ids=seen_video_ids,
                                    seen_photo_keys=seen_photo_keys,
                                ),
                                state,
                            )
                        except FacebookSessionHaltedError:
                            raise
                        except Exception as exc:
                            logger.debug(
                                "Facebook timeline sweep skipped for %s: %s",
                                target.profile_base,
                                exc,
                            )

                for post in _iter_candidate_posts():
                    yield _normalize_fb_post_author(post, target.profile_base)

            yield from self._iter_prioritized_facebook_cookies(
                safe_url,
                target.profile_base,
                cookie_paths,
                state=state,
                cancel_event=cancel_event,
                warn=warn,
                runner=_run_candidate_with_extractor,
            )
            return

        if target.scope == "photos" and target.profile_base and options.include_images:
            albums_only = target.canonical_gallery_url.rstrip("/").endswith("/photos_albums")
            tracker = StageProgressTracker([("photos", 100.0)], on_total, options=options)
            state.progress_tracker = tracker

            def _run_photos(
                _cpath: str | None, ex: Any, attempt_warn: WarningCallback
            ) -> Iterator[Post]:
                for post in tracker.track(
                    "photos",
                    self._iter_profile_photos_and_albums(
                        target.profile_base or "",
                        include_photos_tab=not albums_only,
                        include_albums_tab=True,
                        include_avatar=False,
                        cancel_event=cancel_event,
                        warn=attempt_warn,
                        on_page=on_page,
                        state=state,
                        extractor=ex,
                    ),
                    state,
                ):
                    yield _normalize_fb_post_author(post, target.profile_base)

            yield from self._iter_prioritized_facebook_cookies(
                safe_url,
                target.profile_base,
                cookie_paths,
                state=state,
                cancel_event=cancel_event,
                warn=warn,
                runner=_run_photos,
            )
            return

        # "gallery" (album/set/photo/post/group)
        def _run_gallery(cpath: str | None, attempt_warn: WarningCallback) -> Iterator[Post]:
            if (
                options.include_images
                and "/media/set/" in target.canonical_gallery_url
                and "set=a." in target.canonical_gallery_url
            ):
                tracker = StageProgressTracker([("albums", 100.0)], on_total, options=options)
                state.progress_tracker = tracker
                extractor = (
                    self._warm_facebook_session(
                        target.canonical_gallery_url, cookie_file_override=cpath
                    )
                    if cpath and len(cookie_paths) > 1
                    else self._warm_facebook_session(target.canonical_gallery_url)
                )
                album_st: dict[str, Any] = {"count": 0, "complete": False}
                seen_album_photos: set[str] = set()
                for post in tracker.track(
                    "albums",
                    self._iter_paginated_album_photos(
                        target.canonical_gallery_url,
                        extractor=extractor,
                        author_fallback="facebook",
                        cancel_event=cancel_event,
                        warn=attempt_warn,
                        on_page=on_page,
                        state=state,
                        seen_photo_keys=seen_album_photos,
                        album_status=album_st,
                    ),
                    state,
                ):
                    yield post
                if album_st["complete"]:
                    return

            try:
                yield from super(FacebookProvider, self)._discover(
                    target.canonical_gallery_url,
                    cancel_event,
                    attempt_warn,
                    on_page,
                    state,
                    depth=0,
                )
            except FacebookSessionHaltedError:
                raise
            except Exception:
                # Post URLs (/posts/..., /permalink.php) often embed video that gallery-dl misses
                if (
                    target.scope == "gallery"
                    and options.include_videos
                    and state.posts_emitted == 0
                ):
                    extractor = _prep_reel_extractor(cpath)
                    posts = self._extract_single_facebook_video(
                        safe_url, extractor, warn=attempt_warn
                    )
                    if posts:
                        for post in posts:
                            state.posts_emitted += 1
                            yield post
                        return
                raise

            if state.posts_emitted == 0 and target.scope == "gallery" and options.include_videos:
                extractor = _prep_reel_extractor(cpath)
                posts = self._extract_single_facebook_video(
                    safe_url, extractor, warn=attempt_warn
                )
                for post in posts:
                    state.posts_emitted += 1
                    yield post

        yield from self._run_with_cookie_failover(
            safe_url, state, cancel_event, _run_gallery, on_warning=warn
        )

        if state.posts_emitted == 0:
            raise self._no_media_error(safe_url)


def _extract_profile_slug_or_url_from_html(
    html_text: str,
    final_url: str | None = None,
    *,
    allow_actor_fallback: bool = True,
    expected_uid: str | None = None,
) -> tuple[str | None, str | None]:
    """Extract canonical Facebook profile URL + display title from profile or media HTML."""
    clean = html_text.replace("\\/", "/") if html_text else ""
    display_name: str | None = None

    m_title = re.search(r"<title>([^<|]+)", html_text or "")
    if m_title:
        cand = html_lib.unescape(m_title.group(1)).strip()
        if cand and cand.lower() not in ("facebook", "watch", "reels"):
            display_name = cand

    def _clean_profile_url(raw_url: str | None) -> str | None:
        if not raw_url or not isinstance(raw_url, str):
            return None
        parsed = _parse_facebook_url(raw_url.strip())
        if parsed.profile_base:
            return parsed.profile_base
        try:
            u = urlsplit(raw_url.strip())
        except ValueError:
            return None
        host = (u.hostname or "").lower()
        if host not in FACEBOOK_HOSTS and not host.endswith(".facebook.com"):
            return None
        segs = [s for s in u.path.split("/") if s]
        if len(segs) == 1 and segs[0].lower() not in _RE_NON_PROFILE_SEGMENTS:
            return f"https://www.facebook.com/{segs[0]}"
        if segs and segs[0].lower() == "profile.php":
            pid = (parse_qs(u.query).get("id") or [""])[0].strip()
            if pid:
                return f"https://www.facebook.com/{pid}"
        return None

    # 1. Trust page-level canonical / og:url first: if they carry a vanity slug, return it;
    # if they carry a numeric profile ID matching the page, stop here rather than grabbing
    # another user's vanity/profile_url from mutual friends or comments elsewhere in HTML.
    for pat in (
        r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\'](https://(?:www\.)?facebook\.com/[^"\']+)["\']',
        r'<meta[^>]+property=["\']og:url["\'][^>]+content=["\'](https://(?:www\.)?facebook\.com/[^"\']+)["\']',
    ):
        for match in re.findall(pat, clean, re.IGNORECASE):
            prof = _clean_profile_url(match)
            if not prof:
                continue
            tail = prof.rsplit("/", 1)[-1]
            if not tail.isdigit():
                return prof, display_name
            if not expected_uid or tail == expected_uid:
                return prof, display_name

    # 2. Follow final redirect URL if it resolved cleanly to a vanity slug.
    final_prof = _clean_profile_url(final_url) if final_url else None
    if final_prof and not final_prof.rsplit("/", 1)[-1].isdigit():
        return final_prof, display_name

    # 3. For known numeric IDs without canonical/og:url, inspect only matching user node.
    if expected_uid and expected_uid.isdigit():
        uid_esc = re.escape(expected_uid)
        for pat in (
            rf'"id"\s*:\s*"{uid_esc}"[^}}]{{0,400}}?"vanity"\s*:\s*"([A-Za-z0-9_.]+)"',
            rf'"vanity"\s*:\s*"([A-Za-z0-9_.]+)"[^}}]{{0,400}}?"id"\s*:\s*"{uid_esc}"',
        ):
            m_uv = re.search(pat, clean)
            if m_uv and m_uv.group(1).lower() not in _RE_NON_PROFILE_SEGMENTS:
                return f"https://www.facebook.com/{m_uv.group(1)}", display_name
        for pat in (
            rf'"id"\s*:\s*"{uid_esc}"[^}}]{{0,400}}?"profile_url"\s*:\s*"(https://(?:www\.)?facebook\.com/[^"]+)"',
            rf'"profile_url"\s*:\s*"(https://(?:www\.)?facebook\.com/[^"]+)"[^}}]{{0,400}}?"id"\s*:\s*"{uid_esc}"',
        ):
            m_up = re.search(pat, clean)
            if m_up:
                prof = _clean_profile_url(m_up.group(1))
                if prof and not prof.rsplit("/", 1)[-1].isdigit():
                    return prof, display_name

    # 4. Owner / actor / story_bucket_owner objects on album / photo / reel / story pages.
    if allow_actor_fallback:
        for key in ("story_bucket_owner", "video_owner", "owner", "user"):
            obj = _extract_json_object_after(clean, key)
            if isinstance(obj, dict):
                prof = _clean_profile_url(obj.get("url") or obj.get("profile_url"))
                name = obj.get("name") or obj.get("short_name")
                if isinstance(name, str) and name.strip() and not display_name:
                    display_name = name.strip()
                if prof:
                    return prof, display_name
                oid = obj.get("id")
                if isinstance(oid, (str, int)) and str(oid).isdigit():
                    return f"https://www.facebook.com/{oid}", display_name

        for m_actor in re.finditer(
            r'"actors":\[\{"__typename":"(?:User|Page)"[^\}]*"(?:id|url)":"([^"]+)"',
            clean,
        ):
            val = m_actor.group(1)
            prof = _clean_profile_url(val) if val.startswith("http") else (
                f"https://www.facebook.com/{val}" if val.isdigit() else None
            )
            if prof:
                return prof, display_name

    if final_prof:
        return final_prof, display_name

    return None, display_name


def canonicalize_facebook_source_url(
    url: str,
    *,
    fetch_remote: bool = True,
    extractor: Any | None = None,
) -> tuple[str, str | None, str | None]:
    """Return ``(canonical_profile_url, author_slug, display_title)`` for a Facebook URL.

    Rewrites profile subtabs (``/reels``, ``/photos``, ``/photos_by``, ``/videos``,
    ``/profile.php?id=...&sk=...``) offline, and when ``fetch_remote=True`` resolves
    albums (``/media/set/?set=...``), photos, reels, videos, stories, and numeric IDs
    to the owner's fresh canonical Facebook profile URL (e.g. ``https://www.facebook.com/<user>``).
    """
    stripped = (url or "").strip()
    if not stripped:
        return stripped, None, None
    try:
        host = (urlsplit(stripped).hostname or "").lower()
    except ValueError:
        return stripped, None, None
    if host not in FACEBOOK_HOSTS and not host.endswith(".facebook.com"):
        return stripped, None, None

    parsed = _parse_facebook_url(stripped)
    candidate = parsed.profile_base
    display_title: str | None = None

    needs_remote = fetch_remote and (
        candidate is None or candidate.rsplit("/", 1)[-1].isdigit()
    )
    if needs_remote:
        try:
            ext = extractor or FacebookProvider()._prepare_extractor(
                "https://www.facebook.com/reel/0"
            )
            probe_target = candidate or stripped
            expected_uid = (
                candidate.rsplit("/", 1)[-1]
                if (candidate and candidate.rsplit("/", 1)[-1].isdigit())
                else None
            )
            resp = ext.request(probe_target, fatal=False)
            html_text = getattr(resp, "text", "") or ""
            final_url = str(getattr(resp, "url", "") or probe_target)
            resolved_prof, resolved_name = _extract_profile_slug_or_url_from_html(
                html_text,
                final_url=final_url,
                allow_actor_fallback=(parsed.profile_base is None),
                expected_uid=expected_uid,
            )
            if resolved_name:
                display_title = resolved_name
            if resolved_prof:
                candidate = resolved_prof
                # If owner resolved to a numeric ID on an album/reel/photo page,
                # follow once to resolve any public vanity username slug.
                if candidate.rsplit("/", 1)[-1].isdigit() and probe_target != candidate:
                    resp2 = ext.request(candidate, fatal=False)
                    prof2, name2 = _extract_profile_slug_or_url_from_html(
                        getattr(resp2, "text", "") or "",
                        final_url=str(getattr(resp2, "url", "") or candidate),
                        allow_actor_fallback=False,
                        expected_uid=candidate.rsplit("/", 1)[-1],
                    )
                    if prof2:
                        candidate = prof2
                    if name2:
                        display_title = name2
        except Exception:
            pass

    final_url = candidate or stripped
    tail = final_url.rstrip("/").rsplit("/", 1)[-1]
    author_slug = (
        tail
        if (candidate and tail and tail.lower() not in _RE_NON_PROFILE_SEGMENTS)
        else None
    )
    return final_url, author_slug, display_title
