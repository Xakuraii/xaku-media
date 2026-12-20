"""Video platform and channel discovery provider backed by yt-dlp.

Single video URLs produce one post. Channel, playlist, and other collection
URLs are enumerated (yt-dlp performs the platform pagination internally) and
each entry is hydrated lazily so results can be streamed to the UI and stopped
by the user without waiting for the whole collection.
"""

from __future__ import annotations

import functools
import re
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit, urlunsplit

import yt_dlp
from yt_dlp.utils import DownloadError, ExtractorError

from ..core.config import default_config
from ..core.logging import get_logger
from ..exceptions.base import (
    ExtractionError,
    MediaUnavailableError,
    PrivateMediaError,
    UnsupportedSourceError,
)
from ..extractors.video import (
    normalize_formats,
    parse_yt_dlp_error,
    strip_stale_waf_cookies,
)
from ..models.media import MediaFormatInfo, MediaType
from ..models.post import Post, ProviderCapabilities, ScanOptions
from ..models.url import ClassifiedUrl, UrlCategory
from ..utils.security import validate_url_security
from .base import (
    BaseProvider,
    CookieAttemptWarnings,
    PageCallback,
    TotalCallback,
    decode_url_text,
    extract_published_timestamp,
    host_of,
    lookup_cookie_profile,
    lookup_cookie_profiles,
    make_media_item,
    make_post,
)

logger = get_logger("providers.ytdlp")

YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com"}
TIKTOK_HOSTS = {
    "tiktok.com",
    "www.tiktok.com",
    "m.tiktok.com",
    "vm.tiktok.com",
    "vt.tiktok.com",
}
VIDEO_HOSTS = {
    "vimeo.com",
    "www.vimeo.com",
    "dailymotion.com",
    "www.dailymotion.com",
    "twitch.tv",
    "www.twitch.tv",
    "soundcloud.com",
    "www.soundcloud.com",
    "bilibili.com",
    "www.bilibili.com",
}
SAFETY_MAX_POSTS = 10000
HYDRATE_WORKERS = 10

_CHANNEL_ROOT_PATH = re.compile(
    r"^/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)(?:/featured)?/?$",
    re.IGNORECASE,
)
_CHANNEL_TAB_PATH = re.compile(
    r"^/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)/"
    r"(videos|shorts|streams|live|playlists|releases|podcasts)/?$",
    re.IGNORECASE,
)
_YT_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_TRANSIENT_YTDLP_MARKERS = (
    "timed out",
    "timeout",
    "429",
    "too many requests",
    "http error 5",
    "connection reset",
    "connection aborted",
    "temporarily unavailable",
    "remote end closed",
)
_CHANNEL_TABS = ("videos", "shorts", "streams")
_TIKTOK_PROFILE_PATH = re.compile(r"^/@([^/]+)(?:/videos)?/?$")
_TIKTOK_STORIES_PATH = re.compile(r"^/@([^/]+)/stor(?:y|ies)/?$", re.IGNORECASE)
_TIKTOK_PHOTO_PATH = re.compile(r"^/(@[^/]+)/photo/(\d+)")


def _is_transient_ytdlp_error(error: str) -> bool:
    """Return True when a yt-dlp failure looks transient and worth retrying."""
    lower = str(error).lower()
    return any(marker in lower for marker in _TRANSIENT_YTDLP_MARKERS)


def normalize_tiktok_photo_url(url: str) -> str:
    """Rewrite TikTok ``/photo/<id>`` links to the ``/video/<id>`` form.

    TikTok serves both forms for slideshows, but yt-dlp's TikTok extractor only
    matches ``/video/``. Users paste whichever form TikTok's share button gave
    them, so normalize before extraction instead of rejecting the link.
    """
    parts = urlsplit(url)
    if (parts.hostname or "").lower() not in TIKTOK_HOSTS:
        return url
    path = _TIKTOK_PHOTO_PATH.sub(r"/\1/video/\2", parts.path, count=1)
    if path == parts.path:
        return url
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))

_IMPERSONATION_TARGET: Any | None = None
_IMPERSONATION_READY = False


def is_youtube(url: str) -> bool:
    return host_of(url) in YOUTUBE_HOSTS


def is_tiktok(url: str) -> bool:
    return host_of(url) in TIKTOK_HOSTS


@functools.lru_cache(maxsize=1)
def _dedicated_ytdlp_extractors() -> tuple[Any, ...]:
    """Return cached non-generic yt-dlp extractor classes (~1,750 supported sites)."""
    try:
        from yt_dlp.extractor import gen_extractor_classes

        return tuple(
            ie
            for ie in gen_extractor_classes()
            if getattr(ie, "IE_NAME", "") not in ("", "generic")
        )
    except Exception:
        return ()


def has_dedicated_ytdlp_extractor(url: str) -> bool:
    """Return True when any dedicated yt-dlp extractor matches ``url``."""
    cleaned = (url or "").strip()
    if not cleaned:
        return False
    for ie in _dedicated_ytdlp_extractors():
        try:
            if ie.suitable(cleaned):
                return True
        except Exception:
            continue
    return False


def tiktok_impersonation_target() -> Any | None:
    """Return yt-dlp's Chrome impersonation target when its backend is usable.

    TikTok serves a JavaScript challenge to plain clients and returns 403. The
    impersonation target makes curl_cffi emulate Chrome's TLS fingerprint, which
    is the difference between "cookies saved but still forbidden" and a working
    scan. A missing or incompatible curl_cffi degrades to a normal request.
    """
    global _IMPERSONATION_TARGET, _IMPERSONATION_READY
    if _IMPERSONATION_READY:
        return _IMPERSONATION_TARGET
    _IMPERSONATION_READY = True
    try:
        import importlib

        importlib.import_module("yt_dlp.networking._curlcffi")
        from yt_dlp.networking.impersonate import ImpersonateTarget

        _IMPERSONATION_TARGET = ImpersonateTarget("chrome")
    except Exception as exc:
        logger.warning(
            f"TikTok browser impersonation unavailable; scans may be blocked: {exc}"
        )
        _IMPERSONATION_TARGET = None
    return _IMPERSONATION_TARGET


def is_collection_url(url: str) -> bool:
    """Detect channel/playlist style URLs without network access."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in YOUTUBE_HOSTS and "list" in parse_qs(parts.query):
        return True
    if host in YOUTUBE_HOSTS:
        if _CHANNEL_ROOT_PATH.match(parts.path):
            return True
        return bool(_CHANNEL_TAB_PATH.match(parts.path))
    if host in VIDEO_HOSTS:
        return "/playlist" in parts.path or "/channel" in parts.path or "/user" in parts.path
    if host in TIKTOK_HOSTS:
        return (
            _TIKTOK_PROFILE_PATH.match(parts.path) is not None
            or _TIKTOK_STORIES_PATH.match(parts.path) is not None
        )
    return False


def enumerate_url(url: str) -> str:
    """Normalize a channel/profile URL to the canonical form for enumeration."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in TIKTOK_HOSTS:
        story_match = _TIKTOK_STORIES_PATH.match(parts.path)
        if story_match:
            return f"https://www.tiktok.com/@{story_match.group(1)}/stories"
        match = _TIKTOK_PROFILE_PATH.match(parts.path)
        if match:
            return f"https://www.tiktok.com/@{match.group(1)}"
        return url
    if host not in YOUTUBE_HOSTS:
        return url
    match = _CHANNEL_ROOT_PATH.match(parts.path)
    if match:
        scheme = parts.scheme or "https"
        return f"{scheme}://{parts.netloc}/{match.group(1)}/videos"
    return url


