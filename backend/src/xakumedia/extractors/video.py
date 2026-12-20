"""Video metadata extraction and format normalization using yt-dlp."""

from typing import Any
from urllib.parse import urlsplit

import yt_dlp
from yt_dlp.utils import DownloadError, ExtractorError

from ..core.config import default_config
from ..core.logging import get_logger
from ..exceptions.base import (
    DRMProtectedError,
    ExtractionError,
    MediaUnavailableError,
    PrivateMediaError,
    RateLimitError,
    UnsupportedSourceError,
)
from ..models.media import MediaFormatInfo, MediaItem, MediaType
from ..models.url import ClassifiedUrl, UrlCategory
from ..utils.security import validate_url_security

logger = get_logger("extractors.video")


def parse_yt_dlp_error(error_message: str, url: str) -> ExtractionError:
    """Map yt-dlp error text to specific domain exceptions."""
    lower_msg = error_message.lower()

    if any(k in lower_msg for k in ("private video", "sign in", "members-only", "login required")):
        return PrivateMediaError(
            f"Video is private or requires authentication: {error_message}",
            details={"url": url},
        )
    if any(k in lower_msg for k in ("unavailable", "removed", "not exist", "not found", "404")):
        return MediaUnavailableError(
            f"Video is unavailable or was removed: {error_message}",
            details={"url": url},
        )
    if any(k in lower_msg for k in ("429", "too many requests", "rate limit")):
        return RateLimitError(
            f"Rate limited by video platform: {error_message}",
            details={"url": url},
        )
    if any(k in lower_msg for k in ("drm", "protected")):
        return DRMProtectedError(
            f"Video is protected by DRM: {error_message}",
            details={"url": url},
        )
    if any(
        k in lower_msg for k in ("unsupported url", "no suitable extractor", "is not a valid url")
    ):
        return UnsupportedSourceError(
            f"No video extractor supports this URL: {url}",
            details={"url": url},
        )

    return ExtractionError(f"Extraction failed: {error_message}", details={"url": url})


def strip_stale_waf_cookies(ydl: Any, target_url: str | None = None) -> None:
    """Drop short-lived browser WAF tokens from the in-memory jar before requests.

    Browser cookie exports include ephemeral tokens like ``_waftokenid`` that
    bind to the exporting browser state; sending stale ones causes HTTP 403
    rejections from TikTok instead of letting yt-dlp solve a fresh challenge.
    """
    cookiejar = getattr(ydl, "cookiejar", None)
    if cookiejar is None:
        return
    if target_url:
        host = (urlsplit(target_url).hostname or "").lower()
        if host and "tiktok.com" not in host:
            return
    try:
        stale = [
            (c.domain, c.path, c.name)
            for c in list(cookiejar)
            if c.name
            and (
                c.name in {"_waftokenid", "_wafchallengeid", "waforiginalreid"}
                or ("tiktok.com" in (c.domain or "").lower() and "waf" in c.name.lower())
            )
        ]
        for domain, path, name in stale:
            try:
                cookiejar.clear(domain=domain, path=path, name=name)
            except Exception:
                pass
    except Exception:
        pass


def normalize_formats(
    raw_formats: list[dict[str, Any]],
    default_headers: dict[str, str] | None = None,
) -> list[MediaFormatInfo]:
    """Parse and normalize raw yt-dlp format dictionaries into MediaFormatInfo models.

    ``default_headers`` carries the extractor-level ``http_headers`` that yt-dlp
    attaches to the post (Referer, User-Agent, cookies-dependent headers). Some
    CDNs reject the stream without them even when the URL is still valid.
    """
    normalized: list[tuple[MediaFormatInfo, float]] = []
    base_headers = {
        str(key): str(value)
        for key, value in (default_headers or {}).items()
        if value is not None
    }

    has_direct_http_stream = any(
        f.get("vcodec") != "none"
        and str(f.get("protocol") or "").lower() in ("http", "https")
        and str(f.get("ext") or "").lower() != "mhtml"
        and "storyboard" not in str(f.get("format_note") or "").lower()
        and "/hls_playlist/" not in str(f.get("url") or "").lower()
        and not str(f.get("url") or "").lower().split("?", 1)[0].endswith(".m3u8")
        for f in raw_formats
    )

    for f in raw_formats:
        raw_vcodec = f.get("vcodec")
        raw_acodec = f.get("acodec")
        protocol = str(f.get("protocol") or "").lower()
        container = f.get("ext")
        container_low = str(container or "").lower()
        format_id = str(f.get("format_id") or "unknown")
        format_note = str(f.get("format_note") or "").lower()

        # Skip storyboards, mhtml, and explicit non-media streams.
        # Note: yt-dlp uses vcodec=None / acodec=None (not "none") for
        # progressive streams where codec metadata is omitted (e.g. Pornhub).
        if raw_vcodec == "none" and raw_acodec == "none":
            continue
        if (
            "storyboard" in format_note
            or "storyboard" in format_id.lower()
            or container_low == "mhtml"
            or protocol == "mhtml"
        ):
            continue
        fmt_url = str(f.get("url") or "").lower()
        if has_direct_http_stream and (
            protocol in ("m3u8", "m3u8_native")
            or "/hls_playlist/" in fmt_url
            or fmt_url.split("?", 1)[0].endswith(".m3u8")
        ):
            # HLS playlist URLs cannot be fetched via plain HTTP GET or played
            # in standard <video> tags when direct progressive/DASH streams exist.
            continue

        height = f.get("height")
        width = f.get("width")
        fps = float(f["fps"]) if f.get("fps") else None
        filesize = f.get("filesize") or f.get("filesize_approx")
        tbr = float(f.get("tbr") or f.get("vbr") or 0.0)

        # Unknown codecs (None) on progressive HTTP(S) formats are muxed streams;
        # only explicit vcodec != "none" paired with acodec == "none" needs merge.
        is_video = raw_vcodec != "none"
        has_audio = raw_acodec != "none"
        requires_merge = is_video and not has_audio

        vcodec = raw_vcodec if raw_vcodec not in (None, "none") else None
        acodec = raw_acodec if raw_acodec not in (None, "none") else None

        tier = min(width, height) if (width and height) else height
        resolution_str = f"{tier}p" if tier else (f.get("resolution") or None)

        format_headers = {
            **base_headers,
            **{
                str(key): str(value)
                for key, value in (f.get("http_headers") or {}).items()
                if value is not None
            },
        }

        normalized.append(
            (
                MediaFormatInfo(
                    format_id=format_id,
                    container=container,
                    resolution=resolution_str,
                    video_codec=vcodec,
                    audio_codec=acodec,
                    width=width,
                    height=height,
                    fps=fps,
                    filesize_bytes=filesize,
                    is_direct_stream=not requires_merge,
                    url=f.get("url"),
                    requires_merge=requires_merge,
                    format_note=f.get("format_note"),
                    http_headers=format_headers,
                ),
                tbr,
            )
        )

    # Sort formats from highest effective resolution tier to lowest
    normalized.sort(
        key=lambda entry: (
            entry[0].quality_tier,
            entry[0].filesize_bytes or 0,
            entry[1],
        ),
        reverse=True,
    )
    return [entry[0] for entry in normalized]


