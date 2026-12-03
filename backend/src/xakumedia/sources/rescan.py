"""Incremental rescan service and differential media discovery for saved sources."""

import html
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

import httpx
from gallery_dl import extractor as gdl_extractor

from ..auth.headers import DEFAULT_USER_AGENT
from ..core.logging import get_logger
from ..db import default_repository
from ..db.connection import get_db_session
from ..db.repository import MediaRepository
from ..downloader.library import canonical_single_post_key, url_asset_tokens
from ..exceptions.base import (
    MediaUnavailableError,
    NetworkTimeoutError,
    UnsupportedSourceError,
)
from ..extractors.gallery import extract_gallery_info
from ..extractors.video import extract_video_info
from ..models.media import MediaItem
from ..models.post import ScanOptions
from ..models.source import IncrementalScanResult, RescanAllSummary, SavedSource
from ..models.url import ClassifiedUrl
from ..providers.base import canonical_rate_limit_key
from ..providers.registry import resolve_provider
from ..scanners.direct import classify_direct_url
from ..utils.security import validate_url_security
from .avatars import (
    cache_avatar_image,
    fetch_profile_avatar_url,
    get_cached_avatar_path,
    is_likely_video_cover_url,
)

logger = get_logger("sources.rescan")

_HOST_PLATFORM_LABELS = {
    "youtube.com": "Youtube",
    "youtu.be": "Youtube",
    "tiktok.com": "Tiktok",
    "instagram.com": "Instagram",
    "instagr.am": "Instagram",
    "facebook.com": "Facebook",
    "fb.com": "Facebook",
    "fb.watch": "Facebook",
    "x.com": "X",
    "twitter.com": "X",
}

_META_IMAGE_PATTERNS = (
    re.compile(
        r'<meta[^>]+(?:property|name)=["\']'
        r'(?:og:image(?::secure_url)?|twitter:image(?::src)?)["\']'
        r'[^>]+content=["\']([^"\']+)["\']',
        re.IGNORECASE,
    ),
    re.compile(
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']'
        r'(?:og:image(?::secure_url)?|twitter:image(?::src)?)["\']',
        re.IGNORECASE,
    ),
)


_BAD_AVATAR_PATH_RE = re.compile(
    r"/(?:avatar|posts|photos|videos|reels|likes|reposts)/?$",
    re.IGNORECASE,
)


def _is_usable_avatar_url(url: str | None) -> bool:
    """Return True when ``url`` is an actual image/media asset rather than a web page."""
    if not url or not isinstance(url, str):
        return False
    stripped = url.strip()
    if not stripped:
        return False
    if stripped.startswith(("media-loader://", "data:image/")):
        return True
    try:
        parts = urlsplit(stripped)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return False
    path = (parts.path or "").rstrip("/")
    if not path:
        return False
    if _BAD_AVATAR_PATH_RE.search(path) or re.match(r"^/@[^/]+$", path):
        return False
    host = (parts.hostname or "").lower()
    if host.endswith(
        ("tiktok.com", "instagram.com", "facebook.com", "fb.com", "x.com", "twitter.com")
    ):
        # Bare user/page routes on main site hosts are HTML pages, not CDN image assets.
        if not parts.query and "." not in path.rsplit("/", 1)[-1]:
            return False
    return not path.lower().endswith((".html", ".htm", ".php"))


def _clean_author(author: str | None, fallback: str | None = None) -> str | None:
    if isinstance(author, str):
        stripped = author.strip().lstrip("@")
        if stripped and stripped.lower() not in ("gallery", "unknown", "none", "user"):
            return stripped
    return fallback


