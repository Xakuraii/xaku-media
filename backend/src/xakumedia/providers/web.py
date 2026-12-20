"""Universal public web page and HTML gallery/video extraction provider.

Handles arbitrary HTTP/HTTPS webpages that do not match one of the 5 focus
platforms or a dedicated yt-dlp / gallery-dl extractor (including blog
galleries, Chevereto/WordPress albums, HTML5 video pages, embedded video
iframes, OpenGraph/JSON-LD pages, and direct-content dynamic endpoints).

All extracted items fall under ``Others/`` in the Download Library and ``Others``
in Saved Sources / Favorites, while SSRF validation and access-control
boundaries remain strictly enforced.
"""

from __future__ import annotations

import ipaddress
import json
import re
import threading
from collections.abc import Iterator
from html import unescape
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

import httpx

from ..auth.headers import DEFAULT_USER_AGENT
from ..core.config import default_config
from ..core.logging import get_logger
from ..exceptions.base import (
    ExtractionError,
    MediaUnavailableError,
    NetworkTimeoutError,
    PrivateMediaError,
)
from ..models.media import MediaFormatInfo, MediaItem, MediaType
from ..models.post import Post, ProviderCapabilities, ScanOptions
from ..models.url import ClassifiedUrl, UrlCategory
from ..scanners.direct import (
    IMAGE_EXTENSIONS,
    IMAGE_MIME_TYPES,
    VIDEO_EXTENSIONS,
    VIDEO_MIME_TYPES,
    extract_filename_from_headers,
)
from ..utils.naming import sanitize_username
from ..utils.security import validate_url_security
from .base import (
    BaseProvider,
    PageCallback,
    TotalCallback,
    WarningCallback,
    decode_url_text,
    host_of,
    lookup_cookie_profiles,
    make_media_item,
    make_post,
)
from .chrome_session import WINDOWS_CHROME_UA

logger = get_logger("providers.web")

_MAX_HTML_BYTES = 4 * 1024 * 1024
_MAX_PAGES = 50
_MAX_REDIRECTS = 6

_INVALID_HOST_SUFFIXES = (
    ".invalid",
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
    ".lan",
    ".home.arpa",
)

_IMAGE_EXT_RE = re.compile(
    r"\.(?:jpg|jpeg|png|webp|gif|avif|bmp|tiff)(?:$|[?#])",
    re.IGNORECASE,
)
_VIDEO_EXT_RE = re.compile(
    r"\.(?:mp4|webm|mkv|mov|m4v|ts|m3u8|mpd)(?:$|[?#])",
    re.IGNORECASE,
)
_INLINE_MEDIA_URL_RE = re.compile(
    r"""https?://[^\s"'<>\\`]+?\.(?:mp4|webm|m3u8|mpd|mov)(?:\?[^\s"'<>\\`]*)?""",
    re.IGNORECASE,
)
_SRCSET_WIDTH_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(w|x)\b", re.IGNORECASE)

_CHROME_TOKENS = (
    "sidebar",
    "widget",
    "related",
    "yarpp",
    "you-may-like",
    "more-posts",
    "recommend",
    "popular",
    "trending",
    "comment",
    "breadcrumb",
    "navbar",
    "navigation",
    "topbar",
    "bottombar",
    "footer",
    "site-header",
    "main-header",
    "social-share",
    "share-buttons",
    "author-box",
    "advert",
    "adsense",
    "promo",
    "cookie-banner",
    "popup",
)
_MAIN_TOKENS = (
    "entry-content",
    "post-content",
    "article-content",
    "single-content",
    "post-body",
    "article-body",
    "gallery",
    "wp-block-gallery",
    "blocks-gallery",
    "lightgallery",
    "fotorama",
    "swiper-wrapper",
    "album-photos",
    "photo-list",
    "media-container",
    "video-player",
    "player-container",
)
_JUNK_URL_MARKERS = (
    "favicon",
    "apple-touch-icon",
    "/wp-content/themes/",
    "/themes/",
    "avatar",
    "gravatar.com",
    "doubleclick.net",
    "googlesyndication",
    "spacer.",
    "blank.gif",
    "transparent.png",
    "spinner",
    "loading.",
    "placeholder",
    "/emoji/",
    "twemoji",
    "1x1.",
)
_CAPTCHA_MARKERS = (
    "cf-turnstile",
    "g-recaptcha",
    "h-captcha",
    "challenges.cloudflare.com",
    "verify you are human",
    "please enable cookies",
)

_IMAGE_ATTR_PRIORITY = (
    "data-full-url",
    "data-full-src",
    "data-original",
    "data-hi-res-src",
    "data-zoom-image",
    "data-lazy-src",
    "data-src",
    "data-url",
    "data-srcset",
    "srcset",
    "src",
)


def is_public_web_url(url: str) -> bool:
    """Return True when ``url`` is an http(s) URL with a non-reserved public host."""
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https"):
        return False
    host = (parts.hostname or "").lower().strip(".")
    if not host or host in {"localhost", "ip6-localhost", "ip6-loopback"}:
        return False
    if any(host.endswith(sfx) for sfx in _INVALID_HOST_SUFFIXES):
        return False
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return False
    except ValueError:
        if "." not in host:
            return False
    return True