def collection_urls(url: str) -> list[str]:
    """Return every tab/URL needed to enumerate a collection completely.

    A bare YouTube channel URL (including ``/featured``) expands to Videos,
    Shorts, and Streams so a profile scan does not silently miss short-form
    or live uploads. Explicit tab URLs and playlists are enumerated as given.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in YOUTUBE_HOSTS:
        match = _CHANNEL_ROOT_PATH.match(parts.path)
        if match:
            scheme = parts.scheme or "https"
            base = f"{scheme}://{parts.netloc}/{match.group(1)}"
            return [f"{base}/{tab}" for tab in _CHANNEL_TABS]
    return [enumerate_url(url)]


def platform_label(url: str) -> str:
    host = host_of(url)
    if host in YOUTUBE_HOSTS:
        return "youtube"
    if host in TIKTOK_HOSTS:
        return "tiktok"
    return "yt-dlp"


def author_hint(url: str) -> str | None:
    parts = urlsplit(url)
    match = re.match(r"^/@([^/]+)", parts.path)
    if match:
        return decode_url_text(match.group(1))
    match = re.match(r"^/(?:channel|c|user)/([^/]+)", parts.path)
    if match:
        return decode_url_text(match.group(1))
    return None


class _EntryHydrator:
    """Reuse one yt-dlp instance per worker thread while hydrating entries."""

    def __init__(
        self,
        opts: dict[str, Any],
        cancel_event: threading.Event | None = None,
    ) -> None:
        self._opts = opts
        self._cancel_event = cancel_event
        self._local = threading.local()
        self._instances: list[yt_dlp.YoutubeDL] = []
        self._lock = threading.Lock()

    def _ydl(self) -> yt_dlp.YoutubeDL:
        ydl = getattr(self._local, "ydl", None)
        if ydl is None:
            ydl = yt_dlp.YoutubeDL(self._opts)
            strip_stale_waf_cookies(ydl)
            self._local.ydl = ydl
            with self._lock:
                self._instances.append(ydl)
        return ydl

    @staticmethod
    def _normalize_entry_url(entry: dict[str, Any]) -> str | None:
        entry_url = entry.get("url") or entry.get("webpage_url")
        if not entry_url:
            return None
        entry_str = str(entry_url).strip()
        ie_key = str(entry.get("ie_key") or "").lower()
        if _YT_VIDEO_ID_RE.fullmatch(entry_str) and (ie_key.startswith("youtube") or not ie_key):
            return f"https://www.youtube.com/watch?v={entry_str}"
        return entry_str

    def hydrate(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if self._cancel_event and self._cancel_event.is_set():
            return None, "cancelled"
        entry_url = self._normalize_entry_url(entry)
        if not entry_url:
            return None, "entry has no URL"
        last_error = ""
        for attempt in range(3):
            if self._cancel_event and self._cancel_event.is_set():
                return None, "cancelled"
            try:
                info = self._ydl().extract_info(entry_url, download=False)
            except (DownloadError, ExtractorError) as exc:
                last_error = str(exc)
            except Exception as exc:  # a single bad entry must not abort the channel
                last_error = str(exc)
            else:
                if not info:
                    return None, "no metadata returned"
                if info.get("entries"):
                    nested = [item for item in info.get("entries") or [] if item]
                    if not nested:
                        return None, "empty nested collection"
                    info = nested[0]
                return info, ""
            if attempt < 2 and _is_transient_ytdlp_error(last_error):
                delay = 0.5 if attempt == 0 else 1.5
                if self._cancel_event:
                    if self._cancel_event.wait(delay):
                        return None, "cancelled"
                else:
                    time.sleep(delay)
                continue
            break
        return None, last_error

    def close(self) -> None:
        for ydl in self._instances:
            try:
                ydl.close()
            except Exception:
                pass
        self._instances.clear()


class YtDlpProvider(BaseProvider):
    """Discovers posts from video platforms supported by yt-dlp."""

    name = "ytdlp"
    label = "Video platform (yt-dlp)"

    @classmethod
    def match(cls, url: str) -> bool:
        host = host_of(url)
        if host in YOUTUBE_HOSTS or host in VIDEO_HOSTS or host in TIKTOK_HOSTS:
            return True
        return False

    def _cookie_candidate_urls(self, url: str) -> tuple[str, ...]:
        return (url,)

    def capabilities_for(self, url: str) -> ProviderCapabilities:
        collection = is_collection_url(url)
        youtube = is_youtube(url)
        has_cookies = lookup_cookie_profile(self._cookie_candidate_urls(url)) is not None
        return ProviderCapabilities(
            provider=self.name,
            label=self.label,
            source_type="channel" if collection else "video",
            profile_bulk=collection,
            individual_posts=True,
            albums=False,
            images=False,
            videos=True,
            pagination=collection,
            requires_auth=False,
            has_cookies=has_cookies,
            notes=(
                "YouTube channel Videos, Shorts, and Streams tabs are enumerated. "
                "Members-only and playlist-only content still require their direct URLs."
                if youtube
                else (
                    "TikTok profiles are enumerated through yt-dlp with Chrome "
                    "impersonation. A cookie profile makes private/follow-only "
                    "uploads available; photo posts are read through gallery-dl "
                    "so each slide is discovered as an image."
                    if is_tiktok(url)
                    else "Playlist/channel enumeration depends on the site extractor."
                )
            ),
        )

    def classify(self, url: str) -> ClassifiedUrl:
        parts = urlsplit(url)
        normalized = normalize_tiktok_photo_url(url)
        collection = is_collection_url(normalized)
        handle = author_hint(normalized)
        return ClassifiedUrl(
            raw_url=url,
            normalized_url=normalized,
            category=UrlCategory.CHANNEL if collection else UrlCategory.SOCIAL_POST,
            platform=platform_label(normalized),
            domain=parts.netloc,
            author_hint=handle,
            title_hint=handle or platform_label(normalized),
            is_supported=True,
            requires_auth=False,
            metadata_extra={"provider": self.name},
        )

    def _base_opts(self) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "simulate": True,
            "socket_timeout": float(default_config.request_timeout_seconds),
            "retries": int(default_config.max_retries),
            "noplaylist": False,
        }
        return opts

    def _candidate_cookie_paths(self, url: str) -> list[str]:
        paths: list[str] = []
        seen: set[str] = set()
        for profile in lookup_cookie_profiles(self._cookie_candidate_urls(url)):
            path_str = getattr(profile, "cookie_file_path", None)
            if not path_str or path_str in seen:
                continue
            cookie_path = Path(path_str)
            if cookie_path.exists() and cookie_path.is_file():
                seen.add(path_str)
                paths.append(path_str)
        return paths

    @contextmanager
    def _using_cookie_override(self, cookie_path: str | None) -> Iterator[None]:
        local = getattr(self, "_cookie_override_local", None)
        if local is None:
            local = threading.local()
            self._cookie_override_local = local
        prev_path = getattr(local, "path", None)
        prev_active = getattr(local, "active", False)
        local.path = cookie_path
        local.active = True
        try:
            yield
        finally:
            local.path = prev_path
            local.active = prev_active

    def _current_cookie_override(self) -> str | None:
        local = getattr(self, "_cookie_override_local", None)
        return getattr(local, "path", None) if local is not None else None

    def _has_cookie_override(self) -> bool:
        local = getattr(self, "_cookie_override_local", None)
        return bool(getattr(local, "active", False)) if local is not None else False

    def _apply_auth(
        self,
        url: str,
        opts: dict[str, Any],
        cookie_file_override: str | None = None,
    ) -> None:
        try:
            from ..db import default_repository

            override_active = cookie_file_override is not None or self._has_cookie_override()
            effective_override = (
                cookie_file_override
                if cookie_file_override is not None
                else self._current_cookie_override()
            )
            if override_active:
                if effective_override:
                    cookie_path = Path(effective_override)
                    if cookie_path.exists() and cookie_path.is_file():
                        opts["cookiefile"] = str(cookie_path)
                else:
                    opts.pop("cookiefile", None)
            else:
                profile = lookup_cookie_profile(self._cookie_candidate_urls(url))
                if profile and profile.cookie_file_path:
                    cookie_path = Path(profile.cookie_file_path)
                    if cookie_path.exists() and cookie_path.is_file():
                        opts["cookiefile"] = str(cookie_path)
            headers = default_repository.get_domain_headers(url)
            if headers:
                opts["http_headers"] = headers
            if host_of(url) in TIKTOK_HOSTS:
                target = tiktok_impersonation_target()
                if target is not None:
                    opts["impersonate"] = target
        except Exception as exc:  # pragma: no cover - defensive auth wiring
            logger.debug(f"Cookie/header lookup skipped for {url}: {exc}")

    def _build_hydrator(self, hydrate_opts: dict[str, Any]) -> _EntryHydrator:
        return _EntryHydrator(hydrate_opts)

    def _enumerate_tab(
        self,
        enum_opts: dict[str, Any],
        enum_url: str,
    ) -> dict[str, Any] | None:
        with yt_dlp.YoutubeDL(enum_opts) as enum_ydl:
            strip_stale_waf_cookies(enum_ydl, enum_url)
            info = enum_ydl.extract_info(enum_url, download=False)
            if not info and is_tiktok(enum_url):
                info = self._resolve_tiktok_profile_via_waf(enum_ydl, enum_url)
            return info

    def _extract_single_info(self, opts: dict[str, Any], safe_url: str) -> Any:
        with yt_dlp.YoutubeDL(opts) as ydl:
            strip_stale_waf_cookies(ydl, safe_url)
            return ydl.extract_info(safe_url, download=False)

    def _hydrate_entries(
        self,
        entries: list[dict[str, Any]],
        hydrate_opts: dict[str, Any],
        limit: int,
        cancel_event: threading.Event,
        warn: Callable[[str], None],
        source_url: str,
        options: ScanOptions,
    ) -> Iterator[Post]:
        """Hydrate entries concurrently while streaming posts in completion order.

        yt-dlp's flat enumeration is fast; hydrating each video serially is the
        slow part of a channel scan. A bounded window keeps memory and request
        bursts under control and still allows prompt cancellation.
        """
        if not entries:
            return

        workers = min(HYDRATE_WORKERS, max(2, len(entries)))
        hydrator = self._build_hydrator(hydrate_opts)
        hydrator._cancel_event = cancel_event
        executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="xaku-hydrate")
        pending: dict[Any, dict[str, Any]] = {}
        iterator = iter(entries)
        exhausted = False
        emitted = 0

        def submit_next() -> None:
            nonlocal exhausted
            while not exhausted:
                try:
                    entry = next(iterator)
                except StopIteration:
                    exhausted = True
                    return
                if entry.get("_type") in ("playlist", "multi_video"):
                    warn(
                        "Nested playlists are not expanded automatically. "
                        "Scan the playlist URL directly for its videos."
                    )
                    continue
                pending[executor.submit(hydrator.hydrate, entry)] = entry
                return

        for _ in range(workers * 2):
            submit_next()

        try:
            while pending:
                if cancel_event.is_set():
                    return
                done, _ = wait(list(pending), return_when=FIRST_COMPLETED)
                for future in done:
                    entry = pending.pop(future)
                    if cancel_event.is_set():
                        return
                    try:
                        info, error = future.result()
                    except Exception as exc:  # defensive: worker failures are per-entry
                        info, error = None, str(exc)
                    if not info:
                        if is_tiktok(source_url) and options.include_images:
                            entry_url = entry.get("url") or entry.get("webpage_url")
                            if entry_url:
                                with self._using_cookie_override(
                                    hydrate_opts.get("cookiefile")
                                ):
                                    fallback_post = self._tiktok_image_post(
                                        normalize_tiktok_photo_url(str(entry_url)),
                                        source_url,
                                        entry,
                                        warn,
                                    )
                                if fallback_post is not None and fallback_post.media_items:
                                    emitted += 1
                                    yield fallback_post
                                    if emitted >= limit:
                                        return
                                    submit_next()
                                    continue
                        label = (
                            entry.get("title")
                            or entry.get("id")
                            or entry.get("url")
                            or "unknown entry"
                        )
                        warn(f"Skipped an unavailable entry: {label}")
                        logger.debug(f"Hydration failed for {label}: {error}")
                        submit_next()
                        continue
                    with self._using_cookie_override(hydrate_opts.get("cookiefile")):
                        post = self._post_from_info(info, source_url, warn)
                    if post is None:
                        # TikTok photo post with no retrievable slides. The
                        # fallback already warned; never emit the audio track.
                        submit_next()
                        continue
                    if not options.include_videos and not any(
                        item.media_type == MediaType.IMAGE
                        for item in post.media_items
                    ):
                        submit_next()
                        continue
                    emitted += 1
                    yield post
                    if emitted >= limit:
                        return
                    submit_next()
        finally:
            for future in pending:
                future.cancel()
            executor.shutdown(wait=False, cancel_futures=True)
            # Closing while workers are still in flight would race with them.
            if not pending:
                hydrator.close()

    @staticmethod
    def _tiktok_video_id(page_url: str, info: dict[str, Any]) -> str:
        """Return the numeric TikTok post id from metadata or its page URL."""
        value = info.get("id") or info.get("display_id")
        if value:
            return str(value)
        match = re.search(r"/(?:video|photo)/(\d+)", page_url)
        if match:
            return match.group(1)
        return page_url.rstrip("/").rsplit("/", 1)[-1]

    def _tiktok_web_data(self, page_url: str, video_id: str) -> dict[str, Any]:
        """Return TikTok's embedded post data using yt-dlp's browser session.

        TikTok denies gallery-dl's plain requests with HTTP 403, while yt-dlp
        succeeds because it sends Chrome's TLS fingerprint and solves the JS
        challenge. Reusing that extractor is the difference between a photo
        post returning all slides and disappearing from the scan.
        """
        opts = self._base_opts() | {"noplaylist": True, "extract_flat": False}
        self._apply_auth(page_url, opts)
        with yt_dlp.YoutubeDL(opts) as ydl:
            strip_stale_waf_cookies(ydl, page_url)
            extractor = ydl.get_info_extractor("TikTok")
            fetch = getattr(extractor, "_extract_web_data_and_status", None)
            if not callable(fetch):
                return {}
            data, _status = fetch(page_url, video_id, fatal=False)
        return data if isinstance(data, dict) else {}

    def _resolve_tiktok_profile_via_waf(
        self,
        ydl: yt_dlp.YoutubeDL,
        profile_url: str,
    ) -> dict[str, Any] | None:
        """Resolve a TikTok @user profile by solving SlardarWAF when embed fallback fails.

        yt-dlp's single-video extractor solves SlardarWAF challenges automatically, but
        TikTokUserIE._real_extract only tries /embed/@user when the initial webpage is
        challenged. Creators with embeds disabled fail even with valid cookies unless we
        solve the WAF challenge on the profile page and extract via ``tiktokuser:<secUid>``.
        """
        parts = urlsplit(profile_url)
        match = re.match(r"^/@([^/?#]+)/?$", parts.path)
        if not match or not is_tiktok(profile_url):
            return None
        username = match.group(1)

        try:
            extractor = ydl.get_info_extractor("TikTokUser")
        except Exception:
            return None
        if not extractor:
            return None

        headers_fn = getattr(extractor, "_generate_blockbuster_headers", None)
        headers = headers_fn() if callable(headers_fn) else {}
        download_webpage = getattr(extractor, "_download_webpage", None)
        get_universal = getattr(extractor, "_get_universal_data", None)
        solve_waf = getattr(extractor, "_solve_challenge_and_set_cookies", None)
        if not callable(download_webpage) or not callable(get_universal):
            return None

        user_url = f"https://www.tiktok.com/@{username}"
        webpage = (
            download_webpage(
                user_url,
                username,
                note=False,
                errnote=False,
                fatal=False,
                impersonate=True,
                headers=headers,
            )
            or ""
        )
        universal_data = get_universal(webpage, username) if webpage else None
        if not universal_data and webpage and callable(solve_waf):
            cookie_names: tuple[str | None, ...] = ()
            try:
                cookie_names = solve_waf(webpage)
                webpage = (
                    download_webpage(
                        user_url,
                        username,
                        note=False,
                        errnote=False,
                        fatal=False,
                        impersonate=True,
                        headers=headers,
                    )
                    or ""
                )
            except ExtractorError as exc:
                logger.debug(f"TikTok WAF challenge solve skipped for @{username}: {exc}")
                return None
            finally:
                cookiejar = getattr(extractor, "cookiejar", None)
                if cookiejar is not None:
                    for cn in filter(None, cookie_names):
                        try:
                            cookiejar.clear(domain=".tiktok.com", path="/", name=cn)
                        except Exception:
                            pass
            universal_data = get_universal(webpage, username) if webpage else None

        detail = (
            universal_data.get("webapp.user-detail")
            if isinstance(universal_data, dict)
            else None
        )
        if not isinstance(detail, dict):
            return None

        status_code = detail.get("statusCode")
        user_info = detail.get("userInfo") if isinstance(detail.get("userInfo"), dict) else {}
        user = user_info.get("user") if isinstance(user_info.get("user"), dict) else {}
        stats = user_info.get("stats") or user_info.get("statsV2") or {}

        if status_code == 10222 or user.get("privateAccount") is True:
            raise PrivateMediaError(
                f"TikTok account '@{username}' is private. Log into a TikTok "
                "account that has access and import fresh cookies.",
                details={
                    "url": profile_url,
                    "site": "tiktok",
                    "requires_cookies": True,
                },
            )

        sec_uid = user.get("secUid")
        if not sec_uid or not isinstance(sec_uid, str):
            if status_code == 209002:
                raise PrivateMediaError(
                    f"TikTok restricted profile '@{username}' behind session "
                    "verification. Import fresh logged-in TikTok cookies in "
                    "Settings and retry.",
                    details={
                        "url": profile_url,
                        "site": "tiktok",
                        "requires_cookies": True,
                    },
                )
            return None

        video_count = stats.get("videoCount") if isinstance(stats, dict) else None
        if video_count == 0:
            raise MediaUnavailableError(
                f"TikTok account '@{username}' does not have any public videos posted.",
                details={"url": profile_url, "site": "tiktok"},
            )

        return ydl.extract_info(f"tiktokuser:{sec_uid}", download=False)

    @staticmethod
    def _tiktok_slideshow_items(
        data: dict[str, Any],
        author: str,
        title: str | None,
        video_id: str,
        page_url: str,
        published_ts: float | None = None,
    ) -> list[Any]:
        """Build image items from TikTok's ``imagePost`` payload."""
        images = ((data.get("imagePost") or {}).get("images") or [])
        items: list[Any] = []
        seen: set[str] = set()
        if published_ts is None:
            published_ts = extract_published_timestamp(data)
        for index, image in enumerate(images):
            if not isinstance(image, dict):
                continue
            image_url = image.get("imageURL") or {}
            urls = image_url.get("urlList") or []
            if not urls:
                urls = (image.get("displayImage") or {}).get("urlList") or []
            media_url = next(
                (str(url) for url in urls if isinstance(url, str) and url),
                "",
            )
            if not media_url or media_url in seen:
                continue
            seen.add(media_url)
            path = media_url.split("?", 1)[0]
            extension = path.rsplit(".", 1)[-1].lower() if "." in path else "jpeg"
            if extension == "jpg":
                extension = "jpeg"
            width = image.get("imageWidth") or image_url.get("width")
            height = image.get("imageHeight") or image_url.get("height")
            format_info = MediaFormatInfo(
                format_id=f"image-{index}",
                container=extension,
                resolution=f"{width}x{height}" if width and height else None,
                width=width,
                height=height,
                is_direct_stream=True,
                url=media_url,
                requires_merge=False,
                format_note="original",
                http_headers={"Referer": "https://www.tiktok.com/"},
            )
            slide_meta: dict[str, Any] = {"post_id": video_id, "slideshow": True}
            if published_ts is not None:
                slide_meta["published_timestamp"] = published_ts
            items.append(
                make_media_item(
                    provider=YtDlpProvider.name,
                    source_url=page_url,
                    media_url=media_url,
                    media_type=MediaType.IMAGE,
                    post_id="",
                    title=title,
                    author=author,
                    thumbnail_url=media_url,
                    width=width,
                    height=height,
                    extension=extension,
                    mime_type=f"image/{extension}",
                    format_info=format_info,
                    provider_media_id=f"{video_id}:{index}",
                    attachment_index=index,
                    metadata_extra=slide_meta,
                )
            )
        return items

    def _tiktok_gallery_image_post(
        self,
        page_url: str,
        source_url: str,
        info: dict[str, Any],
        video_id: str,
        warn: Callable[[str], None] | None,
    ) -> Post | None:
        """Legacy slideshow fallback through gallery-dl (may be rate limited)."""
        from .gallerydl import GalleryDlProvider

        try:
            gallery = GalleryDlProvider()
            posts = list(
                gallery.iter_posts(
                    page_url,
                    ScanOptions(include_images=True, include_videos=False),
                    threading.Event(),
                )
            )
        except Exception as exc:
            if warn:
                warn(f"Could not load TikTok slideshow images: {exc}")
            logger.warning(f"TikTok slideshow fallback failed for {page_url}: {exc}")
            return None

        images = [
            item
            for post in posts
            for item in post.media_items
            if item.media_type == MediaType.IMAGE
        ]
        if not images:
            if warn:
                warn("A TikTok photo post did not return any slide images.")
            return None

        author = str(
            info.get("uploader")
            or info.get("channel")
            or info.get("creator")
            or next((post.author for post in posts if post.author), "media")
        )
        return make_post(
            provider=self.name,
            source_url=source_url,
            post_key=f"tiktok:{video_id}",
            provider_post_id=video_id,
            author=author,
            title=info.get("title") or next((post.title for post in posts if post.title), None),
            media_items=images,
            post_url=page_url,
            metadata_extra={
                "extractor": "TikTok",
                "slideshow": True,
                "media_provider": GalleryDlProvider.name,
            },
        )

    def _tiktok_image_post(
        self,
        page_url: str,
        source_url: str,
        info: dict[str, Any],
        warn: Callable[[str], None] | None = None,
    ) -> Post | None:
        """Build a TikTok slideshow post from the post's own slide images.

        yt-dlp only exposes the background audio track for photo-mode posts, so
        a normal video item would download as an MP3. yt-dlp's embedded post
        data (``imagePost.images``) contains the real slides and is fetched with
        the same impersonated session that enumerated the post. gallery-dl is
        kept as a fallback for unusual posts, but is unreliable here because
        TikTok blocks its plain HTTP client.
        """
        video_id = self._tiktok_video_id(page_url, info)
        data: dict[str, Any] = {}
        try:
            data = self._tiktok_web_data(page_url, video_id)
        except Exception as exc:  # fall back to gallery-dl below
            logger.debug(f"TikTok slide data unavailable for {page_url}: {exc}")

        author = str(
            (data.get("author") or {}).get("uniqueId")
            or info.get("uploader")
            or info.get("channel")
            or info.get("creator")
            or "media"
        )
        title = data.get("desc") or info.get("title")
        published_ts = extract_published_timestamp(data) or extract_published_timestamp(info)
        items = self._tiktok_slideshow_items(
            data,
            author,
            title,
            video_id,
            page_url,
            published_ts=published_ts,
        )
        author_info = data.get("author") if isinstance(data.get("author"), dict) else {}
        author_avatar = (
            author_info.get("avatarLarger")
            or author_info.get("avatarMedium")
            or author_info.get("avatarThumb")
            or info.get("uploader_avatar")
            or info.get("creator_avatar")
        )
        if items:
            if isinstance(author_avatar, str) and author_avatar.strip():
                items[0].metadata_extra["author_avatar"] = author_avatar.strip()
            created_at = (
                datetime.fromtimestamp(published_ts, tz=UTC)
                if published_ts is not None
                else None
            )
            return make_post(
                provider=self.name,
                source_url=source_url,
                post_key=f"tiktok:{video_id}",
                provider_post_id=video_id,
                author=author,
                title=title,
                media_items=items,
                post_url=page_url,
                created_at=created_at,
                metadata_extra={
                    "extractor": "TikTok",
                    "slideshow": True,
                    "media_provider": self.name,
                },
            )

        if data:
            return None

        return self._tiktok_gallery_image_post(
            page_url, source_url, info, video_id, warn
        )

    def _resolve_tiktok_profile_meta(
        self,
        ydl: yt_dlp.YoutubeDL,
        username: str,
    ) -> tuple[str | None, str | None, int | None, bool]:
        """Resolve ``(author_id, sec_uid, video_count, is_private)`` for a TikTok profile."""
        uid: str | None = None
        sec_uid: str | None = None
        video_count: int | None = None
        is_private = False

        try:
            extractor = ydl.get_info_extractor("TikTokUser")
            if extractor:
                headers_fn = getattr(extractor, "_generate_blockbuster_headers", None)
                headers = headers_fn() if callable(headers_fn) else {}
                user_url = f"https://www.tiktok.com/@{username}"
                webpage = (
                    extractor._download_webpage(
                        user_url,
                        username,
                        note=False,
                        errnote=False,
                        fatal=False,
                        impersonate=True,
                        headers=headers,
                    )
                    or ""
                )
                universal = (
                    extractor._get_universal_data(webpage, username) if webpage else None
                )
                solve_waf = getattr(extractor, "_solve_challenge_and_set_cookies", None)
                if not universal and webpage and callable(solve_waf):
                    cookie_names: tuple[str | None, ...] = ()
                    try:
                        cookie_names = solve_waf(webpage)
                        webpage = (
                            extractor._download_webpage(
                                user_url,
                                username,
                                note=False,
                                errnote=False,
                                fatal=False,
                                impersonate=True,
                                headers=headers,
                            )
                            or ""
                        )
                        universal = (
                            extractor._get_universal_data(webpage, username)
                            if webpage
                            else None
                        )
                    except ExtractorError as exc:
                        logger.debug("TikTok profile WAF solve skipped for @%s: %s", username, exc)
                    finally:
                        cookiejar = getattr(extractor, "cookiejar", None)
                        if cookiejar is not None:
                            for cn in filter(None, cookie_names):
                                try:
                                    cookiejar.clear(domain=".tiktok.com", path="/", name=cn)
                                except Exception:
                                    pass
                detail = (
                    universal.get("webapp.user-detail")
                    if isinstance(universal, dict)
                    else None
                )
                if isinstance(detail, dict):
                    user_info = detail.get("userInfo")
                    user_obj = (
                        user_info.get("user")
                        if isinstance(user_info, dict)
                        else {}
                    )
                    if isinstance(user_obj, dict):
                        if user_obj.get("id"):
                            uid = str(user_obj["id"])
                        if user_obj.get("secUid"):
                            sec_uid = str(user_obj["secUid"])
                    stats = (
                        user_info.get("stats") or user_info.get("statsV2")
                        if isinstance(user_info, dict)
                        else None
                    )
                    if isinstance(stats, dict):
                        raw_cnt = stats.get("videoCount")
                        if isinstance(raw_cnt, int):
                            video_count = raw_cnt
                    if detail.get("statusCode") == 10222 and not video_count:
                        is_private = True
                    if sec_uid:
                        return uid, sec_uid, video_count, is_private
        except Exception:
            pass

        try:
            res = ydl.urlopen(f"https://www.tiktok.com/embed/@{username}")
            html = res.read().decode("utf-8", errors="replace")
            m = re.search(
                r'"uid":"(\d+)"|"userInfo":\{"user":\{"id":"(\d+)"|"authorId":"(\d+)"',
                html,
            )
            if m:
                uid = uid or next((g for g in m.groups() if g), None)
            m_sec = re.search(r'"secUid":"([^"]+)"', html)
            if m_sec and m_sec.group(1):
                sec_uid = sec_uid or m_sec.group(1)
        except Exception:
            pass
        return uid, sec_uid, video_count, is_private

    def _resolve_tiktok_identity(
        self,
        ydl: yt_dlp.YoutubeDL,
        username: str,
    ) -> tuple[str | None, str | None]:
        """Resolve numeric author ID and ``secUid`` for TikTok story enumeration."""
        uid, sec_uid, _cnt, _priv = self._resolve_tiktok_profile_meta(ydl, username)
        return uid, sec_uid

    @staticmethod
    def _tiktok_jar_cookie_header(ext: Any) -> str | None:
        """Build a Cookie header for TikTok from the active YoutubeDL cookiejar."""
        downloader = getattr(ext, "_downloader", None)
        jar = getattr(downloader, "cookiejar", None)
        if not jar:
            return None
        pairs: list[str] = []
        try:
            for cookie in jar:
                domain = (getattr(cookie, "domain", "") or "").lower()
                if "tiktok" in domain and cookie.name and cookie.value is not None:
                    pairs.append(f"{cookie.name}={cookie.value}")
        except Exception:
            return None
        return "; ".join(pairs) if pairs else None

    @staticmethod
    def _inject_tiktok_playable_formats(
        parsed_info: dict[str, Any],
        raw_item: dict[str, Any],
        post_url: str,
        *,
        cookie_hdr: str | None = None,
    ) -> None:
        """Promote ``www.tiktok.com/aweme/v1/play/`` format URLs ahead of ``webapp-prime``.

        Direct ``v16/v19-webapp-prime.tiktok.com`` URLs from ``item_list`` routinely
        return HTTP 403 to Electron's remote preview proxy, whereas the companion
        ``www.tiktok.com/aweme/v1/play/`` URLs in ``bitrateInfo.PlayAddr.UrlList``
        redirect to valid MP4 streams (206 Partial Content). Keeping H.264 playable
        URLs available alongside higher-bitrate streams makes previews work reliably.
        """
        headers: dict[str, str] = {"Referer": post_url}
        if cookie_hdr:
            headers["Cookie"] = cookie_hdr

        existing_hdrs = parsed_info.get("http_headers")
        if isinstance(existing_hdrs, dict):
            parsed_info["http_headers"] = {**existing_hdrs, **headers}
        else:
            parsed_info["http_headers"] = dict(headers)

        video_obj = raw_item.get("video") if isinstance(raw_item.get("video"), dict) else {}
        bitrate_info = video_obj.get("bitrateInfo")
        if not isinstance(bitrate_info, list):
            bitrate_info = []

        www_formats: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for idx, entry in enumerate(bitrate_info):
            if not isinstance(entry, dict):
                continue
            play_addr = entry.get("PlayAddr")
            if not isinstance(play_addr, dict):
                continue
            url_list = play_addr.get("UrlList")
            if not isinstance(url_list, list):
                continue
            www_urls = [
                str(u)
                for u in url_list
                if isinstance(u, str) and "www.tiktok.com" in u and u not in seen_urls
            ]
            if not www_urls:
                continue

            raw_codec = str(entry.get("CodecType") or entry.get("GearName") or "").lower()
            is_h264 = "h264" in raw_codec or "avc" in raw_codec
            if is_h264:
                vcodec = "h264"
            elif "265" in raw_codec or "hvc" in raw_codec:
                vcodec = "hevc"
            else:
                vcodec = raw_codec or "h264"
            width = play_addr.get("Width") or video_obj.get("width")
            height = play_addr.get("Height") or video_obj.get("height")
            raw_bitrate = entry.get("Bitrate")
            tbr = (
                round(float(raw_bitrate) / 1000.0, 2)
                if isinstance(raw_bitrate, (int, float)) and raw_bitrate > 0
                else None
            )
            filesize = play_addr.get("DataSize")
            codec_tag = "h264" if is_h264 else "hevc"

            for u_idx, www_url in enumerate(www_urls):
                seen_urls.add(www_url)
                www_formats.append(
                    {
                        "format_id": f"tt_play_{codec_tag}_{height or 0}p_{idx}_{u_idx}",
                        "url": www_url,
                        "ext": "mp4",
                        "vcodec": vcodec,
                        "acodec": "aac",
                        "width": width if isinstance(width, int) else None,
                        "height": height if isinstance(height, int) else None,
                        "tbr": tbr,
                        "filesize": filesize if isinstance(filesize, int) else None,
                        "preference": 50,
                        "source_preference": 50,
                        "http_headers": dict(headers),
                    }
                )

        existing_formats = [
            f for f in (parsed_info.get("formats") or []) if isinstance(f, dict)
        ]
        for fmt in existing_formats:
            fmt_hdrs = fmt.get("http_headers")
            fmt["http_headers"] = (
                {**fmt_hdrs, **headers} if isinstance(fmt_hdrs, dict) else dict(headers)
            )
            url_str = str(fmt.get("url") or "")
            if www_formats and "webapp-prime.tiktok.com" in url_str:
                fmt["preference"] = -50
                fmt["source_preference"] = -50

        if www_formats:
            # Prefer highest-resolution H.264/HEVC www.tiktok.com URLs first so
            # both Chromium preview (H.264) and quality selection get non-403 streams.
            parsed_info["formats"] = www_formats + existing_formats
            h264_www = [f for f in www_formats if f.get("vcodec") == "h264"]
            best_preview = max(
                h264_www or www_formats,
                key=lambda f: (int(f.get("height") or 0), float(f.get("tbr") or 0.0)),
            )
            parsed_info["url"] = best_preview["url"]

    def _tiktok_direct_post_from_item(
        self,
        ext: Any,
        raw_item: dict[str, Any],
        *,
        username: str,
        source_url: str,
        options: ScanOptions,
        hydrate_opts: dict[str, Any],
        warn: Callable[[str], None],
    ) -> Post | None:
        """Build a full video or slideshow Post directly from TikTok ``item_list`` JSON."""
        item_id = str(raw_item.get("id") or "")
        if not item_id:
            return None
        author_obj = raw_item.get("author") if isinstance(raw_item.get("author"), dict) else {}
        item_author = str(author_obj.get("uniqueId") or username)
        avatar = (
            author_obj.get("avatarLarger")
            or author_obj.get("avatarMedium")
            or author_obj.get("avatarThumb")
        )
        is_slideshow = bool(raw_item.get("imagePost"))

        if is_slideshow:
            if not options.include_images:
                return None
            post_url = f"https://www.tiktok.com/@{item_author}/photo/{item_id}"
            published_ts = extract_published_timestamp(raw_item)
            title = raw_item.get("desc")
            items = self._tiktok_slideshow_items(
                raw_item,
                item_author,
                title,
                item_id,
                post_url,
                published_ts=published_ts,
            )
            if items:
                if isinstance(avatar, str) and avatar.strip():
                    items[0].metadata_extra["author_avatar"] = avatar.strip()
                created_at = (
                    datetime.fromtimestamp(published_ts, tz=UTC)
                    if published_ts is not None
                    else None
                )
                return make_post(
                    provider=self.name,
                    source_url=source_url,
                    post_key=f"tiktok:{item_id}",
                    provider_post_id=item_id,
                    author=item_author,
                    title=title,
                    media_items=items,
                    post_url=post_url,
                    created_at=created_at,
                    metadata_extra={
                        "extractor": "TikTok",
                        "slideshow": True,
                        "media_provider": self.name,
                    },
                )
            return self._tiktok_image_post(post_url, source_url, {"uploader": item_author}, warn)

        if not options.include_videos:
            return None

        post_url = f"https://www.tiktok.com/@{item_author}/video/{item_id}"
        parsed_info = ext._parse_aweme_video_web(raw_item, post_url, item_id, extract_flat=False)
        parsed_info["webpage_url"] = post_url
        if isinstance(avatar, str) and avatar.strip():
            parsed_info["uploader_avatar"] = avatar.strip()
        video_obj = raw_item.get("video") if isinstance(raw_item.get("video"), dict) else {}
        if not parsed_info.get("thumbnail"):
            thumb = (
                video_obj.get("originCover")
                or video_obj.get("cover")
                or video_obj.get("dynamicCover")
            )
            if isinstance(thumb, str) and thumb.startswith("http"):
                parsed_info["thumbnail"] = thumb
        video_fmts = [
            f
            for f in (parsed_info.get("formats") or [])
            if isinstance(f, dict) and f.get("vcodec") and f.get("vcodec") != "none"
        ]
        if not video_fmts:
            # TikTok item_list sometimes returns removed/restricted videos with
            # duration > 0 and empty playAddr/downloadAddr/bitrateInfo. Skipping
            # them immediately avoids a 20s single-page + gallery-dl stall.
            if (video_obj.get("duration") or 0) > 0 and not (
                video_obj.get("playAddr")
                or video_obj.get("downloadAddr")
                or video_obj.get("bitrateInfo")
            ):
                return None
            hydrated = self._extract_single_info(hydrate_opts, post_url)
            if isinstance(hydrated, dict):
                parsed_info = hydrated
        cookie_hdr = self._tiktok_jar_cookie_header(ext)
        self._inject_tiktok_playable_formats(
            parsed_info, raw_item, post_url, cookie_hdr=cookie_hdr
        )
        return self._post_from_info(parsed_info, source_url, warn)

    def _iter_tiktok_profile_direct(
        self,
        safe_url: str,
        options: ScanOptions,
        cancel_event: threading.Event,
        on_page: PageCallback | None,
        warn: Callable[[str], None],
        on_total: TotalCallback | None,
        *,
        cookie_file_override: str | None = None,
    ) -> tuple[bool, Iterator[Post]]:
        """Stream a TikTok ``/@user`` profile directly from ``/api/post/item_list/``.

        Returns ``(handled, iterator)``: if profile identity resolves cleanly, pages
        stream live with full video formats & slideshow images (avoiding synchronous
        500-item ``yt-dlp`` blocking, per-video HTTP fetches, and slow empty-week loops).
        """
        path_match = re.match(r"^/@([^/?#]+)(?:/videos)?/?$", urlsplit(safe_url).path)
        if not path_match:
            return False, iter(())
        username = path_match.group(1)

        limit = options.max_posts or SAFETY_MAX_POSTS
        fav_ctx = getattr(options, "_favorite_cache_ctx", None)
        warm_cache = bool(fav_ctx is not None and getattr(fav_ctx, "has_warm_cache", False))
        opts = self._base_opts() | {"noplaylist": True, "extract_flat": False}
        self._apply_auth(safe_url, opts, cookie_file_override=cookie_file_override)

        ydl = yt_dlp.YoutubeDL(opts)

        def _close_ydl() -> None:
            close_fn = getattr(ydl, "close", None)
            if callable(close_fn):
                close_fn()

        try:
            strip_stale_waf_cookies(ydl, safe_url)
            uid, sec_uid, video_count, is_private = self._resolve_tiktok_profile_meta(
                ydl, username
            )
        except Exception:
            _close_ydl()
            return False, iter(())

        if is_private:
            _close_ydl()
            raise PrivateMediaError(
                f"TikTok profile '@{username}' is private. Log into a following account.",
                details={"url": safe_url, "site": "tiktok"},
            )
        if video_count == 0 and not sec_uid:
            _close_ydl()
            raise MediaUnavailableError(
                f"TikTok user '@{username}' has no public videos posted.",
                details={"url": safe_url, "site": "tiktok"},
            )
        if not sec_uid:
            _close_ydl()
            return False, iter(())

        def _stream() -> Iterator[Post]:
            emitted = 0
            seen_entries: set[str] = set()
            try:
                ext = ydl.get_info_extractor("TikTokUser")
                if on_total and video_count and video_count > 0:
                    on_total(min(limit, video_count), None)

                cursor = int(time.time() * 1000)
                seen_cursors: set[int] = set()
                consecutive_empty = 0
                failed_pages = 0
                early_stopped = False

                for page in range(1, 200):
                    if cancel_event.is_set() or emitted >= limit or early_stopped:
                        break
                    if cursor in seen_cursors or cursor < 1472706000000:
                        break
                    seen_cursors.add(cursor)

                    resp = ext._download_json(
                        ext._API_BASE_URL,
                        username,
                        note=False,
                        errnote=False,
                        fatal=False,
                        query=ext._build_web_query(sec_uid, cursor),
                    )
                    if cancel_event.is_set():
                        break
                    if not isinstance(resp, dict):
                        failed_pages += 1
                        if failed_pages >= 2:
                            break
                        cursor -= 7 * 86_400_000
                        continue
                    failed_pages = 0

                    raw_items = resp.get("itemList") or []
                    if not isinstance(raw_items, list):
                        raw_items = []
                    new_items = [
                        it
                        for it in raw_items
                        if isinstance(it, dict)
                        and it.get("id")
                        and str(it["id"]) not in seen_entries
                    ]

                    if not new_items:
                        consecutive_empty += 1
                        if consecutive_empty >= 4 or not resp.get("hasMorePrevious"):
                            break
                        cursor -= 7 * 86_400_000
                        continue

                    consecutive_empty = 0
                    if on_page:
                        on_page(page)

                    for raw_item in new_items:
                        if cancel_event.is_set() or emitted >= limit:
                            break
                        item_id = str(raw_item["id"])
                        seen_entries.add(item_id)
                        author_obj = (
                            raw_item.get("author")
                            if isinstance(raw_item.get("author"), dict)
                            else {}
                        )
                        item_author = str(author_obj.get("uniqueId") or username)
                        post_url = f"https://www.tiktok.com/@{item_author}/video/{item_id}"

                        if warm_cache:
                            setattr(fav_ctx, "_enumerated_with_cache", True)
                            entry_settled = fav_ctx.is_settled(item_id, post_url)
                            tripped = fav_ctx.record_section_keys(
                                f"ytdlp:{safe_url}", (item_id, post_url)
                            )
                            if entry_settled:
                                if tripped:
                                    early_stopped = True
                                    break
                                continue

                        try:
                            post = self._tiktok_direct_post_from_item(
                                ext,
                                raw_item,
                                username=username,
                                source_url=safe_url,
                                options=options,
                                hydrate_opts=opts,
                                warn=warn,
                            )
                        except Exception as exc:
                            warn(f"Skipped TikTok item {item_id}: {exc}")
                            continue
                        if post is None or not post.media_items:
                            continue

                        emitted += 1
                        if on_total and (not video_count or video_count <= 0):
                            on_total(emitted, None)
                        yield post

                    if early_stopped or emitted >= limit or not resp.get("hasMorePrevious"):
                        break

                    last_ts = raw_items[-1].get("createTime") if raw_items else None
                    try:
                        next_cursor = int(float(last_ts) * 1000) if last_ts else 0
                    except (TypeError, ValueError):
                        next_cursor = 0
                    if not next_cursor or next_cursor >= cursor:
                        next_cursor = cursor - 7 * 86_400_000
                    cursor = next_cursor

                if not cancel_event.is_set() and emitted < limit:
                    for story_post in self._iter_tiktok_stories(
                        username,
                        source_url=safe_url,
                        ydl_opts=opts,
                        options=options,
                        cancel_event=cancel_event,
                        warn=warn,
                        seen_ids=seen_entries,
                        known_author_id=uid,
                        known_sec_uid=sec_uid,
                        best_effort=True,
                    ):
                        if warm_cache:
                            setattr(fav_ctx, "_enumerated_with_cache", True)
                        yield story_post
                        emitted += 1
                        if emitted >= limit:
                            break
            finally:
                _close_ydl()

        return True, _stream()

    def _tiktok_story_post(
        self,
        item_data: dict[str, Any],
        *,
        username: str,
        source_url: str,
        options: ScanOptions,
    ) -> Post | None:
        """Build a Post from one TikTok story item returned by ``story/item_list``."""
        sid = str(item_data.get("id") or "").strip()
        if not sid:
            return None
        author_obj = item_data.get("author") if isinstance(item_data.get("author"), dict) else {}
        author = str(author_obj.get("uniqueId") or username or "tiktok")
        page_url = f"https://www.tiktok.com/@{author}/video/{sid}"
        caption = item_data.get("desc") or f"TikTok Story {sid}"
        published_ts = extract_published_timestamp(item_data)
        created_at = (
            datetime.fromtimestamp(published_ts, tz=UTC)
            if published_ts is not None
            else None
        )
        avatar = (
            author_obj.get("avatarLarger")
            or author_obj.get("avatarMedium")
            or author_obj.get("avatarThumb")
        )

        # Photo / slideshow story
        if isinstance(item_data.get("imagePost"), dict) and options.include_images:
            slide_items = self._tiktok_slideshow_items(
                item_data,
                author,
                caption,
                sid,
                page_url,
                published_ts=published_ts,
            )
            if slide_items:
                for it in slide_items:
                    it.metadata_extra["is_story"] = True
                if isinstance(avatar, str) and avatar.strip():
                    slide_items[0].metadata_extra["author_avatar"] = avatar.strip()
                return make_post(
                    provider=self.name,
                    source_url=source_url,
                    post_key=f"tiktok:story:{sid}",
                    provider_post_id=sid,
                    author=author,
                    title=caption,
                    media_items=slide_items,
                    post_url=page_url,
                    created_at=created_at,
                    metadata_extra={"extractor": "TikTok", "is_story": True},
                )

        # Video story
        if not options.include_videos:
            return None
        video_obj = item_data.get("video") if isinstance(item_data.get("video"), dict) else {}
        if not video_obj:
            return None
        formats: list[MediaFormatInfo] = []
        seen_urls: set[str] = set()
        req_headers = {"Referer": "https://www.tiktok.com/"}

        def _push_url(
            raw_u: Any,
            *,
            fmt_id: str,
            width: Any = None,
            height: Any = None,
            note: str = "story",
        ) -> None:
            if isinstance(raw_u, list):
                for candidate in raw_u:
                    _push_url(candidate, fmt_id=fmt_id, width=width, height=height, note=note)
                return
            if not isinstance(raw_u, str) or not raw_u.startswith("http") or raw_u in seen_urls:
                return
            seen_urls.add(raw_u)
            w_val = int(width) if isinstance(width, int) and width > 0 else None
            h_val = int(height) if isinstance(height, int) and height > 0 else None
            existing_ids = {f.format_id for f in formats}
            safe_fmt_id = fmt_id if fmt_id not in existing_ids else f"{fmt_id}-{len(formats)}"
            formats.append(
                MediaFormatInfo(
                    format_id=safe_fmt_id,
                    container="mp4",
                    resolution=f"{h_val}p" if h_val else None,
                    video_codec="h264",
                    audio_codec="aac",
                    width=w_val,
                    height=h_val,
                    is_direct_stream=True,
                    url=raw_u,
                    requires_merge=False,
                    format_note=note,
                    http_headers=req_headers,
                )
            )

        for entry in video_obj.get("bitrateInfo") or []:
            if not isinstance(entry, dict):
                continue
            pa = entry.get("PlayAddr") if isinstance(entry.get("PlayAddr"), dict) else {}
            _push_url(
                pa.get("UrlList"),
                fmt_id=str(entry.get("GearName") or "mp4"),
                width=pa.get("Width") or video_obj.get("width"),
                height=pa.get("Height") or video_obj.get("height"),
                note=str(entry.get("QualityType") or "story"),
            )
        _push_url(
            video_obj.get("downloadAddr") or video_obj.get("playAddr"),
            fmt_id="default",
            width=video_obj.get("width"),
            height=video_obj.get("height"),
        )
        if not formats:
            return None

        formats.sort(key=lambda f: f.resolution_sort_key, reverse=True)
        best = formats[0]
        thumb = (
            video_obj.get("cover")
            or video_obj.get("originCover")
            or video_obj.get("dynamicCover")
        )
        duration = video_obj.get("duration")
        item_meta: dict[str, Any] = {
            "extractor": "TikTok",
            "is_story": True,
            "formats_available": len(formats),
        }
        if published_ts is not None:
            item_meta["published_timestamp"] = published_ts
        if isinstance(avatar, str) and avatar.strip():
            item_meta["author_avatar"] = avatar.strip()
        thumb_url = str(thumb) if isinstance(thumb, str) and thumb.startswith("http") else None
        dur_secs = (
            float(duration)
            if isinstance(duration, (int, float)) and duration > 0
            else None
        )
        item = make_media_item(
            provider=self.name,
            source_url=source_url,
            media_url=best.url or page_url,
            media_type=MediaType.VIDEO,
            post_id="",
            title=caption,
            author=author,
            thumbnail_url=thumb_url,
            duration_seconds=dur_secs,
            width=best.width,
            height=best.height,
            extension="mp4",
            mime_type="video/mp4",
            format_info=best,
            provider_media_id=sid,
            post_url=page_url,
            attachment_index=0,
            metadata_extra=item_meta,
        )
        item.available_formats = formats
        return make_post(
            provider=self.name,
            source_url=source_url,
            post_key=f"tiktok:story:{sid}",
            provider_post_id=sid,
            author=author,
            title=caption,
            media_items=[item],
            post_url=page_url,
            created_at=created_at,
            metadata_extra={"extractor": "TikTok", "is_story": True},
        )

    def _iter_tiktok_stories(
        self,
        username: str,
        *,
        source_url: str,
        ydl_opts: dict[str, Any],
        options: ScanOptions,
        cancel_event: threading.Event,
        warn: Callable[[str], None],
        seen_ids: set[str],
        known_author_id: str | None = None,
        known_sec_uid: str | None = None,
        best_effort: bool = True,
    ) -> Iterator[Post]:
        """Discover active TikTok Stories via TikTok's web story endpoint using impersonation."""
        if cancel_event.is_set():
            return
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                author_id = known_author_id
                sec_uid = known_sec_uid
                if not author_id or not sec_uid:
                    resolved_uid, resolved_sec = self._resolve_tiktok_identity(ydl, username)
                    author_id = author_id or resolved_uid
                    sec_uid = sec_uid or resolved_sec
                if not author_id:
                    if not best_effort:
                        warn(f"Could not resolve TikTok account ID for @{username} stories.")
                    return
                ext = ydl.get_info_extractor("TikTokUser")
                device_id = getattr(ext, "_DEVICE_ID", "7298765432109876543")
                profile_ref = f"https://www.tiktok.com/@{username}"
                # TikTok story/item_list expects cursor="0" with loadBackward="false"
                # (passing current epoch ms with loadBackward="false" asks for future stories).
                passes: list[tuple[str, int | str]] = [
                    ("false", "0"),
                    ("true", int(time.time() * 1000)),
                ]
                yielded_any = False
                for pass_idx, (load_backward, initial_cursor) in enumerate(passes):
                    if pass_idx > 0 and yielded_any:
                        break
                    cursor: int | str = initial_cursor
                    seen_cursors: set[str] = set()
                    for _page in range(10):
                        if cancel_event.is_set():
                            return
                        cur_str = str(cursor)
                        if cur_str in seen_cursors:
                            break
                        seen_cursors.add(cur_str)
                        query = {
                            "aid": "1988",
                            "app_language": "en",
                            "app_name": "tiktok_web",
                            "browser_language": "en-US",
                            "browser_name": "Mozilla",
                            "browser_online": "true",
                            "browser_platform": "Win32",
                            "browser_version": "5.0 (Windows)",
                            "channel": "tiktok_web",
                            "cookie_enabled": "true",
                            "count": "30",
                            "cursor": cur_str,
                            "device_id": device_id,
                            "device_platform": "web_pc",
                            "focus_state": "true",
                            "from_page": "user",
                            "history_len": "2",
                            "is_fullscreen": "false",
                            "is_page_visible": "true",
                            "language": "en",
                            "os": "windows",
                            "priority_region": "",
                            "referer": profile_ref,
                            "region": "US",
                            "screen_height": "1080",
                            "screen_width": "1920",
                            "secUid": sec_uid or "",
                            "tz_name": "UTC",
                            "verifyFp": "verify_0123456",
                            "webcast_language": "en",
                            "authorId": author_id,
                            "loadBackward": load_backward,
                        }
                        data = ext._download_json(
                            "https://www.tiktok.com/api/story/item_list/",
                            username,
                            note=False,
                            errnote=False,
                            query=query,
                            headers={"Referer": profile_ref},
                            fatal=False,
                        )
                        if not isinstance(data, dict):
                            break
                        items = data.get("itemList") or data.get("stories") or []
                        if not isinstance(items, list) or not items:
                            if data.get("TotalCount") in (0, "0"):
                                return
                            break
                        for raw_item in items:
                            if cancel_event.is_set():
                                return
                            if not isinstance(raw_item, dict):
                                continue
                            sid = str(raw_item.get("id") or "")
                            if sid and sid in seen_ids:
                                continue
                            if sid:
                                seen_ids.add(sid)
                            post = self._tiktok_story_post(
                                raw_item,
                                username=username,
                                source_url=source_url,
                                options=options,
                            )
                            if post is not None:
                                yielded_any = True
                                yield post
                        if load_backward == "false":
                            if not data.get("HasMoreAfter"):
                                break
                            next_cur = data.get("MaxCursor")
                        else:
                            if not data.get("HasMoreBefore"):
                                break
                            next_cur = data.get("MinCursor")
                        if not next_cur:
                            break
                        cursor = next_cur
        except Exception as exc:
            if not best_effort:
                warn(f"Could not fetch TikTok stories for @{username}: {exc}")
            else:
                logger.debug("TikTok stories check skipped for @%s: %s", username, exc)

    def fetch_thumbnail(self, url: str) -> str | None:
        """Return the page's primary thumbnail URL, or None when unavailable."""
        opts = self._base_opts() | {"noplaylist": True, "extract_flat": False}
        self._apply_auth(url, opts)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            logger.debug(f"Thumbnail lookup failed for {url}: {exc}")
            return None
        if not isinstance(info, dict):
            return None
        thumbnail = info.get("thumbnail")
        if thumbnail:
            return str(thumbnail)
        for candidate in info.get("thumbnails") or []:
            if isinstance(candidate, dict) and candidate.get("url"):
                return str(candidate["url"])
        return None

    def _post_from_info(
        self,
        info: dict[str, Any],
        source_url: str,
        warn: Callable[[str], None] | None = None,
    ) -> Post | None:
        formats = normalize_formats(
            info.get("formats", []), info.get("http_headers")
        )
        page_url = info.get("webpage_url") or source_url
        video_formats = [
            fmt
            for fmt in formats
            if fmt.video_codec
            or (
                fmt.is_direct_stream
                and not fmt.audio_codec
                and (fmt.container or "").lower()
                in ("mp4", "webm", "mov", "m4v", "mkv", "flv", "ogv")
                and "audio" not in (fmt.format_id or "").lower()
            )
        ]

        if is_tiktok(source_url) and not video_formats:
            # Photo-mode posts only expose their background audio to yt-dlp.
            # Return the slide images when gallery-dl can provide them, and no
            # post at all when it cannot, so an MP3 is never presented as video.
            return self._tiktok_image_post(page_url, source_url, info, warn)

        best = video_formats[0] if video_formats else (formats[0] if formats else None)
        stream_url = (
            (best.url if best and best.url else None)
            or info.get("webpage_url")
            or source_url
        )
        video_id = str(info.get("id") or info.get("display_id") or stream_url)
        author = (
            info.get("uploader")
            or info.get("channel")
            or info.get("creator")
            or info.get("uploader_id")
            or "media"
        )
        published_ts = extract_published_timestamp(info)
        created_at = (
            datetime.fromtimestamp(published_ts, tz=UTC)
            if published_ts is not None
            else None
        )
        post_key = f"{platform_label(source_url)}:{video_id}"
        post = make_post(
            provider=self.name,
            source_url=source_url,
            post_key=post_key,
            provider_post_id=video_id,
            author=str(author),
            title=info.get("title"),
            media_items=[],
            post_url=page_url,
            created_at=created_at,
            metadata_extra={
                "extractor": info.get("extractor_key") or info.get("extractor"),
                "view_count": info.get("view_count"),
            },
        )
        item_meta: dict[str, Any] = {"formats_available": len(formats)}
        for avatar_key in ("uploader_avatar", "creator_avatar", "channel_avatar"):
            val = info.get(avatar_key)
            if isinstance(val, str) and val.strip():
                item_meta["author_avatar"] = val.strip()
                break
        if published_ts is not None:
            item_meta["published_timestamp"] = published_ts
        item = make_media_item(
            provider=self.name,
            source_url=source_url,
            media_url=stream_url,
            media_type=MediaType.VIDEO,
            post_id=post.id,
            title=info.get("title"),
            author=str(author),
            thumbnail_url=info.get("thumbnail"),
            duration_seconds=float(info["duration"]) if info.get("duration") else None,
            width=info.get("width") or (best.width if best else None),
            height=info.get("height") or (best.height if best else None),
            filesize_bytes=info.get("filesize")
            or info.get("filesize_approx")
            or (best.filesize_bytes if best else None),
            extension=(best.container if best else "mp4"),
            mime_type="video/mp4",
            format_info=best,
            provider_media_id=video_id,
            post_url=page_url,
            attachment_index=0,
            metadata_extra=item_meta,
        )
        item.available_formats = formats
        post.media_items = [item]
        post.post_type = Post.infer_type(post.media_items)
        return post

    def iter_posts(
        self,
        url: str,
        options: ScanOptions,
        cancel_event: threading.Event,
        on_page: PageCallback | None = None,
        on_warning: Callable[[str], None] | None = None,
        on_total: TotalCallback | None = None,
    ) -> Iterator[Post]:
        safe_url = normalize_tiktok_photo_url(validate_url_security(url))
        warn = on_warning or (lambda _msg: None)
        if not options.include_videos and not (
            options.include_images and is_tiktok(safe_url)
        ):
            return

        cookie_paths: list[str | None] = list(self._candidate_cookie_paths(safe_url)) or [None]
        if is_tiktok(safe_url) and None not in cookie_paths:
            # Public TikTok creator pages do not require login cookies; keep
            # cookieless SlardarWAF as a final fallback if all saved cookies fail.
            cookie_paths.append(None)
        last_exc: Exception | None = None
        last_attempt_warnings: CookieAttemptWarnings | None = None
        for idx, cpath in enumerate(cookie_paths):
            if cancel_event.is_set():
                return
            emitted_any = False
            attempt_warnings = CookieAttemptWarnings(warn)
            try:
                with self._using_cookie_override(cpath):
                    for post in self._iter_posts_with_cookie(
                        safe_url,
                        url,
                        options,
                        cancel_event,
                        on_page,
                        attempt_warnings,
                        on_total,
                        cookie_file_override=cpath,
                    ):
                        if not emitted_any:
                            emitted_any = True
                            attempt_warnings.activate_live()
                        yield post
                fav_ctx = getattr(options, "_favorite_cache_ctx", None)
                if emitted_any or (
                    fav_ctx is not None and getattr(fav_ctx, "_enumerated_with_cache", False)
                ):
                    attempt_warnings.activate_live()
                    return
                last_attempt_warnings = attempt_warnings
                if idx + 1 >= len(cookie_paths):
                    attempt_warnings.flush()
                    return
            except UnsupportedSourceError:
                raise
            except (ExtractionError, DownloadError, ExtractorError) as exc:
                if emitted_any:
                    attempt_warnings.activate_live()
                    raise
                last_exc = exc
                last_attempt_warnings = attempt_warnings
                if idx + 1 < len(cookie_paths):
                    logger.info(
                        "yt-dlp cookie profile %d/%d failed for %s (%s); trying next profile.",
                        idx + 1,
                        len(cookie_paths),
                        safe_url,
                        exc,
                    )
                    continue
                attempt_warnings.flush()
                raise
        if last_attempt_warnings is not None:
            last_attempt_warnings.flush()
        if last_exc is not None:
            raise last_exc

    def _iter_posts_with_cookie(
        self,
        safe_url: str,
        raw_url: str,
        options: ScanOptions,
        cancel_event: threading.Event,
        on_page: PageCallback | None,
        warn: Callable[[str], None],
        on_total: TotalCallback | None,
        *,
        cookie_file_override: str | None = None,
    ) -> Iterator[Post]:
        collection = is_collection_url(safe_url)

        if is_tiktok(safe_url):
            story_match = _TIKTOK_STORIES_PATH.match(urlsplit(safe_url).path)
            if story_match:
                username = story_match.group(1)
                story_opts = self._base_opts() | {"noplaylist": True, "extract_flat": False}
                self._apply_auth(safe_url, story_opts, cookie_file_override=cookie_file_override)
                emitted_stories = 0
                for story_post in self._iter_tiktok_stories(
                    username,
                    source_url=safe_url,
                    ydl_opts=story_opts,
                    options=options,
                    cancel_event=cancel_event,
                    warn=warn,
                    seen_ids=set(),
                    best_effort=False,
                ):
                    emitted_stories += 1
                    yield story_post
                    if options.max_posts and emitted_stories >= options.max_posts:
                        break
                if emitted_stories == 0:
                    raise MediaUnavailableError(
                        f"TikTok user '@{username}' does not have any public stories.",
                        details={"url": safe_url, "site": "tiktok"},
                    )
                return

        if not collection:
            if on_total:
                on_total(1, None)
            opts = self._base_opts() | {"noplaylist": True, "extract_flat": False}
            self._apply_auth(safe_url, opts, cookie_file_override=cookie_file_override)
            try:
                info = self._extract_single_info(opts, safe_url)
            except (DownloadError, ExtractorError) as exc:
                if is_tiktok(safe_url) and options.include_images:
                    with self._using_cookie_override(cookie_file_override):
                        slideshow = self._tiktok_image_post(safe_url, safe_url, {}, warn)
                    if slideshow is not None:
                        if on_page:
                            on_page(1)
                        yield slideshow
                        return
                raise parse_yt_dlp_error(str(exc), safe_url) from exc
            if not info:
                raise MediaUnavailableError(f"Could not extract video metadata from: {raw_url}")
            if on_page:
                on_page(1)
            with self._using_cookie_override(cookie_file_override):
                post = self._post_from_info(info, safe_url, warn)
            if post is None or not post.media_items:
                raise MediaUnavailableError(
                    "TikTok returned no downloadable video or slide images for this post. "
                    "It may be region-restricted, deleted, or still processing."
                )
            yield post
            return

        if is_tiktok(safe_url):
            with self._using_cookie_override(cookie_file_override):
                handled, direct_stream = self._iter_tiktok_profile_direct(
                    safe_url,
                    options,
                    cancel_event,
                    on_page,
                    warn,
                    on_total,
                    cookie_file_override=cookie_file_override,
                )
            if handled:
                with self._using_cookie_override(cookie_file_override):
                    yield from direct_stream
                return

        limit = options.max_posts or SAFETY_MAX_POSTS
        fav_ctx = getattr(options, "_favorite_cache_ctx", None)
        warm_cache = bool(fav_ctx is not None and getattr(fav_ctx, "has_warm_cache", False))
        warm_probe = int(getattr(fav_ctx, "probe_limit", 35)) if fav_ctx is not None else 35
        probe_limit = min(limit, warm_probe) if warm_cache else limit
        enum_opts = self._base_opts() | {
            "extract_flat": "in_playlist",
            "playlistend": limit,
            "ignoreerrors": "only_download",
        }
        probe_enum_opts = (
            (enum_opts | {"playlistend": probe_limit}) if probe_limit < limit else enum_opts
        )
        hydrate_opts = self._base_opts() | {"noplaylist": True, "extract_flat": False}
        self._apply_auth(safe_url, enum_opts, cookie_file_override=cookie_file_override)
        self._apply_auth(safe_url, probe_enum_opts, cookie_file_override=cookie_file_override)
        self._apply_auth(safe_url, hydrate_opts, cookie_file_override=cookie_file_override)

        entries: list[dict[str, Any]] = []
        raw_enumerated_count = 0
        seen_entries: set[str] = set()
        failed_tabs: list[str] = []
        first_error: Exception | None = None
        tab_urls = collection_urls(safe_url)

        try:
            def _fetch_tab(
                enum_url: str, tab_opts: dict[str, Any] | None = None
            ) -> tuple[dict[str, Any] | None, Exception | None]:
                if cancel_event.is_set():
                    return None, None
                active_opts = tab_opts or probe_enum_opts
                try:
                    tab_info = self._enumerate_tab(active_opts, enum_url)
                    return tab_info, None
                except (DownloadError, ExtractorError) as exc:
                    if is_tiktok(enum_url):
                        try:
                            with yt_dlp.YoutubeDL(active_opts) as waf_ydl:
                                strip_stale_waf_cookies(waf_ydl, enum_url)
                                tab_info = self._resolve_tiktok_profile_via_waf(
                                    waf_ydl, enum_url
                                )
                            return tab_info, (None if tab_info else exc)
                        except ExtractionError:
                            raise
                        except (DownloadError, ExtractorError):
                            return None, exc
                    return None, exc

            if len(tab_urls) > 1 and not is_tiktok(safe_url) and not enum_opts.get("cookiefile"):
                with ThreadPoolExecutor(
                    max_workers=min(3, len(tab_urls)),
                    thread_name_prefix="xaku-tabs",
                ) as tab_pool:
                    tab_results = list(
                        tab_pool.map(lambda u: _fetch_tab(u, probe_enum_opts), tab_urls)
                    )
            else:
                tab_results = []
                for enum_url in tab_urls:
                    if cancel_event.is_set():
                        return
                    tab_results.append(_fetch_tab(enum_url, probe_enum_opts))

            for tab_index, (info, tab_exc) in enumerate(tab_results):
                if cancel_event.is_set():
                    return
                enum_url = tab_urls[tab_index]
                if tab_exc is not None:
                    failed_tabs.append(str(tab_exc))
                    if first_error is None:
                        first_error = tab_exc
                    continue
                if not info:
                    failed_tabs.append(f"No metadata returned for {enum_url}")
                    continue

                raw_tab_entries = [e for e in (info.get("entries") or []) if e]
                if (
                    warm_cache
                    and limit > probe_limit
                    and len(raw_tab_entries) >= probe_limit
                    and not any(
                        fav_ctx.is_settled(
                            e.get("id"), e.get("url"), e.get("webpage_url")
                        )
                        for e in raw_tab_entries
                    )
                ):
                    deep_info, deep_exc = _fetch_tab(enum_url, enum_opts)
                    if deep_exc is None and deep_info:
                        raw_tab_entries = [e for e in (deep_info.get("entries") or []) if e]

                if on_page:
                    on_page(tab_index + 1, len(tab_urls))
                for entry in raw_tab_entries:
                    key = str(
                        entry.get("id")
                        or entry.get("url")
                        or entry.get("webpage_url")
                        or ""
                    )
                    if key and key in seen_entries:
                        continue
                    if key:
                        seen_entries.add(key)
                    raw_enumerated_count += 1
                    if warm_cache:
                        entry_settled = fav_ctx.is_settled(
                            entry.get("id"), entry.get("url"), entry.get("webpage_url")
                        )
                        tripped = fav_ctx.record_section_keys(
                            f"ytdlp:{enum_url}",
                            (entry.get("id"), entry.get("url"), entry.get("webpage_url")),
                        )
                        if entry_settled:
                            if tripped:
                                break
                            continue
                    entries.append(entry)
                    if len(entries) >= limit:
                        break
                if len(entries) >= limit:
                    break

            if warm_cache and raw_enumerated_count > 0:
                setattr(fav_ctx, "_enumerated_with_cache", True)

            if not entries and raw_enumerated_count == 0:
                if first_error is not None:
                    err_text = str(first_error)
                    if is_tiktok(safe_url) and "secondary user id" in err_text.lower():
                        user = author_hint(safe_url) or safe_url
                        raise MediaUnavailableError(
                            f"TikTok did not expose public profile posts for '@{user}' "
                            "(embeds may be disabled, the account may be private, or profile "
                            "listing is restricted even with saved cookies). Try scanning a "
                            "direct video or slideshow URL from this creator instead.",
                            details={
                                "url": safe_url,
                                "site": "tiktok",
                                "reason": "tiktok_secuid_unavailable",
                            },
                        ) from first_error
                    raise parse_yt_dlp_error(err_text, safe_url) from first_error
                raise MediaUnavailableError(f"No posts found in collection: {raw_url}")

            if on_total and entries:
                on_total(min(limit, len(entries)), None)

            if failed_tabs:
                warn(
                    "Some collection tabs could not be enumerated: "
                    + " | ".join(message[:180] for message in failed_tabs[:3])
                )

            if entries:
                yield from self._hydrate_entries(
                    entries,
                    hydrate_opts,
                    limit,
                    cancel_event,
                    warn,
                    safe_url,
                    options,
                )

            if is_tiktok(safe_url) and not cancel_event.is_set() and len(entries) < limit:
                tt_user = author_hint(safe_url)
                if tt_user:
                    known_uid = next(
                        (
                            str(e.get("uploader_id"))
                            for e in entries
                            if isinstance(e, dict) and e.get("uploader_id")
                        ),
                        None,
                    )
                    known_sec_uid = next(
                        (
                            str(e.get("channel_id"))
                            for e in entries
                            if isinstance(e, dict)
                            and isinstance(e.get("channel_id"), str)
                            and str(e.get("channel_id")).startswith("MS4")
                        ),
                        None,
                    )
                    emitted_stories = 0
                    for story_post in self._iter_tiktok_stories(
                        tt_user,
                        source_url=safe_url,
                        ydl_opts=hydrate_opts,
                        options=options,
                        cancel_event=cancel_event,
                        warn=warn,
                        seen_ids=seen_entries,
                        known_author_id=known_uid,
                        known_sec_uid=known_sec_uid,
                        best_effort=True,
                    ):
                        yield story_post
                        emitted_stories += 1
                        if options.max_posts and (len(entries) + emitted_stories) >= limit:
                            break
        except (DownloadError, ExtractorError) as exc:
            raise parse_yt_dlp_error(str(exc), safe_url) from exc
        except ExtractionError:
            raise
