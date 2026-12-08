"""Shared provider contract for source detection and progressive discovery."""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urlsplit

from ..models.media import MediaItem, MediaType
from ..models.post import Post, ProviderCapabilities, ScanOptions
from ..models.url import ClassifiedUrl
from ..utils.stable_ids import stable_id, url_fingerprint

PageCallback = Callable[..., None]
WarningCallback = Callable[[str], None]
TotalCallback = Callable[..., None]


class StageProgressTracker:
    """Monotonic 0..99% progress tracker for multi-stage discovery pipelines.

    Remains inactive (leaving the UI in indeterminate marquee mode) until a
    stage discovers work items/pages or emits media, then advances monotonically.
    """

    def __init__(
        self,
        stages: list[tuple[str, float]],
        on_total: TotalCallback | None,
        *,
        options: ScanOptions | None = None,
    ) -> None:
        total_weight = sum(max(0.1, w) for _, w in stages) or 1.0
        self._ranges: dict[str, tuple[float, float]] = {}
        cursor = 0.0
        for name, weight in stages:
            span = (max(0.1, weight) / total_weight) * 99.0
            self._ranges[name] = (cursor, min(99.0, cursor + span))
            cursor += span
        self._on_total = on_total
        self._options = options
        self._activated = False
        self._max_percent = 0
        self._current_stage: str | None = None

    def activate(self) -> None:
        self._activated = True

    def enter(self, stage: str) -> None:
        self._current_stage = stage
        if self._activated and stage in self._ranges:
            start, _ = self._ranges[stage]
            self._emit(start, stage)

    def advance(self, stage: str, fraction: float, *, activate: bool = True) -> None:
        if activate:
            self._activated = True
        if not self._activated or stage not in self._ranges:
            return
        start, end = self._ranges[stage]
        frac = max(0.0, min(1.0, fraction))
        self._emit(start + (end - start) * frac, stage)

    def complete(self, stage: str) -> None:
        if not self._activated or stage not in self._ranges:
            return
        _, end = self._ranges[stage]
        self._emit(end, stage)

    def note_emitted(self, posts_emitted: int, media_count: int) -> None:
        self._activated = True
        limit_pct = 0.0
        if self._options is not None:
            if self._options.max_media and self._options.max_media > 0:
                limit_pct = max(limit_pct, (media_count / self._options.max_media) * 99.0)
            if self._options.max_posts and self._options.max_posts > 0:
                limit_pct = max(limit_pct, (posts_emitted / self._options.max_posts) * 99.0)
        base = float(self._max_percent)
        if self._current_stage and self._current_stage in self._ranges:
            base = max(base, self._ranges[self._current_stage][0])
        self._emit(max(base, limit_pct, 1.0), self._current_stage)

    def _emit(self, raw_pct: float, stage: str | None) -> None:
        if self._on_total is None or not self._activated:
            return
        pct = max(self._max_percent, min(99, int(round(raw_pct))))
        self._max_percent = pct
        try:
            self._on_total(percent=pct, stage=stage)
        except TypeError:
            pass

    def track(self, stage: str, items: Iterable[Any], state: Any) -> Iterator[Any]:
        """Yield ``items`` for ``stage`` while updating monotonic stage progress."""
        self.enter(stage)
        fav_ctx = (
            getattr(self._options, "_favorite_cache_ctx", None)
            if self._options is not None
            else None
        )
        allow_early_stop = (
            fav_ctx is not None
            and getattr(fav_ctx, "has_warm_cache", False)
            and stage not in ("stories", "highlights")
        )
        for item in items:
            self.note_emitted(state.posts_emitted, state.media_count)
            yield item
            if allow_early_stop and fav_ctx.record_section_post(stage, item):
                break
        self.complete(stage)


def decode_url_text(value: str | None) -> str | None:
    """Decode percent-encoded UTF-8 URL segments/handles into readable Unicode."""
    if not value or not isinstance(value, str):
        return value
    if "%" not in value:
        return value
    try:
        return unquote(value, encoding="utf-8", errors="replace")
    except Exception:
        return value


