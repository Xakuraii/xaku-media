"""Unit tests for the yt-dlp video extractor adapter and format normalizer."""

from unittest.mock import MagicMock, patch

import pytest

from xakumedia.exceptions.base import (
    DRMProtectedError,
    MediaUnavailableError,
    PrivateMediaError,
    RateLimitError,
    SSRFBlockedError,
    UnsupportedSourceError,
)
from xakumedia.extractors.video import (
    extract_video_info,
    normalize_formats,
    parse_yt_dlp_error,
)
from xakumedia.models.media import MediaType
from xakumedia.models.url import UrlCategory


def test_normalize_formats() -> None:
    raw_formats = [
        {
            "format_id": "sb0",
            "format_note": "storyboard",
            "vcodec": "none",
            "acodec": "none",
        },
        {
            "format_id": "137",
            "ext": "mp4",
            "height": 1080,
            "width": 1920,
            "fps": 30,
            "vcodec": "avc1.640028",
            "acodec": "none",  # Video only -> requires_merge True
            "filesize": 45000000,
            "url": "https://video.example.com/1080p.mp4",
        },
        {
            "format_id": "22",
            "ext": "mp4",
            "height": 720,
            "width": 1280,
            "fps": 30,
            "vcodec": "avc1.4d401f",
            "acodec": "mp4a.40.2",  # Video + Audio -> requires_merge False
            "filesize": 25000000,
            "url": "https://video.example.com/720p.mp4",
        },
        {
            "format_id": "140",
            "ext": "m4a",
            "height": None,
            "width": None,
            "vcodec": "none",
            "acodec": "mp4a.40.2",  # Audio only
            "filesize": 5000000,
            "url": "https://video.example.com/audio.m4a",
        },
    ]

    formats = normalize_formats(raw_formats)

    # Storyboard should be filtered out
    assert len(formats) == 3

    # Sorted by resolution: 1080p first, then 720p, then audio
    assert formats[0].format_id == "137"
    assert formats[0].height == 1080
    assert formats[0].resolution == "1080p"
    assert formats[0].requires_merge is True
    assert formats[0].is_direct_stream is False

    assert formats[1].format_id == "22"
    assert formats[1].height == 720
    assert formats[1].requires_merge is False
    assert formats[1].is_direct_stream is True

    assert formats[2].format_id == "140"
    assert formats[2].audio_codec == "mp4a.40.2"


def test_normalize_formats_propagates_http_headers() -> None:
    root_headers = {"Referer": "https://www.tiktok.com/", "User-Agent": "Chrome"}
    raw_formats = [
        {
            "format_id": "h264",
            "ext": "mp4",
            "vcodec": "h264",
            "acodec": "aac",
            "url": "https://cdn.example.com/video.mp4",
        },
        {
            "format_id": "audio",
            "ext": "m4a",
            "vcodec": "none",
            "acodec": "aac",
            "url": "https://cdn.example.com/audio.m4a",
            "http_headers": {"Referer": "https://cdn.example.com/"},
        },
    ]

    formats = normalize_formats(raw_formats, root_headers)

    assert formats[0].http_headers == root_headers
    assert formats[1].http_headers == {
        "Referer": "https://cdn.example.com/",
        "User-Agent": "Chrome",
    }


def test_parse_yt_dlp_errors() -> None:
    url = "https://example.com/video"

    err = parse_yt_dlp_error("Private video. Sign in if you've been granted access", url)
    assert isinstance(err, PrivateMediaError)

    err = parse_yt_dlp_error("Video unavailable. This video has been removed", url)
    assert isinstance(err, MediaUnavailableError)

    err = parse_yt_dlp_error("HTTP Error 429: Too Many Requests", url)
    assert isinstance(err, RateLimitError)

    err = parse_yt_dlp_error("This video is DRM protected and cannot be extracted", url)
    assert isinstance(err, DRMProtectedError)

    err = parse_yt_dlp_error("Unsupported URL: https://example.com/unknown", url)
    assert isinstance(err, UnsupportedSourceError)


def test_extract_video_info_mocked() -> None:
    sample_info = {
        "id": "dQw4w9WgXcQ",
        "title": "Never Gonna Give You Up",
        "uploader": "Rick Astley",
        "uploader_id": "RickAstleyVEVO",
        "channel": "Rick Astley",
        "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/maxresdefault.jpg",
        "duration": 213,
        "width": 1920,
        "height": 1080,
        "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "extractor_key": "Youtube",
        "view_count": 1500000000,
        "formats": [
            {
                "format_id": "22",
                "ext": "mp4",
                "height": 720,
                "width": 1280,
                "fps": 30,
                "vcodec": "avc1.4d401f",
                "acodec": "mp4a.40.2",
                "filesize": 35000000,
                "url": "https://googlevideo.example.com/videoplayback",
            }
        ],
    }

    mock_ydl_instance = MagicMock()
    mock_ydl_instance.extract_info.return_value = sample_info

    with (
        patch("yt_dlp.YoutubeDL") as mock_ydl_cls,
        patch("socket.getaddrinfo", return_value=[(2, 1, 0, "", ("142.250.190.46", 80))]),
    ):
        mock_ydl_cls.return_value.__enter__.return_value = mock_ydl_instance

        classified, item = extract_video_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ")

        assert classified.is_supported is True
        assert classified.category == UrlCategory.DIRECT_VIDEO
        assert classified.platform == "Youtube"
        assert classified.author_hint == "Rick Astley"
        assert classified.title_hint == "Never Gonna Give You Up"

        assert item.media_type == MediaType.VIDEO
        assert item.title == "Never Gonna Give You Up"
        assert item.author == "Rick Astley"
        assert item.duration_seconds == 213.0
        assert item.width == 1920
        assert item.height == 1080
        assert len(item.available_formats) == 1
        assert item.available_formats[0].format_id == "22"
        assert item.available_formats[0].resolution == "720p"