def _pick_best_srcset(srcset_raw: str, base_url: str) -> str | None:
    best_url: str | None = None
    best_score = -1.0
    for part in srcset_raw.split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        cand = urljoin(base_url, tokens[0].strip())
        score = 1.0
        if len(tokens) > 1:
            m = _SRCSET_WIDTH_RE.search(" ".join(tokens[1:]))
            if m:
                val = float(m.group(1))
                score = val * (1000.0 if m.group(2).lower() == "x" else 1.0)
        if score >= best_score:
            best_score = score
            best_url = cand
    return best_url


def _clean_dim(raw: str | None) -> int | None:
    if not raw:
        return None
    m = re.match(r"^\s*(\d+)", str(raw))
    return int(m.group(1)) if m else None


def _is_junk_image_url(
    url: str,
    *,
    width: int | None = None,
    height: int | None = None,
    cls: str = "",
    alt: str = "",
) -> bool:
    if not url:
        return True
    low = url.lower()
    if low.startswith(("data:", "javascript:", "blob:", "about:")):
        return True
    path_no_q = low.split("?", 1)[0]
    if path_no_q.endswith((".svg", ".ico")):
        return True
    if width is not None and width <= 64 and (height is None or height <= 64):
        return True
    if height is not None and height <= 64 and width is None:
        return True
    cls_low = cls.lower()
    alt_low = alt.lower()
    if "avatar" in cls_low or "logo" in cls_low or "emoji" in cls_low:
        return True
    if alt_low in ("logo", "avatar", "icon", "favicon"):
        return True
    if any(marker in low for marker in _JUNK_URL_MARKERS):
        return True
    name_part = path_no_q.rsplit("/", 1)[-1]
    if re.search(r"(?:^|[-_])(logo|icon|badge|button)[-_.]", name_part):
        return True
    return False


def _media_type_from_url(url: str) -> MediaType | None:
    clean = (url or "").strip()
    if not clean:
        return None
    if _VIDEO_EXT_RE.search(clean):
        return MediaType.VIDEO
    if _IMAGE_EXT_RE.search(clean):
        return MediaType.IMAGE
    return None


def _ext_from_url(url: str, default: str) -> str:
    path = (url or "").split("?", 1)[0].split("#", 1)[0]
    if "." in path.rsplit("/", 1)[-1]:
        ext = path.rsplit(".", 1)[-1].lower()
        if ext and len(ext) <= 8 and ext.isalnum():
            return ext
    return default


def _looks_like_video_embed(src: str) -> bool:
    low = (src or "").lower()
    if not low.startswith(("http://", "https://")):
        return False
    if _VIDEO_EXT_RE.search(low):
        return True
    return any(
        tok in low
        for tok in (
            "youtube.com/embed/",
            "youtube-nocookie.com/embed/",
            "player.vimeo.com/",
            "dailymotion.com/embed/",
            "embed/",
            "player.",
            "/v/",
            "/e/",
        )
    )


def _site_author_from_url(url: str) -> str:
    host = host_of(url)
    for prefix in ("www.", "m.", "mobile.", "sexy.", "hub."):
        if host.startswith(prefix) and host.count(".") >= 2:
            host = host[len(prefix) :]
    return sanitize_username(host or "web", fallback="web")