def infer_source_identity(url: str) -> tuple[str | None, str | None]:
    """Infer ``(platform, author)`` from a source URL without network calls."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None, None

    host = (parts.hostname or "").lower()
    for prefix in ("www.", "m.", "mobile."):
        if host.startswith(prefix):
            host = host[len(prefix) :]

    platform: str | None = None
    for domain, label in _HOST_PLATFORM_LABELS.items():
        if host == domain or host.endswith(f".{domain}"):
            platform = label
            break
    if platform is None and host:
        platform = host.split(".", 1)[0].capitalize()

    segments = [seg for seg in parts.path.split("/") if seg]
    author: str | None = None
    if segments:
        first = segments[0]
        if first.startswith("@"):
            author = first.lstrip("@")
        elif first.lower() == "profile.php":
            from urllib.parse import parse_qs

            pid = (parse_qs(parts.query).get("id") or [""])[0].strip()
            author = pid or None
        elif first in ("channel", "c", "user") and len(segments) > 1:
            author = segments[1].lstrip("@")
        elif first.lower() not in (
            "watch",
            "playlist",
            "shorts",
            "reel",
            "reels",
            "p",
            "explore",
            "share",
            "photo",
            "video",
            "story.php",
            "profile.php",
        ):
            author = first.lstrip("@")
    return platform, author or None


def _lookup_cached_avatar(repo: MediaRepository, url: str, author: str | None) -> str | None:
    """Return a known profile avatar URL from local SQLite history when available."""
    try:
        is_tt = "tiktok.com" in (url or "").lower()
        with get_db_session(repo.db_path) as conn:
            # Prefer explicit creator avatar stored in metadata_extra over random post thumbs
            for where_clause, param_tuple in (
                ("(source_url = ? OR post_url = ?)", (url, url)),
                ("LOWER(author) = LOWER(?)", (author,)) if author else (None, None),
            ):
                if not where_clause or param_tuple is None:
                    continue
                av_rows = conn.execute(
                    f"""
                    SELECT json_extract(metadata_extra_json, '$.author_avatar') AS av
                    FROM media_items
                    WHERE {where_clause}
                      AND metadata_extra_json LIKE '%author_avatar%'
                    ORDER BY created_at DESC LIMIT 15
                    """,
                    param_tuple,
                ).fetchall()
                for row in av_rows:
                    av = row["av"]
                    if _is_usable_avatar_url(av) and (
                        not is_tt or not is_likely_video_cover_url(av)
                    ):
                        return str(av)

            rows = conn.execute(
                """
                SELECT thumbnail_url,
                       CASE WHEN media_type = 'image' THEN original_url ELSE NULL END AS img_url
                FROM media_items
                WHERE (source_url = ? OR post_url = ?)
                  AND (
                    (thumbnail_url IS NOT NULL AND thumbnail_url != '')
                    OR (
                      media_type = 'image'
                      AND original_url IS NOT NULL
                      AND original_url != ''
                    )
                  )
                ORDER BY created_at DESC LIMIT 25
                """,
                (url, url),
            ).fetchall()
            for row in rows:
                for candidate in (row["thumbnail_url"], row["img_url"]):
                    if _is_usable_avatar_url(candidate) and (
                        not is_tt or not is_likely_video_cover_url(candidate)
                    ):
                        return str(candidate)
            if author:
                rows = conn.execute(
                    """
                    SELECT thumbnail_url,
                           CASE WHEN media_type = 'image' THEN original_url ELSE NULL END AS img_url
                    FROM media_items
                    WHERE LOWER(author) = LOWER(?)
                      AND (
                        (thumbnail_url IS NOT NULL AND thumbnail_url != '')
                        OR (
                          media_type = 'image'
                          AND original_url IS NOT NULL
                          AND original_url != ''
                        )
                      )
                    ORDER BY created_at DESC LIMIT 25
                    """,
                    (author,),
                ).fetchall()
                for row in rows:
                    for candidate in (row["thumbnail_url"], row["img_url"]):
                        if _is_usable_avatar_url(candidate) and (
                            not is_tt or not is_likely_video_cover_url(candidate)
                        ):
                            return str(candidate)
    except Exception:
        pass
    return None


def _fetch_page_avatar(url: str) -> str | None:
    """Best-effort SSRF-safe fetch of og:image / profile avatar for a saved URL."""
    _ = (html, re, httpx, urljoin, DEFAULT_USER_AGENT, validate_url_security)
    return fetch_profile_avatar_url(url)


def enrich_source_metadata(
    source: SavedSource,
    repository: MediaRepository | None = None,
    *,
    fetch_remote: bool = True,
    preserve_thumbnail: bool = False,
) -> SavedSource:
    """Fill missing platform, author, canonical URL, and profile picture on a SavedSource."""
    from ..providers.platforms.facebook import canonicalize_facebook_source_url

    repo = repository or default_repository
    orig_url = source.url
    canonical_url, fb_author, fb_title = canonicalize_facebook_source_url(
        orig_url, fetch_remote=fetch_remote
    )
    if canonical_url and canonical_url != source.url:
        source.url = canonical_url
        if not source.platform:
            source.platform = "Facebook"

    inferred_platform, inferred_author = infer_source_identity(source.url)
    if not source.platform and inferred_platform:
        source.platform = inferred_platform

    cleaned_author = _clean_author(
        fb_author or (source.author if source.url == orig_url else None),
        inferred_author,
    )
    if cleaned_author:
        source.author = cleaned_author

    generic_titles = {
        orig_url.lower(),
        source.url.lower(),
        "",
        "facebook.com",
        "facebook",
        "tiktok.com",
        "instagram.com",
        "x.com",
    }
    raw_title = (source.title or "").strip()
    if raw_title.lower() in generic_titles or source.url != orig_url:
        if fb_title:
            source.title = fb_title
        elif source.author:
            source.title = (
                source.author
                if source.author.startswith("@") or source.author.isdigit()
                else f"@{source.author}"
            )

    is_tt = "tiktok.com" in (source.url or "").lower()
    if not _is_usable_avatar_url(source.thumbnail_url) or (
        not preserve_thumbnail
        and is_tt
        and is_likely_video_cover_url(source.thumbnail_url)
    ):
        source.thumbnail_url = None

    if not source.thumbnail_url:
        cached = _lookup_cached_avatar(repo, source.url, source.author)
        if cached:
            source.thumbnail_url = cached
        elif fetch_remote:
            remote = _fetch_page_avatar(source.url)
            if remote and _is_usable_avatar_url(remote):
                source.thumbnail_url = remote

    if fetch_remote and source.thumbnail_url:
        cached_path = cache_avatar_image(
            source.url, source.thumbnail_url, force_refresh=preserve_thumbnail
        )
        if cached_path:
            source.cached_avatar_path = cached_path
    elif not source.cached_avatar_path:
        source.cached_avatar_path = get_cached_avatar_path(source.url)
    return source


def refresh_source_avatar(
    source_or_id: str | SavedSource,
    repository: MediaRepository | None = None,
) -> SavedSource | None:
    """Force-refresh a saved source's avatar URL and update its local disk cache."""
    repo = repository or default_repository
    source = (
        source_or_id
        if isinstance(source_or_id, SavedSource)
        else repo.get_source(str(source_or_id))
    )
    if source is None:
        return None

    remote = _fetch_page_avatar(source.url)
    candidate = (
        remote
        if remote and _is_usable_avatar_url(remote)
        else _lookup_cached_avatar(repo, source.url, source.author)
    )
    if candidate and _is_usable_avatar_url(candidate):
        if candidate != source.thumbnail_url:
            source.thumbnail_url = candidate
            source = repo.save_source(source)
        cached_path = cache_avatar_image(source.url, candidate, force_refresh=True)
        if cached_path:
            source.cached_avatar_path = cached_path
    if not source.cached_avatar_path:
        source.cached_avatar_path = get_cached_avatar_path(source.url)
    return source