def host_of(url: str) -> str:
    """Return a lowercase hostname for a URL, or an empty string."""
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


_PLATFORM_RATE_KEYS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("facebook.com", "fb.com", "fb.watch"), "facebook"),
    (("instagram.com", "instagr.am"), "instagram"),
    (("x.com", "twitter.com"), "x"),
    (("tiktok.com",), "tiktok"),
    (("youtube.com", "youtu.be"), "youtube"),
)


def canonical_rate_limit_key(url: str) -> str:
    """Return one canonical platform lock key across subdomains (e.g. m./www.facebook.com)."""
    host = host_of(url)
    if not host:
        return "default"
    for domains, canonical in _PLATFORM_RATE_KEYS:
        if any(host == d or host.endswith(f".{d}") for d in domains):
            return canonical
    return host


def lookup_cookie_profiles(candidate_urls: tuple[str, ...] | list[str]) -> list[Any]:
    """Return all unique matching cookie profiles across candidate URLs/aliases."""
    try:
        from ..db import default_repository

        seen_urls: set[str] = set()
        seen_paths: set[str] = set()
        results: list[Any] = []
        for url in candidate_urls:
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            primary = default_repository.get_cookie_profile_for_domain(url)
            if primary is None:
                continue
            getter = getattr(default_repository, "get_cookie_profiles_for_domain", None)
            if callable(getter):
                matches = getter(url) or []
            else:
                matches = [primary]
            for profile in matches:
                path_val = getattr(profile, "cookie_file_path", None)
                if not path_val or path_val in seen_paths:
                    continue
                seen_paths.add(path_val)
                results.append(profile)
        return results
    except Exception:
        return []


def lookup_cookie_profile(candidate_urls: tuple[str, ...] | list[str]) -> Any | None:
    """Return the first matching cookie profile across candidate URLs/aliases."""
    try:
        from ..db import default_repository

        seen: set[str] = set()
        for url in candidate_urls:
            if not url or url in seen:
                continue
            seen.add(url)
            profile = default_repository.get_cookie_profile_for_domain(url)
            if profile and profile.cookie_file_path:
                return profile
    except Exception:
        return None
    return None


class CookieAttemptWarnings:
    """Buffer warnings for one cookie attempt until it emits media or all attempts fail."""

    def __init__(self, target: WarningCallback) -> None:
        self._target = target
        self._buffer: list[str] = []
        self._live = False

    def __call__(self, message: str) -> None:
        if self._live:
            self._target(message)
        elif message and message not in self._buffer:
            self._buffer.append(message)

    def activate_live(self) -> None:
        """Flush buffered warnings from this attempt and stream subsequent ones live."""
        if self._live:
            return
        self._live = True
        for msg in self._buffer:
            self._target(msg)
        self._buffer.clear()

    def flush(self) -> None:
        """Emit buffered warnings once without switching to live mode."""
        for msg in self._buffer:
            self._target(msg)
        self._buffer.clear()

    @property
    def buffered(self) -> list[str]:
        return list(self._buffer)


def media_identity(provider: str, provider_media_id: str | None, url: str) -> str:
    """Deterministic media row id from a provider identity or URL fingerprint."""
    return stable_id("media", provider, provider_media_id or url_fingerprint(url))


def make_media_item(
    *,
    provider: str,
    source_url: str,
    media_url: str,
    media_type: MediaType,
    post_id: str,
    title: str | None = None,
    author: str = "media",
    thumbnail_url: str | None = None,
    duration_seconds: float | None = None,
    width: int | None = None,
    height: int | None = None,
    filesize_bytes: int | None = None,
    extension: str | None = None,
    mime_type: str | None = None,
    format_info=None,
    provider_media_id: str | None = None,
    post_url: str | None = None,
    attachment_index: int = 0,
    metadata_extra: dict | None = None,
) -> MediaItem:
    """Build a fully-linked MediaItem with stable identity and post linkage."""
    identity = provider_media_id or url_fingerprint(media_url)
    return MediaItem(
        id=media_identity(provider, identity, media_url),
        source_url=source_url,
        media_type=media_type,
        title=title,
        author=author,
        thumbnail_url=thumbnail_url,
        original_url=media_url,
        duration_seconds=duration_seconds,
        width=width,
        height=height,
        filesize_bytes=filesize_bytes,
        available_formats=[format_info] if format_info else [],
        provider=provider,
        provider_media_id=identity,
        post_id=post_id,
        post_url=post_url,
        attachment_index=attachment_index,
        extension=extension,
        mime_type=mime_type,
        metadata_extra=metadata_extra or {},
    )