class _WebMediaHTMLParser(HTMLParser):
    """Single-pass HTML parser capturing page metadata, media assets, and gallery pages."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.title: str | None = None
        self.og_title: str | None = None
        self.og_image: str | None = None
        self.meta_author: str | None = None
        self.h1_text: str | None = None

        self._in_title = False
        self._title_chunks: list[str] = []
        self._in_h1 = False
        self._h1_chunks: list[str] = []
        self._in_script = False
        self._script_is_ld = False
        self._script_chunks: list[str] = []

        self._stack: list[tuple[str, bool, bool, bool]] = []
        self._chrome_depth = 0
        self._main_depth = 0
        self._focused_depth = 0
        self._anchor_stack: list[tuple[str, bool]] = []
        self._video_depth = 0
        self._active_video_poster: str | None = None

        # Records: (url, media_type, thumb, in_main, in_chrome, caption)
        self.images: list[dict[str, Any]] = []
        self.videos: list[dict[str, Any]] = []
        self.iframe_urls: list[str] = []
        self.links: list[tuple[str, str]] = []  # (abs_href, rel)
        self.next_links: list[str] = []
        self.inline_script_texts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs if k}
        cls_id = f"{attr_map.get('class', '')} {attr_map.get('id', '')}".lower()

        is_chrome = t in ("nav", "header", "footer", "aside", "form") or any(
            tok in cls_id for tok in _CHROME_TOKENS
        )
        is_focused = any(tok in cls_id for tok in _MAIN_TOKENS)
        is_main = is_focused or t in ("main", "article")
        if t not in ("meta", "link", "img", "source", "br", "hr", "input"):
            self._stack.append((t, is_chrome, is_main, is_focused))
            if is_chrome:
                self._chrome_depth += 1
            if is_main:
                self._main_depth += 1
            if is_focused:
                self._focused_depth += 1

        in_chrome = self._chrome_depth > 0
        in_main = self._main_depth > 0
        in_focused = self._focused_depth > 0

        if t == "title":
            self._in_title = True
        elif t == "h1" and self.h1_text is None:
            self._in_h1 = True
        elif t == "script":
            self._in_script = True
            self._script_is_ld = "ld+json" in attr_map.get("type", "").lower()
            self._script_chunks = []
        elif t == "meta":
            key = (attr_map.get("property") or attr_map.get("name") or "").lower().strip()
            content = attr_map.get("content", "").strip()
            if key in ("og:title", "twitter:title") and content and not self.og_title:
                self.og_title = unescape(content)
            elif key in ("og:image", "twitter:image", "twitter:image:src") and content:
                if not self.og_image:
                    self.og_image = urljoin(self.base_url, content)
            elif key in ("author", "article:author") and content and not self.meta_author:
                self.meta_author = unescape(content)
            elif key in (
                "og:video",
                "og:video:url",
                "og:video:secure_url",
                "twitter:player:stream",
            ) and content:
                abs_v = urljoin(self.base_url, content)
                if _VIDEO_EXT_RE.search(abs_v) or "stream" in key:
                    self.videos.append(
                        {
                            "url": abs_v,
                            "thumb": self.og_image,
                            "in_main": True,
                            "in_chrome": False,
                            "caption": None,
                        }
                    )
        elif t == "link":
            rel = attr_map.get("rel", "").lower()
            href = attr_map.get("href", "").strip()
            if "next" in rel.split() and href:
                self.next_links.append(urljoin(self.base_url, href))
        elif t == "a":
            href = attr_map.get("href", "").strip()
            rel = attr_map.get("rel", "").lower()
            abs_href = urljoin(self.base_url, href) if href and not href.startswith("#") else ""
            is_media_href = bool(abs_href and _media_type_from_url(abs_href) is not None)
            self._anchor_stack.append((abs_href, is_media_href))
            if abs_href:
                self.links.append((abs_href, rel))
                if "next" in rel.split():
                    self.next_links.append(abs_href)
                # Standalone direct anchor link to video/full-res image inside content
                if in_main and not in_chrome and _VIDEO_EXT_RE.search(abs_href):
                    self.videos.append(
                        {
                            "url": abs_href,
                            "thumb": self.og_image,
                            "in_main": in_main,
                            "in_chrome": in_chrome,
                            "caption": attr_map.get("title") or None,
                        }
                    )
        elif t == "video":
            self._video_depth += 1
            poster = attr_map.get("poster", "").strip()
            self._active_video_poster = (
                urljoin(self.base_url, poster) if poster else self.og_image
            )
            src = (attr_map.get("src") or attr_map.get("data-src") or "").strip()
            if src:
                self.videos.append(
                    {
                        "url": urljoin(self.base_url, src),
                        "thumb": self._active_video_poster,
                        "in_main": in_main,
                        "in_chrome": in_chrome,
                        "caption": attr_map.get("title") or None,
                    }
                )
        elif t == "source":
            src = (
                attr_map.get("src")
                or attr_map.get("data-src")
                or ""
            ).strip()
            srcset = (attr_map.get("srcset") or "").strip()
            stype = attr_map.get("type", "").lower()
            if self._video_depth > 0 or stype.startswith("video/") or "mpegurl" in stype:
                if src:
                    self.videos.append(
                        {
                            "url": urljoin(self.base_url, src),
                            "thumb": self._active_video_poster or self.og_image,
                            "in_main": in_main,
                            "in_chrome": in_chrome,
                            "caption": None,
                        }
                    )
            elif srcset or src:
                chosen = (
                    _pick_best_srcset(srcset, self.base_url)
                    if srcset
                    else urljoin(self.base_url, src)
                )
                if chosen and not _is_junk_image_url(chosen):
                    self.images.append(
                        {
                            "url": chosen,
                            "thumb": chosen,
                            "in_main": in_main,
                            "in_focused": in_focused,
                            "in_chrome": in_chrome,
                            "caption": None,
                        }
                    )
        elif t == "img":
            w = _clean_dim(attr_map.get("width"))
            h = _clean_dim(attr_map.get("height"))
            cls_attr = attr_map.get("class", "")
            alt_attr = attr_map.get("alt", "")

            best_img_url: str | None = None
            thumb_url: str | None = None
            if attr_map.get("src"):
                cand = urljoin(self.base_url, attr_map["src"].strip())
                if not _is_junk_image_url(cand, width=w, height=h, cls=cls_attr, alt=alt_attr):
                    thumb_url = cand

            for key in _IMAGE_ATTR_PRIORITY:
                val = attr_map.get(key, "").strip()
                if not val:
                    continue
                if "srcset" in key:
                    resolved = _pick_best_srcset(val, self.base_url)
                else:
                    resolved = urljoin(self.base_url, val)
                if resolved and not _is_junk_image_url(
                    resolved, width=w, height=h, cls=cls_attr, alt=alt_attr
                ):
                    best_img_url = resolved
                    break

            # If wrapped in <a href="full.jpg">, prefer the full lightbox target!
            if self._anchor_stack:
                anchor_href, is_media = self._anchor_stack[-1]
                if is_media and _media_type_from_url(anchor_href) == MediaType.IMAGE:
                    if not _is_junk_image_url(anchor_href, cls=cls_attr, alt=alt_attr):
                        thumb_url = thumb_url or best_img_url
                        best_img_url = anchor_href

            if best_img_url:
                self.images.append(
                    {
                        "url": best_img_url,
                        "thumb": thumb_url or best_img_url,
                        "in_main": in_main,
                        "in_focused": in_focused,
                        "in_chrome": in_chrome,
                        "caption": alt_attr.strip() or None,
                    }
                )
        elif t == "iframe":
            src = (attr_map.get("src") or attr_map.get("data-src") or "").strip()
            if src:
                abs_src = urljoin(self.base_url, src)
                if _looks_like_video_embed(abs_src):
                    self.iframe_urls.append(abs_src)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
            if self.title is None and self._title_chunks:
                self.title = unescape("".join(self._title_chunks)).strip()
        elif t == "h1":
            self._in_h1 = False
            if self.h1_text is None and self._h1_chunks:
                self.h1_text = unescape("".join(self._h1_chunks)).strip()
        elif t == "script":
            self._in_script = False
            text = "".join(self._script_chunks)
            if self._script_is_ld and text.strip():
                self._extract_json_ld(text)
            elif text.strip():
                self.inline_script_texts.append(text)
            self._script_chunks = []
        elif t == "a" and self._anchor_stack:
            self._anchor_stack.pop()
        elif t == "video" and self._video_depth > 0:
            self._video_depth -= 1
            if self._video_depth == 0:
                self._active_video_poster = None

        for idx in range(len(self._stack) - 1, -1, -1):
            st_tag, was_chrome, was_main, was_focused = self._stack[idx]
            if st_tag == t:
                popped = self._stack[idx:]
                del self._stack[idx:]
                for _, c_flag, m_flag, f_flag in popped:
                    if c_flag:
                        self._chrome_depth = max(0, self._chrome_depth - 1)
                    if m_flag:
                        self._main_depth = max(0, self._main_depth - 1)
                    if f_flag:
                        self._focused_depth = max(0, self._focused_depth - 1)
                break

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_chunks.append(data)
        if self._in_h1:
            self._h1_chunks.append(data)
        if self._in_script:
            self._script_chunks.append(data)

    def _extract_json_ld(self, raw_json: str) -> None:
        try:
            data = json.loads(raw_json)
        except Exception:
            return

        def _walk(node: Any) -> None:
            if isinstance(node, list):
                for el in node:
                    _walk(el)
                return
            if not isinstance(node, dict):
                return
            typ = str(node.get("@type") or "").lower()
            content_url = node.get("contentUrl") or node.get("url")
            if isinstance(content_url, str) and content_url.strip():
                abs_u = urljoin(self.base_url, content_url.strip())
                mtype = _media_type_from_url(abs_u)
                if "videoobject" in typ or mtype == MediaType.VIDEO:
                    self.videos.append(
                        {
                            "url": abs_u,
                            "thumb": node.get("thumbnailUrl") or self.og_image,
                            "in_main": True,
                            "in_chrome": False,
                            "caption": node.get("name") or None,
                        }
                    )
                elif "imageobject" in typ or mtype == MediaType.IMAGE:
                    self.images.append(
                        {
                            "url": abs_u,
                            "thumb": abs_u,
                            "in_main": True,
                            "in_chrome": False,
                            "caption": node.get("name") or None,
                        }
                    )
            if not self.meta_author and isinstance(node.get("author"), dict):
                name = node["author"].get("name")
                if isinstance(name, str) and name.strip():
                    self.meta_author = name.strip()
            for v in node.values():
                if isinstance(v, (dict, list)):
                    _walk(v)

        _walk(data)


def _discover_pagination_urls(current_url: str, parser: _WebMediaHTMLParser) -> list[str]:
    """Return ordered same-host gallery/post pagination URLs (e.g. ``/slug/2/``..``/19/``)."""
    cur_parts = urlsplit(current_url)
    cur_host = (cur_parts.hostname or "").lower()
    cur_path = cur_parts.path.rstrip("/")
    # Strip trailing page number if already on page N
    base_post_path = re.sub(r"(?:/page)?/\d+$", "", cur_path, flags=re.IGNORECASE)
    if not base_post_path:
        base_post_path = "/"

    numbered_pages: dict[int, str] = {}
    ordered_next: list[str] = []

    for next_u in parser.next_links:
        np = urlsplit(next_u)
        if (np.hostname or "").lower() == cur_host and next_u != current_url:
            if next_u not in ordered_next:
                ordered_next.append(next_u)

    if base_post_path != "/":
        escaped_base = re.escape(base_post_path)
        subpage_re = re.compile(rf"^{escaped_base}(?:/page)?/(\d+)/?$", re.IGNORECASE)
        for href, _rel in parser.links:
            try:
                lp = urlsplit(href)
            except ValueError:
                continue
            if lp.scheme.lower() not in ("http", "https"):
                continue
            if (lp.hostname or "").lower() != cur_host:
                continue
            clean_path = lp.path.rstrip("/")
            m = subpage_re.match(clean_path)
            if m and not lp.fragment:
                num = int(m.group(1))
                if num >= 2:
                    canon = urlunsplit((lp.scheme, lp.netloc, lp.path, lp.query, ""))
                    numbered_pages[num] = canon
                continue
            # Also handle ?page=2 / ?p=2 on the exact same post path
            if clean_path == base_post_path and lp.query and not lp.fragment:
                qs = parse_qs(lp.query)
                for qk in ("page", "p"):
                    vals = qs.get(qk)
                    if vals and vals[0].isdigit():
                        num = int(vals[0])
                        if num >= 2:
                            canon = urlunsplit((lp.scheme, lp.netloc, lp.path, lp.query, ""))
                            numbered_pages[num] = canon

    out = [numbered_pages[n] for n in sorted(numbered_pages)]
    for nu in ordered_next:
        if nu not in out:
            out.append(nu)
    return out[:_MAX_PAGES]


def _cookie_jar_from_netscape(cookie_path: str) -> dict[str, str]:
    try:
        from ..auth.cookies import get_cookies_dict_from_file

        return get_cookies_dict_from_file(cookie_path) or {}
    except Exception:
        return {}


def _fetch_url_safely(
    url: str,
    *,
    timeout: float = 15.0,
    cookie_path: str | None = None,
    domain_headers: dict[str, str] | None = None,
) -> tuple[str, int, str, bytes]:
    """Fetch a public HTTP(S) resource validating every redirect against SSRF rules.

    Returns ``(final_url, status_code, content_type, body_bytes)``.
    """
    current = validate_url_security(url)
    headers = {
        "User-Agent": WINDOWS_CHROME_UA or DEFAULT_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if domain_headers:
        for k, v in domain_headers.items():
            if k and v and k.lower() not in ("host", "content-length"):
                headers[k] = v

    cookies = _cookie_jar_from_netscape(cookie_path) if cookie_path else None

    def _run_httpx(target: str) -> tuple[int, str, str | None, bytes]:
        with httpx.Client(follow_redirects=False, timeout=timeout) as client:
            with client.stream(
                "GET",
                target,
                headers=headers,
                cookies=cookies or None,
            ) as resp:
                loc = resp.headers.get("location")
                ct = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                if 300 <= resp.status_code < 400 and loc:
                    return resp.status_code, ct, loc, b""
                if ct.startswith(("image/", "video/")):
                    # No need to buffer a huge binary file during scan discovery
                    return resp.status_code, ct, None, b""
                buf = bytearray()
                for chunk in resp.iter_bytes():
                    buf.extend(chunk)
                    if len(buf) >= _MAX_HTML_BYTES:
                        break
                return resp.status_code, ct, None, bytes(buf)

    def _run_curl_cffi(target: str) -> tuple[int, str, str | None, bytes] | None:
        try:
            from curl_cffi import requests as cf_requests  # type: ignore[import-untyped]
        except Exception:
            return None
        resp = cf_requests.get(
            target,
            headers=headers,
            cookies=cookies or None,
            impersonate="chrome",
            allow_redirects=False,
            timeout=timeout,
        )
        loc = resp.headers.get("location")
        ct = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        return resp.status_code, ct, loc, bytes(resp.content[:_MAX_HTML_BYTES])

    for _hop in range(_MAX_REDIRECTS + 1):
        safe_current = validate_url_security(current)
        try:
            status, ct, loc, body = _run_httpx(safe_current)
        except httpx.TimeoutException as exc:
            raise NetworkTimeoutError(
                f"Timed out fetching webpage: {safe_current}",
                details={"url": safe_current},
            ) from exc
        except httpx.HTTPError as exc:
            cf_res = _run_curl_cffi(safe_current)
            if cf_res is None:
                raise MediaUnavailableError(
                    f"Failed fetching URL: {exc}",
                    details={"url": safe_current},
                ) from exc
            status, ct, loc, body = cf_res

        if status in (403, 503):
            cf_res = _run_curl_cffi(safe_current)
            if cf_res is not None and cf_res[0] < 400:
                status, ct, loc, body = cf_res

        if 300 <= status < 400 and loc:
            current = validate_url_security(urljoin(safe_current, loc))
            continue

        return safe_current, status, ct, body

    raise MediaUnavailableError(f"Too many redirects while fetching: {url}", details={"url": url})


class GenericWebProvider(BaseProvider):
    """Universal provider for any public website outside the 5 main platforms."""

    name = "web"
    label = "Generic Website (Images & Videos)"
    platform_name = "other"
    capabilities = ProviderCapabilities(
        provider=name,
        label=label,
        source_type="gallery",
        profile_bulk=True,
        individual_posts=True,
        albums=True,
        images=True,
        videos=True,
        pagination=True,
        requires_auth=False,
        notes=(
            "Extracts public gallery photos, HTML5/HLS videos, and multi-page posts across "
            "websites. Downloads organize into Others/."
        ),
    )

    @classmethod
    def match(cls, url: str) -> bool:
        return is_public_web_url(url)

    def classify(self, url: str) -> ClassifiedUrl:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        slug = decode_url_text(
            PurePosixPath(parts.path.rstrip("/")).name or host
        ) or host
        return ClassifiedUrl(
            raw_url=url,
            normalized_url=url,
            category=UrlCategory.GALLERY,
            platform="Others",
            domain=parts.netloc,
            author_hint=_site_author_from_url(url),
            title_hint=slug.replace("-", " ").strip() or host,
            is_supported=True,
            requires_auth=False,
            metadata_extra={"provider": self.name, "site": host},
        )

    def _cookie_candidates(self, url: str) -> list[str | None]:
        paths: list[str | None] = []
        for prof in lookup_cookie_profiles((url,)):
            cp = getattr(prof, "cookie_file_path", None)
            if cp and cp not in paths:
                paths.append(cp)
        return paths or [None]

    def _domain_headers(self, url: str) -> dict[str, str]:
        try:
            from ..db import default_repository

            return default_repository.get_domain_headers(url) or {}
        except Exception:
            return {}

    def _extract_ytdlp_candidates(
        self,
        target_urls: list[str],
        *,
        safe_page_url: str,
        post_id: str,
        post_title: str,
        author: str,
        cookie_path: str | None,
        fallback_thumb: str | None,
    ) -> list[MediaItem]:
        """Try yt-dlp dedicated + generic extractors on video embed / page URLs."""
        import yt_dlp

        from ..extractors.video import normalize_formats

        items: list[MediaItem] = []
        seen_urls: set[str] = set()

        class _QuietYdlLogger:
            """Suppress yt-dlp stderr spam during opportunistic webpage probes."""

            def debug(self, msg: str) -> None:
                pass

            def warning(self, msg: str) -> None:
                pass

            def error(self, msg: str) -> None:
                pass

        ydl_opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "logger": _QuietYdlLogger(),
            "skip_download": True,
            "simulate": True,
            "noplaylist": True,
            "socket_timeout": float(default_config.request_timeout_seconds),
            "retries": 1,
        }
        if cookie_path:
            ydl_opts["cookiefile"] = cookie_path

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                for cand_url in target_urls[:4]:
                    try:
                        info = ydl.extract_info(cand_url, download=False)
                    except Exception:
                        continue
                    if not info:
                        continue
                    entries = (
                        [e for e in (info.get("entries") or []) if e]
                        if "entries" in info
                        else [info]
                    )
                    for entry in entries[:6]:
                        formats = normalize_formats(
                            entry.get("formats", []),
                            entry.get("http_headers"),
                        )
                        direct_u = (
                            entry.get("webpage_url")
                            or (formats[0].url if formats else None)
                            or cand_url
                        )
                        if not direct_u or direct_u in seen_urls:
                            continue
                        if not formats and not _VIDEO_EXT_RE.search(direct_u):
                            continue
                        seen_urls.add(direct_u)
                        vid_title = entry.get("title") or post_title
                        vid_author = (
                            entry.get("uploader")
                            or entry.get("channel")
                            or entry.get("creator")
                            or author
                        )
                        items.append(
                            make_media_item(
                                provider=self.name,
                                source_url=safe_page_url,
                                media_url=direct_u,
                                media_type=MediaType.VIDEO,
                                post_id=post_id,
                                title=vid_title,
                                author=str(vid_author or author),
                                thumbnail_url=entry.get("thumbnail") or fallback_thumb,
                                duration_seconds=(
                                    float(entry["duration"])
                                    if entry.get("duration")
                                    else None
                                ),
                                width=formats[0].width if formats else entry.get("width"),
                                height=formats[0].height if formats else entry.get("height"),
                                filesize_bytes=formats[0].filesize_bytes if formats else None,
                                extension=formats[0].container if formats else "mp4",
                                format_info=formats[0] if formats else None,
                                provider_media_id=str(entry.get("id") or direct_u),
                                post_url=safe_page_url,
                                attachment_index=len(items),
                                metadata_extra={
                                    "extractor": "web",
                                    "site": host_of(safe_page_url),
                                },
                            )
                        )
                        if items and formats:
                            items[-1].available_formats = formats
        except Exception:
            pass
        return items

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
        cookie_path = self._cookie_candidates(safe_url)[0]
        domain_headers = self._domain_headers(safe_url)
        timeout = float(default_config.request_timeout_seconds)

        # Track seen media across all paginated sub-pages
        seen_media_urls: set[str] = set()
        total_media_emitted = 0
        max_media = options.max_media or 2000
        max_posts = options.max_posts or _MAX_PAGES

        visited_pages: set[str] = set()
        pages_queue: list[str] = [safe_url]
        posts_emitted = 0
        discovered_pagination = False

        while pages_queue and posts_emitted < max_posts and total_media_emitted < max_media:
            if cancel_event.is_set():
                return
            page_url = pages_queue.pop(0)
            if page_url in visited_pages:
                continue
            visited_pages.add(page_url)

            final_url, status, content_type, body = _fetch_url_safely(
                page_url,
                timeout=timeout,
                cookie_path=cookie_path,
                domain_headers=domain_headers,
            )

            # Handle direct dynamic image/video responses without file extensions
            if content_type.startswith(("image/", "video/")) and status < 400:
                is_vid = content_type.startswith("video/")
                mtype = MediaType.VIDEO if is_vid else MediaType.IMAGE
                if (is_vid and not options.include_videos) or (
                    not is_vid and not options.include_images
                ):
                    return
                ext = (
                    VIDEO_MIME_TYPES.get(content_type)
                    or IMAGE_MIME_TYPES.get(content_type)
                    or ("mp4" if is_vid else "jpg")
                )
                fname = (
                    extract_filename_from_headers(httpx.Headers({}), final_url)
                    or host_of(final_url)
                )
                author = _site_author_from_url(final_url)
                fmt = MediaFormatInfo(
                    format_id="web_direct",
                    container=ext,
                    url=final_url,
                    is_direct_stream=True,
                    http_headers={"Referer": final_url},
                )
                post = make_post(
                    provider=self.name,
                    source_url=safe_url,
                    post_key=final_url,
                    provider_post_id=final_url,
                    author=author,
                    title=fname,
                    media_items=[
                        make_media_item(
                            provider=self.name,
                            source_url=safe_url,
                            media_url=final_url,
                            media_type=mtype,
                            post_id=final_url,
                            title=fname,
                            author=author,
                            thumbnail_url=None if is_vid else final_url,
                            extension=ext,
                            mime_type=content_type,
                            format_info=fmt,
                            post_url=final_url,
                            metadata_extra={
                                "extractor": "web",
                                "site": host_of(final_url),
                            },
                        )
                    ],
                    post_url=final_url,
                    metadata_extra={"extractor": "web", "site": host_of(final_url)},
                )
                if on_total:
                    on_total(1, 1)
                if on_page:
                    on_page(1, 1)
                yield post
                return

            text = body.decode("utf-8", errors="replace")
            if status in (401, 403):
                low_text = text.lower()
                if any(m in low_text for m in _CAPTCHA_MARKERS):
                    raise PrivateMediaError(
                        "This site requires interactive anti-bot verification "
                        f"(HTTP {status}): {final_url}",
                        details={"url": final_url, "status": status},
                    )
                if status == 401:
                    raise PrivateMediaError(
                        f"This page requires login or cookies (HTTP 401): {final_url}",
                        details={"url": final_url, "status": status},
                    )
                raise PrivateMediaError(
                    "Access denied by site "
                    f"(HTTP {status}); importing session cookies may be required: {final_url}",
                    details={"url": final_url, "status": status},
                )
            if status == 404:
                if posts_emitted == 0:
                    raise MediaUnavailableError(
                        f"Webpage not found (HTTP 404): {final_url}",
                        details={"url": final_url, "status": status},
                    )
                continue
            if status >= 400:
                if posts_emitted == 0:
                    raise ExtractionError(
                        f"Failed to load webpage (HTTP {status}): {final_url}",
                        details={"url": final_url, "status": status},
                    )
                warn(f"Skipped page {final_url}: HTTP {status}")
                continue

            parser = _WebMediaHTMLParser(final_url)
            try:
                parser.feed(text)
                parser.close()
            except Exception:
                pass

            if not discovered_pagination:
                discovered_pagination = True
                next_pages = _discover_pagination_urls(final_url, parser)
                for np in next_pages:
                    if np not in visited_pages and np not in pages_queue:
                        pages_queue.append(np)

            page_title = (
                parser.og_title
                or parser.h1_text
                or parser.title
                or decode_url_text(PurePosixPath(urlsplit(final_url).path.rstrip("/")).name)
                or host_of(final_url)
            )
            raw_author = (parser.meta_author or "").strip()
            if not raw_author or raw_author.lower() in (
                "admin",
                "administrator",
                "staff",
                "editor",
            ):
                author = _site_author_from_url(safe_url)
            else:
                author = sanitize_username(raw_author, fallback=_site_author_from_url(safe_url))

            page_headers = {
                "Referer": final_url,
                "User-Agent": WINDOWS_CHROME_UA or DEFAULT_USER_AGENT,
            }

            media_items: list[MediaItem] = []

            # 1. Prefer focused gallery/post-body containers, then <article>/<main>, then page imgs
            if options.include_images:
                focused_imgs = [
                    im for im in parser.images if im.get("in_focused") and not im["in_chrome"]
                ]
                main_imgs = [im for im in parser.images if im["in_main"] and not im["in_chrome"]]
                if focused_imgs:
                    pool_imgs = focused_imgs
                elif main_imgs:
                    pool_imgs = main_imgs
                else:
                    pool_imgs = [im for im in parser.images if not im["in_chrome"]]
                if not pool_imgs and parser.og_image and not _is_junk_image_url(parser.og_image):
                    pool_imgs = [
                        {"url": parser.og_image, "thumb": parser.og_image, "caption": page_title}
                    ]

                for im in pool_imgs:
                    img_u = str(im["url"])
                    if img_u in seen_media_urls:
                        continue
                    seen_media_urls.add(img_u)
                    ext = _ext_from_url(img_u, "jpg")
                    if ext not in IMAGE_EXTENSIONS and not _IMAGE_EXT_RE.search(img_u):
                        # Accept URLs from known <img> elements with dynamic extensions cleanly
                        ext = "jpg"
                    fmt = MediaFormatInfo(
                        format_id="web_image",
                        container=ext,
                        url=img_u,
                        is_direct_stream=True,
                        http_headers=page_headers,
                    )
                    caption = im.get("caption") or page_title
                    media_items.append(
                        make_media_item(
                            provider=self.name,
                            source_url=safe_url,
                            media_url=img_u,
                            media_type=MediaType.IMAGE,
                            post_id=final_url,
                            title=str(caption),
                            author=author,
                            thumbnail_url=str(im.get("thumb") or img_u),
                            extension=ext,
                            format_info=fmt,
                            provider_media_id=img_u,
                            post_url=final_url,
                            attachment_index=len(media_items),
                            metadata_extra={
                                "extractor": "web",
                                "site": host_of(safe_url),
                            },
                        )
                    )
                    if total_media_emitted + len(media_items) >= max_media:
                        break

            # 2. Extract HTML5 <video>, <source>, inline streams & iframe video embeds
            if options.include_videos and (total_media_emitted + len(media_items) < max_media):
                main_vids = [v for v in parser.videos if v["in_main"] and not v["in_chrome"]]
                pool_vids = main_vids or [v for v in parser.videos if not v["in_chrome"]]

                # Check <script> blocks for direct .mp4 / .m3u8 stream URLs if none from tags
                if not pool_vids:
                    seen_script_v: set[str] = set()
                    for stext in parser.inline_script_texts[:30]:
                        for raw_match in _INLINE_MEDIA_URL_RE.findall(stext):
                            clean_v = raw_match.replace("\\/", "/").strip()
                            if clean_v not in seen_script_v:
                                seen_script_v.add(clean_v)
                                pool_vids.append(
                                    {
                                        "url": clean_v,
                                        "thumb": parser.og_image,
                                        "caption": page_title,
                                    }
                                )

                for v in pool_vids:
                    vu = str(v["url"])
                    if vu in seen_media_urls:
                        continue
                    seen_media_urls.add(vu)
                    ext = _ext_from_url(vu, "mp4")
                    if ext not in VIDEO_EXTENSIONS and ext != "m3u8":
                        ext = "mp4"
                    fmt = MediaFormatInfo(
                        format_id="hls" if ext == "m3u8" else "web_video",
                        container="mp4" if ext == "m3u8" else ext,
                        url=vu,
                        is_direct_stream=True,
                        http_headers=page_headers,
                    )
                    media_items.append(
                        make_media_item(
                            provider=self.name,
                            source_url=safe_url,
                            media_url=vu,
                            media_type=MediaType.VIDEO,
                            post_id=final_url,
                            title=str(v.get("caption") or page_title),
                            author=author,
                            thumbnail_url=str(v.get("thumb") or parser.og_image or "") or None,
                            extension="mp4" if ext == "m3u8" else ext,
                            format_info=fmt,
                            provider_media_id=vu,
                            post_url=final_url,
                            attachment_index=len(media_items),
                            metadata_extra={
                                "extractor": "web",
                                "site": host_of(safe_url),
                            },
                        )
                    )
                    if total_media_emitted + len(media_items) >= max_media:
                        break

                # Try yt-dlp Generic/iframe only when iframe embeds exist or no media found yet
                if not pool_vids and (
                    parser.iframe_urls or (posts_emitted == 0 and not media_items)
                ):
                    yt_targets = list(
                        dict.fromkeys(
                            parser.iframe_urls if parser.iframe_urls else [final_url]
                        )
                    )
                    yt_items = self._extract_ytdlp_candidates(
                        yt_targets,
                        safe_page_url=final_url,
                        post_id=final_url,
                        post_title=str(page_title),
                        author=author,
                        cookie_path=cookie_path,
                        fallback_thumb=parser.og_image,
                    )
                    for yi in yt_items:
                        if yi.original_url in seen_media_urls:
                            continue
                        seen_media_urls.add(yi.original_url)
                        media_items.append(yi)
                        if total_media_emitted + len(media_items) >= max_media:
                            break

            if media_items:
                posts_emitted += 1
                total_media_emitted += len(media_items)
                if on_total:
                    on_total(posts_emitted + len(pages_queue), None)
                if on_page:
                    on_page(posts_emitted, posts_emitted + len(pages_queue))
                yield make_post(
                    provider=self.name,
                    source_url=safe_url,
                    post_key=final_url,
                    provider_post_id=final_url,
                    author=author,
                    title=str(page_title),
                    media_items=media_items,
                    post_url=final_url,
                    metadata_extra={"extractor": "web", "site": host_of(safe_url)},
                )

        if posts_emitted == 0:
            raise MediaUnavailableError(
                f"No downloadable images or videos found on webpage: {safe_url}",
                details={"url": safe_url},
            )