def _is_facebook_source_url(url: str | None) -> bool:
    if not url or not isinstance(url, str):
        return False
    lowered = url.lower()
    return "facebook.com/" in lowered or "fb.com/" in lowered or "fb.watch/" in lowered


def repair_saved_facebook_sources(
    repository: MediaRepository | None = None,
    *,
    fetch_remote: bool = False,
) -> int:
    """Canonicalize saved Facebook source URLs to root profile URLs and deduplicate rows."""
    from ..providers.platforms.facebook import canonicalize_facebook_source_url

    repo = repository or default_repository
    changed = 0
    for src in repo.list_saved_sources():
        if not _is_facebook_source_url(src.url):
            continue
        canonical_url, fb_author, fb_title = canonicalize_facebook_source_url(
            src.url, fetch_remote=fetch_remote
        )
        if not canonical_url or canonical_url == src.url:
            continue

        existing = repo.get_source_by_url(canonical_url)
        if existing is not None and existing.id != src.id:
            merged_tags = list(dict.fromkeys([*(existing.tags or []), *(src.tags or [])]))
            existing.tags = merged_tags
            if not _is_usable_avatar_url(existing.thumbnail_url) and _is_usable_avatar_url(
                src.thumbnail_url
            ):
                existing.thumbnail_url = src.thumbnail_url
            if fb_author and (not existing.author or existing.author.isdigit()):
                existing.author = _clean_author(fb_author, existing.author)
            if fb_title and (
                not existing.title
                or existing.title == existing.url
                or existing.title.startswith("http")
            ):
                existing.title = fb_title
            if src.last_scanned_at and (
                not existing.last_scanned_at or src.last_scanned_at > existing.last_scanned_at
            ):
                existing.last_scanned_at = src.last_scanned_at
            existing.last_item_count = max(
                int(existing.last_item_count or 0),
                int(src.last_item_count or 0),
            )
            enrich_source_metadata(existing, repository=repo, fetch_remote=False)
            repo.save_source(existing)
            repo.delete_saved_source(src.id)
            changed += 1
            continue

        orig_url = src.url
        src.url = canonical_url
        if not src.platform:
            src.platform = "Facebook"
        if fb_author:
            src.author = _clean_author(fb_author, src.author)
        if fb_title and (not src.title or src.title == orig_url or src.title.startswith("http")):
            src.title = fb_title
        enrich_source_metadata(src, repository=repo, fetch_remote=False)
        repo.save_source(src)
        changed += 1
    return changed


