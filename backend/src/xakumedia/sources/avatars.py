"""Persistent local disk cache and header-aware fetcher for saved source avatars."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from ..auth.cookies import get_cookies_dict_from_file
from ..auth.headers import DEFAULT_USER_AGENT, build_request_headers_for_url
from ..core.config import default_config
from ..core.logging import get_logger
from ..db import default_repository
from ..utils.security import validate_url_security

logger = get_logger("sources.avatars")

_ALLOWED_AVATAR_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif")
_CONTENT_TYPE_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
}
_MAX_AVATAR_BYTES = 10 * 1024 * 1024
_AVATAR_LOCK = threading.Lock()
_IN_FLIGHT_REFRESHES: set[str] = set()

_TIKTOK_AVATAR_JSON_RE = re.compile(
    r'"(?:avatarLarger|avatarMedium|avatarThumb)"\s*:\s*"([^"]+)"'
)
_META_OG_IMAGE_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\'](?:og:image(?::secure_url)?|twitter:image(?::src)?)["\']'
    r'[^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)


def avatar_cache_key(source_url: str) -> str:
    """Return a stable filesystem-safe hash for a saved source URL."""
    canonical = source_url.strip().rstrip("/").lower()
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _avatar_dir(cache_dir: Path | None = None) -> Path:
    base = cache_dir if cache_dir is not None else (default_config.cache_dir / "avatars")
    return base


def get_cached_avatar_path(
    source_url: str,
    *,
    expected_remote_url: str | None = None,
    strict_remote: bool = False,
    cache_dir: Path | None = None,
) -> str | None:
    """Return local cached avatar file path if present and non-empty on disk."""
    key = avatar_cache_key(source_url)
    folder = _avatar_dir(cache_dir)
    if not folder.is_dir():
        return None

    meta_path = folder / f"{key}.json"
    if strict_remote and expected_remote_url:
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("remote_url") != expected_remote_url:
                return None
        except Exception:
            return None

    for ext in _ALLOWED_AVATAR_EXTS:
        candidate = folder / f"{key}{ext}"
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return str(candidate)
        except OSError:
            continue
    return None


def _detect_image_extension(content_type: str, image_url: str, body: bytes) -> str | None:
    ctype = content_type.split(";", 1)[0].strip().lower()
    if ctype in _CONTENT_TYPE_EXT:
        return _CONTENT_TYPE_EXT[ctype]
    if body.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if body.startswith(b"GIF87a") or body.startswith(b"GIF89a"):
        return ".gif"
    if len(body) >= 12 and body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return ".webp"
    if ctype.startswith("image/"):
        path_ext = Path(urlsplit(image_url).path).suffix.lower()
        if path_ext in _ALLOWED_AVATAR_EXTS:
            return path_ext
        return ".jpg"
    return None


def _request_headers_and_cookies(
    target_url: str,
    referer_url: str | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    headers = build_request_headers_for_url(target_url)
    if referer_url and "Referer" not in headers:
        try:
            parts = urlsplit(referer_url)
            if parts.scheme in ("http", "https") and parts.netloc:
                headers["Referer"] = f"{parts.scheme}://{parts.netloc}/"
        except Exception:
            pass
    cookies: dict[str, str] = {}
    for candidate_url in (referer_url, target_url):
        if not candidate_url:
            continue
        try:
            profile = default_repository.get_cookie_profile_for_domain(candidate_url)
            if profile and profile.cookie_file_path:
                cookies.update(get_cookies_dict_from_file(profile.cookie_file_path))
        except Exception:
            pass
    return headers, cookies


def extract_tiktok_profile_avatar_from_html(
    html_text: str,
    base_url: str = "https://www.tiktok.com/",
) -> str | None:
    """Extract the highest-resolution TikTok profile avatar URL from HTML/JSON payload."""
    if not html_text:
        return None
    for match in _TIKTOK_AVATAR_JSON_RE.finditer(html_text):
        raw = match.group(1)
        try:
            decoded = json.loads(f'"{raw}"')
        except Exception:
            decoded = raw.replace("\\u002F", "/").replace("\\/", "/")
        decoded = html.unescape(decoded.strip())
        if decoded.startswith(("http://", "https://")):
            return decoded

    m_og = _META_OG_IMAGE_RE.search(html_text[:180_000])
    if m_og:
        candidate = html.unescape(m_og.group(1).strip())
        if candidate:
            return urljoin(base_url, candidate)
    return None


def cache_avatar_image(
    source_url: str,
    image_url: str | None,
    *,
    force_refresh: bool = False,
    cache_dir: Path | None = None,
) -> str | None:
    """Download and cache an avatar image locally; never raises on failure."""
    if not source_url or not image_url or not isinstance(image_url, str):
        return get_cached_avatar_path(source_url, cache_dir=cache_dir)

    stripped = image_url.strip()
    if not stripped.startswith(("http://", "https://")):
        return get_cached_avatar_path(source_url, cache_dir=cache_dir)

    if not force_refresh:
        existing = get_cached_avatar_path(
            source_url,
            expected_remote_url=stripped,
            strict_remote=True,
            cache_dir=cache_dir,
        )
        if existing:
            return existing

    try:
        safe_img_url = validate_url_security(stripped)
    except Exception:
        return get_cached_avatar_path(source_url, cache_dir=cache_dir)

    key = avatar_cache_key(source_url)
    folder = _avatar_dir(cache_dir)
    folder.mkdir(parents=True, exist_ok=True)
    headers, cookies = _request_headers_and_cookies(safe_img_url, referer_url=source_url)

    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=6.0,
            headers=headers,
            cookies=cookies,
        ) as client:
            resp = client.get(safe_img_url)
            if resp.status_code >= 400:
                return get_cached_avatar_path(source_url, cache_dir=cache_dir)
            body = resp.content
            if not body or len(body) > _MAX_AVATAR_BYTES:
                return get_cached_avatar_path(source_url, cache_dir=cache_dir)
            ctype = resp.headers.get("content-type") or ""
            ext = _detect_image_extension(ctype, safe_img_url, body)
            if not ext:
                return get_cached_avatar_path(source_url, cache_dir=cache_dir)

            with _AVATAR_LOCK:
                target = folder / f"{key}{ext}"
                temp = folder / f"{key}.{threading.get_ident()}.tmp"
                temp.write_bytes(body)
                os.replace(temp, target)
                for other_ext in _ALLOWED_AVATAR_EXTS:
                    if other_ext != ext:
                        (folder / f"{key}{other_ext}").unlink(missing_ok=True)
                meta_path = folder / f"{key}.json"
                meta_tmp = folder / f"{key}.json.{threading.get_ident()}.tmp"
                meta_tmp.write_text(
                    json.dumps(
                        {"remote_url": stripped, "source_url": source_url},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                os.replace(meta_tmp, meta_path)
                return str(target)
    except Exception as exc:
        logger.debug(f"Avatar cache download skipped for {source_url}: {exc}")
        return get_cached_avatar_path(source_url, cache_dir=cache_dir)


def prefetch_missing_avatars_async(sources: list[Any], *, max_count: int = 12) -> None:
    """Warm local avatar cache for uncached sources in one background daemon thread."""
    pending: list[tuple[str, str]] = []
    with _AVATAR_LOCK:
        for src in sources:
            url = getattr(src, "url", None)
            thumb = getattr(src, "thumbnail_url", None)
            if not url or not thumb or getattr(src, "cached_avatar_path", None):
                continue
            key = avatar_cache_key(url)
            if key in _IN_FLIGHT_REFRESHES:
                continue
            _IN_FLIGHT_REFRESHES.add(key)
            pending.append((url, thumb))
            if len(pending) >= max_count:
                break

    if not pending:
        return

    def _worker() -> None:
        try:
            for url, thumb in pending:
                cache_avatar_image(url, thumb, force_refresh=False)
        finally:
            with _AVATAR_LOCK:
                for url, _ in pending:
                    _IN_FLIGHT_REFRESHES.discard(avatar_cache_key(url))

    threading.Thread(
        target=_worker, name="xaku-avatar-prefetch", daemon=True
    ).start()


def fetch_profile_avatar_url(url: str) -> str | None:
    """Fetch an SSRF-validated profile page and extract its avatar/og:image URL."""
    try:
        safe_url = validate_url_security(url)
    except Exception:
        return None

    is_tiktok_url = "tiktok.com" in (urlsplit(safe_url).hostname or "").lower()
    headers, cookies = _request_headers_and_cookies(safe_url)
    headers.setdefault("Accept", "text/html,application/xhtml+xml")

    if is_tiktok_url:
        try:
            from curl_cffi import requests as cffi_requests  # type: ignore[import-untyped]

            resp = cffi_requests.get(
                safe_url,
                headers=headers,
                cookies=cookies or None,
                impersonate="chrome",
                timeout=6,
                allow_redirects=True,
            )
            if getattr(resp, "status_code", 500) < 400 and getattr(resp, "text", ""):
                hit = extract_tiktok_profile_avatar_from_html(resp.text, safe_url)
                if hit:
                    return hit
        except Exception:
            pass

    try:
        with httpx.Client(
            follow_redirects=True,
            timeout=5.0,
            headers={**headers, "User-Agent": DEFAULT_USER_AGENT},
            cookies=cookies,
        ) as client:
            resp = client.get(safe_url)
            if resp.status_code >= 400:
                return None
            ctype = (resp.headers.get("content-type") or "").lower()
            if "text/html" not in ctype and "application/xhtml" not in ctype:
                return None
            if is_tiktok_url:
                hit = extract_tiktok_profile_avatar_from_html(resp.text, str(resp.url))
                if hit:
                    return hit
            m_og = _META_OG_IMAGE_RE.search(resp.text[:180_000])
            if m_og:
                candidate = html.unescape(m_og.group(1).strip())
                if candidate:
                    return urljoin(str(resp.url), candidate)
    except Exception:
        return None
    return None