def extract_video_info(
    url: str,
    ydl_opts: dict[str, Any] | None = None,
) -> tuple[ClassifiedUrl, MediaItem]:
    """Extract metadata and stream formats for a video URL without downloading the media.

    Returns:
        tuple[ClassifiedUrl, MediaItem]
    """
    safe_url = validate_url_security(url)

    base_opts: dict[str, Any] = {
        "extract_flat": False,
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "simulate": True,
        "noplaylist": True,
        "socket_timeout": float(default_config.request_timeout_seconds),
        "retries": int(default_config.max_retries),
    }
    if ydl_opts:
        base_opts.update(ydl_opts)

    if "cookiefile" not in base_opts:
        try:
            from pathlib import Path

            from ..db import default_repository

            cookie_profile = default_repository.get_cookie_profile_for_domain(safe_url)
            if cookie_profile and cookie_profile.cookie_file_path:
                p = Path(cookie_profile.cookie_file_path)
                if p.exists() and p.is_file():
                    base_opts["cookiefile"] = str(p)
        except Exception:
            pass

    if "http_headers" not in base_opts:
        try:
            from ..db import default_repository

            domain_headers = default_repository.get_domain_headers(safe_url)
            if domain_headers:
                base_opts["http_headers"] = domain_headers
        except Exception:
            pass

    try:
        with yt_dlp.YoutubeDL(base_opts) as ydl:
            strip_stale_waf_cookies(ydl, safe_url)
            info = ydl.extract_info(safe_url, download=False)
    except (DownloadError, ExtractorError) as exc:
        raise parse_yt_dlp_error(str(exc), safe_url) from exc
    except Exception as exc:
        logger.error(f"Unexpected error extracting video from {url}: {exc}", exc_info=True)
        raise ExtractionError(
            f"Unexpected extraction failure: {exc}", details={"url": url}
        ) from exc

    if not info:
        raise MediaUnavailableError(f"Could not extract video metadata from: {url}")

    # Handle playlist/multi-item response by taking the first item if flat
    if "entries" in info:
        entries = [e for e in info.get("entries", []) if e]
        if not entries:
            raise MediaUnavailableError(f"No video entries found in source: {url}")
        info = entries[0]

    parsed = urlsplit(safe_url)
    domain = parsed.netloc

    title = info.get("title") or "Untitled Video"
    author = (
        info.get("uploader")
        or info.get("channel")
        or info.get("creator")
        or info.get("uploader_id")
        or domain
    )
    thumbnail = info.get("thumbnail")
    duration = float(info["duration"]) if info.get("duration") else None
    extractor_key = info.get("extractor_key") or info.get("extractor") or "Generic"
    webpage_url = info.get("webpage_url") or safe_url

    formats = normalize_formats(info.get("formats", []), info.get("http_headers"))

    # Calculate overall filesize estimate from best format if root filesize is missing
    filesize = info.get("filesize") or info.get("filesize_approx")
    if not filesize and formats:
        filesize = formats[0].filesize_bytes

    classified = ClassifiedUrl(
        raw_url=url,
        normalized_url=webpage_url,
        category=UrlCategory.DIRECT_VIDEO,
        platform=extractor_key,
        domain=domain,
        author_hint=author,
        title_hint=title,
        is_supported=True,
    )

    media_item = MediaItem(
        source_url=url,
        original_url=webpage_url,
        media_type=MediaType.VIDEO,
        title=title,
        author=author,
        thumbnail_url=thumbnail,
        duration_seconds=duration,
        width=info.get("width") or (formats[0].width if formats else None),
        height=info.get("height") or (formats[0].height if formats else None),
        filesize_bytes=filesize,
        available_formats=formats,
        metadata_extra={
            "extractor": extractor_key,
            "view_count": str(info.get("view_count") or ""),
            "like_count": str(info.get("like_count") or ""),
        },
    )

    return classified, media_item
