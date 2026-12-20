"""Fallback provider adapters for all platforms outside the 5 focus platforms.

Any URL that does not belong to Facebook, Instagram, TikTok, X, or YouTube
resolves through ``OtherProvider`` and saves into ``Others/``:
1. ``OtherVideoProvider`` — ~1,750+ dedicated yt-dlp video/adult extractors.
2. ``OtherGalleryProvider`` — ~300+ dedicated gallery-dl extractors.
3. ``OtherWebProvider`` — universal public webpage HTML gallery, video, embed,
   and dynamic media extractor.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator

from ...exceptions.base import ExtractionError, MediaUnavailableError, UnsupportedSourceError
from ...models.post import Post, ScanOptions
from ..base import BaseProvider, PageCallback, TotalCallback, WarningCallback, host_of
from ..gallerydl import GalleryDlProvider
from ..web import GenericWebProvider, is_public_web_url
from ..ytdlp import VIDEO_HOSTS, YtDlpProvider, has_dedicated_ytdlp_extractor


class OtherProvider:
    """Marker mixin shared by fallback providers for non-focus platforms."""

    platform_name = "other"


class OtherVideoProvider(OtherProvider, YtDlpProvider):
    """Handles dedicated yt-dlp video sites outside the 5 focus platforms."""

    label = "Other video platform (yt-dlp)"

    @classmethod
    def match(cls, url: str) -> bool:
        return host_of(url) in VIDEO_HOSTS or has_dedicated_ytdlp_extractor(url)

    def iter_posts(
        self,
        url: str,
        options: ScanOptions,
        cancel_event: threading.Event,
        on_page: PageCallback | None = None,
        on_warning: WarningCallback | None = None,
        on_total: TotalCallback | None = None,
    ) -> Iterator[Post]:
        emitted = False
        try:
            for post in super().iter_posts(
                url,
                options,
                cancel_event,
                on_page=on_page,
                on_warning=on_warning,
                on_total=on_total,
            ):
                emitted = True
                yield post
            if emitted:
                return
        except UnsupportedSourceError:
            if emitted:
                raise
        except ExtractionError as exc:
            if emitted:
                raise
            # Dedicated video extractor may match a photo/gallery/HTML5 page on the same domain
            err_l = str(exc).lower()
            if not any(
                m in err_l
                for m in ("no video formats", "unsupported", "no suitable extractor")
            ):
                raise

        if not emitted and is_public_web_url(url) and not cancel_event.is_set():
            if _OTHER_GALLERY.match(url):
                yield from _OTHER_GALLERY.iter_posts(
                    url,
                    options,
                    cancel_event,
                    on_page=on_page,
                    on_warning=on_warning,
                    on_total=on_total,
                )
                return
            yield from _OTHER_WEB.iter_posts(
                url,
                options,
                cancel_event,
                on_page=on_page,
                on_warning=on_warning,
                on_total=on_total,
            )


class OtherGalleryProvider(OtherProvider, GalleryDlProvider):
    """Handles other gallery-dl supported sites (Pinterest, Wikimedia, Pixiv, etc.)."""

    label = "Other gallery / profile (gallery-dl)"

    def iter_posts(
        self,
        url: str,
        options: ScanOptions,
        cancel_event: threading.Event,
        on_page: PageCallback | None = None,
        on_warning: WarningCallback | None = None,
        on_total: TotalCallback | None = None,
    ) -> Iterator[Post]:
        emitted = False
        try:
            for post in super().iter_posts(
                url,
                options,
                cancel_event,
                on_page=on_page,
                on_warning=on_warning,
                on_total=on_total,
            ):
                emitted = True
                yield post
            if emitted:
                return
        except (UnsupportedSourceError, MediaUnavailableError):
            if emitted:
                raise
            if is_public_web_url(url) and not cancel_event.is_set():
                yield from _OTHER_WEB.iter_posts(
                    url,
                    options,
                    cancel_event,
                    on_page=on_page,
                    on_warning=on_warning,
                    on_total=on_total,
                )
                return
            raise


class OtherWebProvider(OtherProvider, GenericWebProvider):
    """Handles any public website, blog, or gallery outside the 5 focus platforms."""

    label = "Website / Web Gallery"


_OTHER_VIDEO = OtherVideoProvider()
_OTHER_GALLERY = OtherGalleryProvider()
_OTHER_WEB = OtherWebProvider()


def resolve_other_provider(url: str) -> BaseProvider | None:
    """Resolve any non-focus URL across dedicated video/gallery extractors and generic web."""
    if _OTHER_VIDEO.match(url):
        return _OTHER_VIDEO
    if _OTHER_GALLERY.match(url):
        return _OTHER_GALLERY
    if _OTHER_WEB.match(url):
        return _OTHER_WEB
    return None