def scan_source_url(url: str) -> tuple[ClassifiedUrl | None, list[MediaItem]]:
    """Scan and extract media items from a URL via unified providers or fallbacks."""
    classified: ClassifiedUrl | None = None
    media_items: list[MediaItem] = []

    # 1. Unified provider registry (routes TikTok, YouTube, Instagram, Facebook, X, direct, etc.)
    try:
        provider = resolve_provider(url)
        classified = provider.classify(url)
        posts = list(
            provider.iter_posts(
                url,
                ScanOptions(max_posts=60, include_images=True, include_videos=True),
                threading.Event(),
            )
        )
        media_items = [item for post in posts for item in post.media_items]
        if media_items:
            return classified, media_items
    except UnsupportedSourceError:
        pass
    except Exception as exc:
        logger.warning(f"Provider rescan failed for {url}: {exc}")

    # 2. Probe for direct media URL fallback
    try:
        classified, direct_item = classify_direct_url(url)
        if direct_item is not None:
            media_items = [direct_item]
    except (UnsupportedSourceError, MediaUnavailableError, NetworkTimeoutError):
        pass

    # 3. Check legacy gallery-dl extractor (skip TikTok profiles handled by yt-dlp)
    if not media_items and "tiktok.com" not in url.lower():
        try:
            if gdl_extractor.find(url):
                classified, media_items = extract_gallery_info(url)
        except Exception:
            pass

    # 4. Check legacy single-video yt-dlp fallback
    if not media_items:
        try:
            classified, video_item = extract_video_info(url)
            if video_item is not None:
                media_items = [video_item]
        except Exception as exc:
            logger.warning(f"Video extraction failed for {url}: {exc}")

    return classified, media_items


def incremental_rescan_source(
    source_or_id: str | SavedSource,
    repository: MediaRepository | None = None,
) -> IncrementalScanResult:
    """Perform an incremental rescan of a saved source, distinguishing newly found items."""
    repo = repository or default_repository

    if isinstance(source_or_id, SavedSource):
        source = source_or_id
    else:
        found = repo.get_source(source_or_id)
        if not found:
            raise ValueError(f"Saved source not found: {source_or_id}")
        source = found

    logger.info(f"Starting incremental rescan for source '{source.title}' ({source.url})...")

    # Retrieve already known item URLs for this source
    known_urls = repo.get_known_item_urls_for_source(source.url)
    classified, discovered_items = scan_source_url(source.url)

    from ..downloader.library import annotate_items

    annotate_items(discovered_items)

    now = datetime.now(UTC).isoformat()
    new_items: list[MediaItem] = []
    existing_items: list[MediaItem] = []

    known_tokens: set[str] = set()
    known_post_keys: set[str] = set()
    for known in known_urls:
        known_tokens.update(url_asset_tokens(known))
        pk = canonical_single_post_key(known)
        if pk:
            known_post_keys.add(pk)

    source_root = source.url.rstrip("/")
    for item in discovered_items:
        item_source = (item.source_url or "").rstrip("/")
        item_post = (item.post_url or "").rstrip("/")
        item_tokens = url_asset_tokens(item.original_url)
        item_pk = canonical_single_post_key(item.post_url)
        is_known = (
            item.original_url in known_urls
            or (bool(item_source) and item_source != source_root and item.source_url in known_urls)
            or (bool(item_post) and item_post != source_root and item.post_url in known_urls)
            or bool(item_tokens & known_tokens)
            or (item_pk is not None and item_pk in known_post_keys)
            or item.library_status in ("downloaded", "skipped")
        )
        if is_known:
            existing_items.append(item)
        else:
            new_items.append(item)

    # Persist scan history event
    if classified and discovered_items:
        try:
            repo.save_scan_result(classified, discovered_items)
        except Exception as exc:
            logger.warning(f"Could not persist scan history during rescan: {exc}")

    # Update source statistics and refresh creator avatar / metadata.
    author_avatar = next(
        (
            str(item.metadata_extra.get("author_avatar"))
            for item in discovered_items
            if isinstance(item.metadata_extra, dict)
            and _is_usable_avatar_url(item.metadata_extra.get("author_avatar"))
        ),
        None,
    )
    first_thumb = next(
        (
            item.thumbnail_url
            for item in discovered_items
            if _is_usable_avatar_url(item.thumbnail_url)
        ),
        None,
    )
    is_tt_source = "tiktok.com" in (source.url or "").lower()
    keep_chosen_tt_cover = bool(
        is_tt_source
        and _is_usable_avatar_url(source.thumbnail_url)
        and is_likely_video_cover_url(source.thumbnail_url)
        and get_cached_avatar_path(
            source.url,
            expected_remote_url=source.thumbnail_url,
            strict_remote=True,
        )
    )
    fresh_avatar = (
        None
        if keep_chosen_tt_cover
        else (author_avatar or _fetch_page_avatar(source.url))
    )
    if not fresh_avatar and not is_tt_source and not _is_usable_avatar_url(source.thumbnail_url):
        fresh_avatar = first_thumb
    first_author = next(
        (item.author for item in discovered_items if item.author and item.author != "media"),
        None,
    )
    changed_source = False
    if (
        fresh_avatar
        and _is_usable_avatar_url(fresh_avatar)
        and fresh_avatar != source.thumbnail_url
    ):
        source.thumbnail_url = fresh_avatar
        changed_source = True
    if not source.author and first_author:
        source.author = first_author
        changed_source = True
    if not source.platform and classified and classified.platform:
        source.platform = classified.platform
        changed_source = True
    if changed_source:
        try:
            repo.save_source(source)
        except Exception:
            pass

    cached_avatar_path: str | None = None
    if source.thumbnail_url:
        cached_avatar_path = cache_avatar_image(
            source.url,
            source.thumbnail_url,
            force_refresh=changed_source,
        )

    repo.update_source_scan_stats(source.id, len(discovered_items), now)
    updated_source = repo.get_source(source.id) or source
    updated_source.cached_avatar_path = cached_avatar_path or get_cached_avatar_path(
        updated_source.url
    )

    logger.info(
        f"Incremental rescan complete for '{source.title}': "
        f"{len(discovered_items)} total found, {len(new_items)} new items."
    )

    return IncrementalScanResult(
        source=updated_source,
        total_found=len(discovered_items),
        new_items=new_items,
        existing_items=existing_items,
        new_item_count=len(new_items),
        scanned_at=now,
    )