def test_extract_video_info_ssrf_blocked() -> None:
    with pytest.raises(SSRFBlockedError):
        extract_video_info("http://127.0.0.1/internal_video.mp4")


def test_normalize_formats_drops_hls_playlists_when_direct_streams_exist() -> None:
    raw = [
        {
            "format_id": "299",
            "ext": "mp4",
            "protocol": "https",
            "height": 1080,
            "width": 1920,
            "vcodec": "avc1.64002A",
            "acodec": "none",
            "filesize": 120_000_000,
            "url": "https://rr2.googlevideo.com/videoplayback?itag=299",
        },
        {
            "format_id": "312",
            "ext": "mp4",
            "protocol": "m3u8_native",
            "height": 1080,
            "width": 1920,
            "vcodec": "avc1.64002A",
            "acodec": "none",
            "url": "https://manifest.googlevideo.com/api/manifest/hls_playlist/itag/312",
        },
        {
            "format_id": "140",
            "ext": "m4a",
            "protocol": "https",
            "vcodec": "none",
            "acodec": "mp4a.40.2",
            "filesize": 4_000_000,
            "url": "https://rr2.googlevideo.com/videoplayback?itag=140",
        },
    ]
    formats = normalize_formats(raw)
    assert [f.format_id for f in formats] == ["299", "140"]

    hls_only = normalize_formats([raw[1]])
    assert [f.format_id for f in hls_only] == ["312"]


def test_youtube_international_handle_decoding_and_audio_preference() -> None:
    from xakumedia.downloader.manager import DownloadManager
    from xakumedia.models.media import MediaFormatInfo, MediaItem
    from xakumedia.providers.platforms.youtube import YouTubeProvider
    from xakumedia.sources.rescan import infer_source_identity

    yt = YouTubeProvider()
    opts = yt._base_opts()
    assert opts["extractor_args"]["youtube"]["player_client"] == ["default", "android_vr"]

    cn_cls = yt.classify("https://www.youtube.com/@%E4%B8%AD%E6%96%87%E6%B5%8B%E8%AF%95")
    assert cn_cls.author_hint == "中文测试"
    assert cn_cls.title_hint == "中文测试"

    plat, author = infer_source_identity("https://www.youtube.com/@%E1%9E%81%E1%9F%92%E1%9E%98%E1%9F%82%E1%9E%9A")
    assert plat == "Youtube"
    assert author == "ខ្មែរ"

    item = MediaItem(
        source_url="https://www.youtube.com/shorts/abc",
        original_url="https://www.youtube.com/shorts/abc",
        media_type=MediaType.VIDEO,
        available_formats=[
            MediaFormatInfo(
                format_id="137",
                container="mp4",
                video_codec="avc1.640028",
                audio_codec=None,
                height=1080,
                width=1920,
                requires_merge=True,
                url="https://example.com/137.mp4",
            ),
            MediaFormatInfo(
                format_id="251-drc",
                container="webm",
                video_codec=None,
                audio_codec="opus",
                filesize_bytes=3_500_000,
                url="https://example.com/251drc.webm",
            ),
            MediaFormatInfo(
                format_id="251",
                container="webm",
                video_codec=None,
                audio_codec="opus",
                filesize_bytes=3_400_000,
                url="https://example.com/251.webm",
            ),
            MediaFormatInfo(
                format_id="140",
                container="m4a",
                video_codec=None,
                audio_codec="mp4a.40.2",
                filesize_bytes=3_450_000,
                url="https://example.com/140.m4a",
            ),
        ],
    )
    dm = DownloadManager()
    audio = dm._best_audio_format(item, target_container="mp4")
    assert audio is not None
    assert audio.format_id == "251"


def test_normalize_formats_keeps_progressive_mp4_with_unknown_codecs() -> None:
    """Progressive HTTPS MP4s with vcodec=None/acodec=None (e.g. Pornhub) must be kept over HLS."""
    raw = [
        {
            "format_id": "sb0",
            "ext": "mhtml",
            "protocol": "mhtml",
            "vcodec": None,
            "acodec": None,
            "url": "https://cdn.example.com/storyboard.mhtml",
        },
        {
            "format_id": "720p",
            "ext": "mp4",
            "protocol": "https",
            "height": 720,
            "vcodec": None,
            "acodec": None,
            "url": "https://cdn.example.com/720p.mp4",
        },
        {
            "format_id": "hls-1739",
            "ext": "mp4",
            "protocol": "m3u8_native",
            "height": 720,
            "width": 1280,
            "vcodec": "avc1.64001f",
            "acodec": "mp4a.40.2",
            "url": "https://cdn.example.com/hls/720p/index.m3u8",
        },
        {
            "format_id": "1080p",
            "ext": "mp4",
            "protocol": "https",
            "height": 1080,
            "vcodec": None,
            "acodec": None,
            "url": "https://cdn.example.com/1080p.mp4",
        },
    ]

    formats = normalize_formats(raw)
    assert [f.format_id for f in formats] == ["1080p", "720p"]
    assert all(f.is_direct_stream and not f.requires_merge for f in formats)