def extract_published_timestamp(raw: dict[str, Any] | None) -> float | None:
    """Return a UTC Unix epoch timestamp in seconds from common extractor metadata."""
    if not isinstance(raw, dict):
        return None

    for key in (
        "timestamp",
        "release_timestamp",
        "createTime",
        "created_utc",
        "creation_time",
        "created_time",
        "publish_time",
        "taken_at",
    ):
        val = raw.get(key)
        if isinstance(val, bool) or val is None:
            continue
        if isinstance(val, (int, float)):
            num = float(val)
            if num > 0:
                return num / 1000.0 if num > 1e12 else num
        elif isinstance(val, str) and val.strip():
            try:
                num = float(val.strip())
                if num > 0:
                    return num / 1000.0 if num > 1e12 else num
            except ValueError:
                pass

    for key in ("date", "created_at", "published_at"):
        val = raw.get(key)
        if isinstance(val, datetime):
            dt = val if val.tzinfo is not None else val.replace(tzinfo=UTC)
            return dt.timestamp()
        if isinstance(val, str) and val.strip():
            text = val.strip().replace("Z", "+00:00")
            try:
                dt = datetime.fromisoformat(text)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                return dt.timestamp()
            except ValueError:
                pass

    upload_date = raw.get("upload_date")
    if isinstance(upload_date, str) and len(upload_date) == 8 and upload_date.isdigit():
        try:
            dt = datetime.strptime(upload_date, "%Y%m%d").replace(tzinfo=UTC)
            return dt.timestamp()
        except ValueError:
            pass

    return None


def make_post(
    *,
    provider: str,
    source_url: str,
    post_key: str,
    author: str,
    title: str | None,
    media_items: list[MediaItem],
    post_url: str | None = None,
    provider_post_id: str | None = None,
    created_at: datetime | None = None,
    metadata_extra: dict | None = None,
) -> Post:
    """Build a post whose id is stable across scans."""
    post_id = stable_id("post", provider, post_key)
    seen_item_ids: set[str] = set()
    for idx, item in enumerate(media_items):
        item.post_id = post_id
        item.post_url = post_url
        if item.id in seen_item_ids:
            item.id = media_identity(
                provider,
                f"{item.provider_media_id or item.id}:{idx}",
                item.original_url,
            )
        seen_item_ids.add(item.id)
    return Post(
        id=post_id,
        provider=provider,
        provider_post_id=provider_post_id or post_key,
        source_url=source_url,
        post_url=post_url,
        author=author,
        title=title,
        post_type=Post.infer_type(media_items),
        media_items=media_items,
        created_at=created_at,
        metadata_extra=metadata_extra or {},
    )


class BaseProvider(ABC):
    """Interface implemented by every source provider."""

    name: str = "base"
    label: str = "Base"
    capabilities: ProviderCapabilities

    @classmethod
    @abstractmethod
    def match(cls, url: str) -> bool:
        """Return True when this provider should handle the URL."""

    @abstractmethod
    def classify(self, url: str) -> ClassifiedUrl:
        """Describe the source without performing a full discovery scan."""

    @abstractmethod
    def iter_posts(
        self,
        url: str,
        options: ScanOptions,
        cancel_event: threading.Event,
        on_page: PageCallback | None = None,
        on_warning: WarningCallback | None = None,
        on_total: TotalCallback | None = None,
    ) -> Iterator[Post]:
        """Yield posts progressively until exhaustion, a limit, or cancellation."""
