"""SQLite-backed Favorites scan cache & incremental early-stop helpers.

Only activated when ``ScanOptions.use_favorite_cache`` is True (Favorites
Auto Rescan). Default ``Scan Media`` scans ignore this module completely and
always crawl from the beginning.

Cache semantics (Option B + Option A):
- First Favorite scan of an uncached source (``initialized=False``) runs a full
  scan to build the baseline.
- Only posts whose items are completely ``downloaded`` or ``skipped`` are marked
  ``state='settled'`` and used for consecutive early-stop pagination.
- Posts with unhandled items (neither downloaded nor skipped) are stored with
  ``state='pending'`` so repeat Favorite scans continue surfacing them until the
  user downloads or skips them, even if newer settled posts sit above them.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

from ..downloader.library import canonical_single_post_key
from ..models.post import Post

FAVORITE_EARLY_STOP_CONSECUTIVE = 6
INITIAL_WARM_TAB_PROBE = 35
EPHEMERAL_STORY_TTL = timedelta(hours=26)

_HOST_ALIASES = {
    "fb.com": "facebook.com",
    "m.facebook.com": "facebook.com",
    "mbasic.facebook.com": "facebook.com",
    "web.facebook.com": "facebook.com",
    "twitter.com": "x.com",
    "mobile.twitter.com": "x.com",
    "instagr.am": "instagram.com",
}


def canonical_source_cache_key(url: str) -> str:
    """Normalize a saved source URL into a stable cache key."""
    raw = (url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"https://{raw}"
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw.lower().rstrip("/")

    host = (parts.hostname or "").lower()
    for prefix in ("www.", "m.", "mobile."):
        if host.startswith(prefix):
            host = host[len(prefix) :]
    host = _HOST_ALIASES.get(host, host)

    path = (parts.path or "").rstrip("/")
    query_items = parse_qs(parts.query, keep_blank_values=False)
    kept_query: dict[str, list[str]] = {}
    if host == "facebook.com" and path.lower() == "/profile.php":
        if "id" in query_items:
            kept_query["id"] = query_items["id"][:1]
    elif host == "youtube.com" and path.lower() == "/playlist":
        if "list" in query_items:
            kept_query["list"] = query_items["list"][:1]
    elif query_items:
        for k in sorted(query_items):
            if k.lower() in {"v", "id", "list"}:
                kept_query[k] = query_items[k][:1]

    query_str = urlencode(kept_query, doseq=True) if kept_query else ""
    base = f"https://{host}{path}"
    return f"{base}?{query_str}" if query_str else base


_NAMESPACE_PREFIXES = frozenset(
    {
        "tt:post",
        "yt:video",
        "fb:video",
        "fb:photo",
        "ig:post",
        "x:status",
    }
)


def _expand_key_variants(raw_key: str | None) -> list[str]:
    if not raw_key or not isinstance(raw_key, str):
        return []
    val = raw_key.strip()
    if not val:
        return []
    variants = [val]
    # Include base before short numeric attachment slot suffix (:0, :1, ...),
    # never stripping the post ID itself from a canonical namespace key.
    if ":" in val:
        prefix, suffix = val.rsplit(":", 1)
        if (
            suffix.isdigit()
            and len(suffix) <= 3
            and prefix
            and prefix.lower() not in _NAMESPACE_PREFIXES
        ):
            variants.append(prefix)
    # Include trailing post id after namespace prefix (e.g. tt:post:700002 -> 700002)
    tail = val.rsplit(":", 1)[-1]
    if tail and tail != val and len(tail) >= 5:
        variants.append(tail)
    return variants


def extract_post_cache_keys(post: Post) -> tuple[str, list[str]]:
    """Return ``(primary_key, all_alias_keys)`` for matching a Post cleanly."""
    candidates: list[str] = []
    seen: set[str] = set()

    def _add(val: str | None) -> None:
        for variant in _expand_key_variants(val):
            if variant not in seen:
                seen.add(variant)
                candidates.append(variant)

    _add(post.provider_post_id)
    _add(canonical_single_post_key(post.post_url))
    _add(post.id)
    for item in post.media_items:
        _add(item.provider_media_id)
        _add(canonical_single_post_key(item.post_url))
        _add(item.id)

    primary = candidates[0] if candidates else post.id
    return primary, candidates


def extract_section_for_post(post: Post) -> str:
    """Best-effort section tag for cache bookkeeping."""
    extra = post.metadata_extra or {}
    if extra.get("story_id") or "/stories/" in (post.post_url or "").lower():
        if extra.get("highlight_id"):
            return "highlights"
        return "stories"
    if "/reel" in (post.post_url or "").lower():
        return "reels"
    return str(post.post_type or "").lower()


def is_ephemeral_story_post(post: Post) -> bool:
    """True for 24-hour live stories (excluding permanent highlights)."""
    extra = post.metadata_extra or {}
    if extra.get("highlight_id") or extra.get("is_highlight"):
        return False
    if extra.get("story_id"):
        return True
    lowered = (post.post_url or "").lower()
    return "/stories/" in lowered


def is_ephemeral_story_expired(
    post: Post,
    first_seen_at: str | None,
    *,
    now: datetime | None = None,
) -> bool:
    """Return True if a cached 24h story has lived past its expiration window."""
    if not is_ephemeral_story_post(post) or not first_seen_at:
        return False
    ref_now = now or datetime.now(UTC)
    try:
        parsed = datetime.fromisoformat(first_seen_at.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return (ref_now - parsed) > EPHEMERAL_STORY_TTL
    except ValueError:
        return False


def is_post_settled_in_library(post: Post) -> bool:
    """True when every item in the post is already downloaded or skipped."""
    if not post.media_items:
        return False
    return all(
        getattr(item, "library_status", None) in ("downloaded", "skipped")
        for item in post.media_items
    )


@dataclass
class FavoriteEarlyStopContext:
    """Runtime early-stop tracker bound to one Favorite scan job."""

    source_key: str
    initialized: bool = False
    probe_limit: int = INITIAL_WARM_TAB_PROBE
    settled_keys: set[str] = field(default_factory=set)
    pending_entries: dict[str, tuple[Post, str | None]] = field(default_factory=dict)
    _consecutive: dict[str, int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def has_warm_cache(self) -> bool:
        return bool(self.initialized and self.settled_keys)

    def _matches_settled_locked(self, keys: Iterable[str | None]) -> bool:
        for raw in keys:
            for candidate in _expand_key_variants(raw):
                if candidate in self.settled_keys:
                    return True
            if raw and isinstance(raw, str):
                canon = canonical_single_post_key(raw)
                if canon and canon in self.settled_keys:
                    return True
        return False

    def is_settled(self, *keys: str | None) -> bool:
        with self._lock:
            return self._matches_settled_locked(keys)

    def is_post_settled(self, post: Post) -> bool:
        _, aliases = extract_post_cache_keys(post)
        with self._lock:
            return self._matches_settled_locked(aliases)

    def record_section_keys(
        self,
        section: str,
        keys: Iterable[str | None],
        *,
        threshold: int = FAVORITE_EARLY_STOP_CONSECUTIVE,
    ) -> bool:
        """Record a post/entry in ``section`` and return True once early-stop trips."""
        if not self.has_warm_cache:
            return False
        with self._lock:
            if self._matches_settled_locked(keys):
                count = self._consecutive.get(section, 0) + 1
                self._consecutive[section] = count
                return count >= max(1, threshold)
            self._consecutive[section] = 0
            return False

    def record_section_post(
        self,
        section: str,
        post: Post,
        *,
        threshold: int = FAVORITE_EARLY_STOP_CONSECUTIVE,
    ) -> bool:
        if not self.has_warm_cache:
            return False
        _, aliases = extract_post_cache_keys(post)
        return self.record_section_keys(section, aliases, threshold=threshold)

    def reset_section(self, section: str) -> None:
        with self._lock:
            self._consecutive.pop(section, None)