def rescan_all_sources(
    repository: MediaRepository | None = None,
    tag: str | None = None,
    max_workers: int = 3,
) -> RescanAllSummary:
    """Perform bounded parallel incremental rescans while serializing same-host requests."""
    repo = repository or default_repository
    sources = repo.list_saved_sources(tag=tag)

    summary = RescanAllSummary(sources_checked=len(sources))
    if not sources:
        return summary

    if len(sources) == 1 or max_workers <= 1:
        for src in sources:
            try:
                res = incremental_rescan_source(src, repository=repo)
                summary.results.append(res)
                summary.total_items_found += res.total_found
                summary.total_new_items += res.new_item_count
            except Exception as exc:
                logger.error(f"Error rescanning source {src.id} ({src.url}): {exc}")
                summary.errors[src.id] = str(exc)
        return summary

    host_locks: dict[str, threading.Lock] = {}
    host_locks_guard = threading.Lock()
    last_finished: dict[str, float] = {}

    def _run_source(src: SavedSource):
        key = canonical_rate_limit_key(src.url)
        with host_locks_guard:
            lock = host_locks.setdefault(key, threading.Lock())
        with lock:
            if key in ("facebook", "instagram", "x"):
                with host_locks_guard:
                    prev_ts = last_finished.get(key)
                if prev_ts is not None:
                    elapsed = time.monotonic() - prev_ts
                    if elapsed < 2.5:
                        time.sleep(2.5 - elapsed)
            try:
                return incremental_rescan_source(src, repository=repo)
            finally:
                with host_locks_guard:
                    last_finished[key] = time.monotonic()

    worker_count = max(1, min(max_workers, len(sources)))
    results_by_index: dict[int, IncrementalScanResult] = {}
    with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="xaku-rescan") as pool:
        future_map = {pool.submit(_run_source, src): (idx, src) for idx, src in enumerate(sources)}
        for future in as_completed(future_map):
            idx, src = future_map[future]
            try:
                res = future.result()
                results_by_index[idx] = res
                summary.total_items_found += res.total_found
                summary.total_new_items += res.new_item_count
            except Exception as exc:
                logger.error(f"Error rescanning source {src.id} ({src.url}): {exc}")
                summary.errors[src.id] = str(exc)

    for idx in sorted(results_by_index):
        summary.results.append(results_by_index[idx])
    return summary
