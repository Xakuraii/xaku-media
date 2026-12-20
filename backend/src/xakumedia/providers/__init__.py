"""Source providers for media discovery (direct, yt-dlp, gallery-dl)."""

from .base import BaseProvider, make_media_item, make_post
from .gallerydl import GalleryDlProvider
from .platforms import (
    FacebookProvider,
    InstagramProvider,
    OtherGalleryProvider,
    OtherProvider,
    OtherVideoProvider,
    OtherWebProvider,
    TikTokProvider,
    XProvider,
    YouTubeProvider,
)
from .registry import (
    classify_url,
    is_profile_source,
    provider_capabilities,
    resolve_provider,
)
from .web import GenericWebProvider
from .ytdlp import YtDlpProvider

__all__ = [
    "BaseProvider",
    "make_media_item",
    "make_post",
    "GalleryDlProvider",
    "GenericWebProvider",
    "YtDlpProvider",
    "TikTokProvider",
    "YouTubeProvider",
    "XProvider",
    "FacebookProvider",
    "InstagramProvider",
    "OtherProvider",
    "OtherVideoProvider",
    "OtherGalleryProvider",
    "OtherWebProvider",
    "resolve_provider",
    "provider_capabilities",
    "is_profile_source",
    "classify_url",
]
