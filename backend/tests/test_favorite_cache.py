"""Tests for the Favorites-only SQLite incremental rescan cache."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from xakumedia.db.repository import MediaRepository
from xakumedia.models.media import MediaItem, MediaType
from xakumedia.models.post import Post, ProviderCapabilities, ScanOptions
from xakumedia.models.source import SavedSource
from xakumedia.models.url import ClassifiedUrl, UrlCategory
from xakumedia.providers.base import BaseProvider, StageProgressTracker
from xakumedia.providers.ytdlp import YtDlpProvider
from xakumedia.scanning.favorite_cache import (
    canonical_source_cache_key,
    is_ephemeral_story_expired,
)
from xakumedia.scanning.manager import ScanManager


def _make_media_post(
    post_id: str,
    *,
    author: str = "creator",
    source_url: str = "https://www.tiktok.com/@creator",
    is_story: bool = False,
) -> Post:
    mid = f"m-{post_id}"
    url = (
        f"https://www.facebook.com/stories/123/{post_id}/"
        if is_story
        else f"https://www.tiktok.com/@{author}/video/{post_id}"
    )
    extra = {"story_id": post_id} if is_story else {}
    return Post(
        id=post_id,
        provider="mock",
        provider_post_id=post_id,
        source_url=source_url,
        post_url=url,
        author=author,
        media_items=[
            MediaItem(
                id=mid,
                source_url=source_url,
                original_url=f"https://cdn.example.com/{post_id}.mp4",
                media_type=MediaType.VIDEO,
                provider="mock",
                provider_media_id=mid,
                post_id=post_id,
                post_url=url,
                metadata_extra=extra,
            )
        ],
        metadata_extra=extra,
    )


def _run_scan(
    repo: MediaRepository,
    url: str,
    options: ScanOptions,
    provider: BaseProvider,
    annotate_fn,
):
    mgr = ScanManager(repository=repo, max_workers=1)
    try:
        with (
            patch("xakumedia.scanning.manager.resolve_provider", return_value=provider),
            patch(
                "xakumedia.scanning.manager.provider_capabilities",
                return_value=ProviderCapabilities(provider="mock", label="Mock"),
            ),
            patch("xakumedia.downloader.library.annotate_items", side_effect=annotate_fn),
        ):
            started = mgr.start(url, options)
            job_id = started["job_id"]
            deadline = time.monotonic() + 5.0
            snap = mgr.get(job_id)
            while snap["status"] in ("queued", "running") and time.monotonic() < deadline:
                time.sleep(0.02)
                snap = mgr.get(job_id)
            return snap
    finally:
        mgr.shutdown(wait=True)


def test_canonical_source_cache_key_unifies_variants() -> None:
    assert (
        canonical_source_cache_key("https://m.facebook.com/profile.php?id=100065861130788&sk=reels")
        == "https://facebook.com/profile.php?id=100065861130788"
    )
    assert (
        canonical_source_cache_key("https://www.tiktok.com/@nich1246/")
        == "https://tiktok.com/@nich1246"
    )


def test_universal_scan_cache_preserves_full_normal_scan_and_speeds_only_new(
    tmp_path: Path,
) -> None:
    repo = MediaRepository(db_path=tmp_path / "test.db")
    url = "https://www.tiktok.com/@creator"
    repo.save_source(
        SavedSource(
            id="src-1",
            url=url,
            title="Creator",
            platform="TikTok",
            is_favorite=False,
        )
    )

    posts = [_make_media_post(f"700000{i}") for i in range(10)]
    seen_in_provider: list[str] = []

    class _Provider(BaseProvider):
        name = "mock"
        capabilities = ProviderCapabilities(provider="mock", label="Mock")

        @classmethod
        def match(cls, candidate: str) -> bool:
            return True

        def classify(self, candidate: str) -> ClassifiedUrl:
            return ClassifiedUrl(
                raw_url=candidate, normalized_url=candidate, category=UrlCategory.CHANNEL
            )

        def iter_posts(self, candidate, options, cancel_event, on_total=None, **kwargs):
            tracker = StageProgressTracker([("posts", 100.0)], on_total, options=options)
            state = SimpleNamespace(posts_emitted=0, media_count=0)

            def _gen():
                for p in posts:
                    seen_in_provider.append(p.id)
                    state.posts_emitted += 1
                    yield p

            yield from tracker.track("posts", _gen(), state)

    def fake_annotate(items, context=None):
        for item in items:
            item.library_status = "downloaded"

    # 1. Normal scan (only_new=False): crawls full feed without early-stop, shows all
    #    10 posts, AND populates favorite_scan_cache so repeat only_new scans are fast.
    snap_full = _run_scan(
        repo,
        url,
        ScanOptions(only_new=False, use_favorite_cache=False),
        _Provider(),
        fake_annotate,
    )
    assert snap_full["status"] == "completed"
    assert len(seen_in_provider) == 10
    assert len(snap_full["posts"]) == 10
    src = repo.get_source("src-1")
    assert src is not None
    assert src.favorite_cache_count == 10

    # 2. Subsequent only_new=True scan uses the warm cache and early-stops after 6
    #    consecutive settled posts, emitting 0 posts instead of crawling all 10.
    seen_in_provider.clear()
    snap_new = _run_scan(
        repo,
        url,
        ScanOptions(only_new=True, use_favorite_cache=False),
        _Provider(),
        fake_annotate,
    )
    assert snap_new["status"] == "completed"
    assert len(seen_in_provider) == 6
    assert len(snap_new["posts"]) == 0


def test_favorite_cache_baseline_early_stop_and_pending_preservation(tmp_path: Path) -> None:
    repo = MediaRepository(db_path=tmp_path / "test.db")
    url = "https://www.tiktok.com/@creator"
    repo.save_source(
        SavedSource(
            id="src-fav-1",
            url=url,
            title="Creator",
            platform="TikTok",
            is_favorite=True,
        )
    )

    downloaded_ids = {f"{700000 + i}" for i in range(2, 10)}  # 8 settled posts
    skipped_ids: set[str] = set()
    walked_pages: list[str] = []

    class _Provider(BaseProvider):
        name = "mock"
        capabilities = ProviderCapabilities(provider="mock", label="Mock")

        def __init__(self, feed: list[Post]) -> None:
            self.feed = feed

        @classmethod
        def match(cls, candidate: str) -> bool:
            return True

        def classify(self, candidate: str) -> ClassifiedUrl:
            return ClassifiedUrl(
                raw_url=candidate, normalized_url=candidate, category=UrlCategory.CHANNEL
            )

        def iter_posts(self, candidate, options, cancel_event, on_total=None, **kwargs):
            tracker = StageProgressTracker([("posts", 100.0)], on_total, options=options)
            state = SimpleNamespace(posts_emitted=0, media_count=0)

            def _gen():
                for p in self.feed:
                    walked_pages.append(p.id)
                    state.posts_emitted += 1
                    yield p

            yield from tracker.track("posts", _gen(), state)

    def fake_annotate(items, context=None):
        for item in items:
            pid = (item.post_id or "").strip()
            if pid in downloaded_ids:
                item.library_status = "downloaded"
            elif pid in skipped_ids:
                item.library_status = "skipped"
            else:
                item.library_status = None

    # Day 1 feed: top pending 700001, settled 700002..700009, bottom pending 700010, older settled
    day1_feed = [_make_media_post(f"{700000 + i}") for i in range(1, 15)]
    downloaded_ids.update({f"{700000 + i}" for i in range(11, 15)})

    snap1 = _run_scan(
        repo,
        url,
        ScanOptions(only_new=True, use_favorite_cache=True),
        _Provider(day1_feed),
        fake_annotate,
    )
    assert snap1["status"] == "completed"
    assert [p["id"] for p in snap1["posts"]] == ["700001", "700010"]
    assert len(walked_pages) == 14  # Uncached 1st scan crawled full feed

    src1 = repo.get_source("src-fav-1")
    assert src1 is not None
    assert src1.last_favorite_scan_at is not None
    assert src1.favorite_cache_count == 14
    cache_ctx = repo.get_favorite_cache_state(url)
    assert cache_ctx.is_post_settled(_make_media_post("700000")) is False

    # Between scans: user downloaded 700001, ignored 700010, and creator uploaded 700000 at top
    downloaded_ids.add("700001")
    walked_pages.clear()
    day2_feed = [_make_media_post("700000")] + day1_feed

    snap2 = _run_scan(
        repo,
        url,
        ScanOptions(only_new=True, use_favorite_cache=True),
        _Provider(day2_feed),
        fake_annotate,
    )
    assert snap2["status"] == "completed"
    # Provider stopped after 6 consecutive settled items, skipping 700007..700014
    assert walked_pages == ["700000", "700001", "700002", "700003", "700004", "700005", "700006"]
    # UI gets brand new 700000 AND yesterday's still-unhandled 700010 from cache
    assert [p["id"] for p in snap2["posts"]] == ["700000", "700010"]

    # Clearing cache restores baseline behavior
    cleared = repo.clear_favorite_cache(url)
    assert cleared >= 14
    src_cleared = repo.get_source("src-fav-1")
    assert src_cleared is not None
    assert src_cleared.last_favorite_scan_at is None
    assert src_cleared.favorite_cache_count == 0


def test_ephemeral_story_expiration_helper() -> None:
    story_post = _make_media_post("999888777", is_story=True)
    recent = (datetime.now(UTC) - timedelta(hours=4)).isoformat()
    old = (datetime.now(UTC) - timedelta(hours=30)).isoformat()
    assert is_ephemeral_story_expired(story_post, recent) is False
    assert is_ephemeral_story_expired(story_post, old) is True


def test_ytdlp_warm_cache_skips_hydrating_settled_entries(tmp_path: Path) -> None:
    repo = MediaRepository(db_path=tmp_path / "test.db")
    url = "https://www.youtube.com/@creator/videos"
    repo.save_favorite_cache_results(
        url,
        "yt_dlp",
        settled_entries=[
            (f"vid_{i}", "video", [f"vid_{i}", f"yt:video:vid_{i}"])
            for i in range(2, 12)
        ],
        pending_entries=[],
        mark_initialized=True,
    )
    fav_ctx = repo.get_favorite_cache_state(url)
    assert fav_ctx.has_warm_cache is True

    hydrated_ids: list[str] = []
    provider = YtDlpProvider()

    def fake_enumerate(_opts, _enum_url):
        old_entries = [
            {"id": f"vid_{i}", "url": f"https://www.youtube.com/watch?v=vid_{i}"}
            for i in range(2, 12)
        ]
        return {
            "entries": [
                {"id": "vid_0", "url": "https://www.youtube.com/watch?v=vid_0"},
                {"id": "vid_1", "url": "https://www.youtube.com/watch?v=vid_1"},
            ]
            + old_entries
        }

    def fake_hydrate(entries, *_args, **_kwargs):
        for entry in entries:
            hydrated_ids.append(entry["id"])
            yield _make_media_post(entry["id"], source_url=url)

    opts = ScanOptions(only_new=True, use_favorite_cache=True)
    opts._favorite_cache_ctx = fav_ctx

    with (
        patch.object(provider, "_enumerate_tab", side_effect=fake_enumerate),
        patch.object(provider, "_hydrate_entries", side_effect=fake_hydrate),
        patch.object(provider, "_candidate_cookie_paths", return_value=[None]),
    ):
        emitted = list(provider.iter_posts(url, opts, threading.Event()))

    assert hydrated_ids == ["vid_0", "vid_1"]
    assert [p.id for p in emitted] == ["vid_0", "vid_1"]


def test_tiktok_direct_streaming_handles_videos_slides_empty_gaps_and_cache(
    tmp_path: Path,
) -> None:
    from xakumedia.providers.platforms.tiktok import TikTokProvider

    repo = MediaRepository(db_path=tmp_path / "tt_direct.db")
    url = "https://www.tiktok.com/@creator"
    repo.save_favorite_cache_results(
        url,
        "ytdlp",
        settled_entries=[
            (f"77000{i}", "video", [f"77000{i}"]) for i in range(1, 8)
        ],
        pending_entries=[],
        mark_initialized=True,
    )
    fav_ctx = repo.get_favorite_cache_state(url)

    class _FakeTikTokExt:
        _API_BASE_URL = "https://www.tiktok.com/api/post/item_list/"

        def __init__(self) -> None:
            self.calls = 0

        def _build_web_query(self, sec_uid: str, cursor: int) -> dict[str, str]:
            return {"secUid": sec_uid, "cursor": str(cursor)}

        def _parse_aweme_video_web(
            self, aweme: dict, webpage_url: str, video_id: str, extract_flat: bool = False
        ) -> dict:
            if aweme["id"] == "7700999":  # restricted streamless video
                return {
                    "id": video_id,
                    "formats": [{"url": "https://cdn.example.com/a.mp3", "acodec": "mp3"}],
                    "uploader": "creator",
                }
            return {
                "id": video_id,
                "formats": [
                    {
                        "format_id": "h264_1080p",
                        "url": f"https://cdn.example.com/{video_id}.mp4",
                        "ext": "mp4",
                        "vcodec": "h264",
                        "acodec": "aac",
                        "width": 1080,
                        "height": 1920,
                    }
                ],
                "uploader": "creator",
                "duration": 12,
                "timestamp": 1764700000,
            }

        def _download_json(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return {
                    "hasMorePrevious": True,
                    "itemList": [
                        {
                            "id": "7700000",
                            "createTime": 1764700000,
                            "author": {"uniqueId": "creator"},
                            "video": {"duration": 12, "playAddr": "https://cdn.example.com/v.mp4"},
                        },
                        {
                            "id": "7700999",  # streamless restricted video -> must skip cleanly
                            "createTime": 1764699000,
                            "author": {"uniqueId": "creator"},
                            "video": {"duration": 37, "playAddr": "", "downloadAddr": ""},
                        },
                        {
                            "id": "7700888",
                            "createTime": 1764698000,
                            "author": {"uniqueId": "creator"},
                            "imagePost": {
                                "images": [
                                    {
                                        "imageWidth": 1080,
                                        "imageHeight": 1440,
                                        "imageURL": {
                                            "urlList": ["https://cdn.example.com/slide1.jpeg"]
                                        },
                                    }
                                ]
                            },
                        },
                    ]
                    + [
                        {
                            "id": f"77000{i}",
                            "createTime": 1764690000 - i * 100,
                            "author": {"uniqueId": "creator"},
                            "video": {"duration": 10, "playAddr": "https://cdn.example.com/old.mp4"},
                        }
                        for i in range(1, 8)
                    ],
                }
            return {"hasMorePrevious": True, "itemList": []}

    fake_ext = _FakeTikTokExt()

    class _FakeYDL:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def close(self) -> None:
            pass

        @property
        def cookiejar(self):
            return None

        def get_info_extractor(self, _name: str):
            return fake_ext

    provider = TikTokProvider()
    opts = ScanOptions(
        include_images=True,
        include_videos=True,
        only_new=True,
        use_favorite_cache=True,
    )
    opts._favorite_cache_ctx = fav_ctx

    with (
        patch("xakumedia.providers.ytdlp.yt_dlp.YoutubeDL", _FakeYDL),
        patch.object(
            provider,
            "_resolve_tiktok_profile_meta",
            return_value=("12345", "MS4wLjABAAAA", 20, False),
        ),
        patch.object(provider, "_iter_tiktok_stories", return_value=iter(())),
        patch.object(provider, "_tiktok_image_post") as mock_gdl_fallback,
        patch.object(provider, "_extract_single_info") as mock_single_hydrate,
        patch.object(provider, "_candidate_cookie_paths", return_value=[None]),
    ):
        posts = list(provider.iter_posts(url, opts, threading.Event()))

    assert [p.provider_post_id for p in posts] == ["7700000", "7700888"]
    assert fake_ext.calls == 1  # Stopped immediately on warm cache without fetching empty page 2
    mock_gdl_fallback.assert_not_called()
    mock_single_hydrate.assert_not_called()

    # Without warm cache, 4 consecutive empty pages stop cleanly instead of looping to 2016
    fake_empty_ext = _FakeTikTokExt()
    fake_empty_ext.calls = 1  # Return empty itemList from call 1 onward
    with (
        patch("xakumedia.providers.ytdlp.yt_dlp.YoutubeDL", _FakeYDL),
        patch.object(
            fake_empty_ext,
            "_download_json",
            return_value={"hasMorePrevious": True, "itemList": []},
        ) as mock_dl,
        patch.object(_FakeYDL, "get_info_extractor", return_value=fake_empty_ext),
        patch.object(
            provider,
            "_resolve_tiktok_profile_meta",
            return_value=("12345", "MS4wLjABAAAA", None, False),
        ),
        patch.object(provider, "_iter_tiktok_stories", return_value=iter(())),
        patch.object(provider, "_candidate_cookie_paths", return_value=[None]),
    ):
        empty_posts = list(
            provider.iter_posts(
                url,
                ScanOptions(include_images=True, include_videos=True),
                threading.Event(),
            )
        )
    assert empty_posts == []
    assert mock_dl.call_count == 4


def test_tiktok_playable_www_formats_promoted_over_webapp_prime() -> None:
    raw_item = {
        "id": "7700999",
        "video": {
            "width": 1080,
            "height": 1920,
            "bitrateInfo": [
                {
                    "CodecType": "h265_hvc1",
                    "Bitrate": 1600000,
                    "PlayAddr": {
                        "Width": 1080,
                        "Height": 1920,
                        "DataSize": 2400000,
                        "UrlList": [
                            "https://v16-webapp-prime.tiktok.com/video/tos/1080",
                            "https://www.tiktok.com/aweme/v1/play/?file_id=hevc1080",
                        ],
                    },
                },
                {
                    "CodecType": "h264",
                    "Bitrate": 850000,
                    "PlayAddr": {
                        "Width": 576,
                        "Height": 1024,
                        "DataSize": 1200000,
                        "UrlList": [
                            "https://v16-webapp-prime.tiktok.com/video/tos/540",
                            "https://www.tiktok.com/aweme/v1/play/?file_id=h264_540",
                        ],
                    },
                },
            ],
        },
    }
    parsed_info = {
        "formats": [
            {
                "format_id": "bytevc1_1080p",
                "url": "https://v16-webapp-prime.tiktok.com/video/tos/1080",
                "vcodec": "h265",
                "height": 1920,
            },
            {
                "format_id": "h264_540p",
                "url": "https://v16-webapp-prime.tiktok.com/video/tos/540",
                "vcodec": "h264",
                "height": 1024,
            },
        ]
    }
    post_url = "https://www.tiktok.com/@creator/video/7700999"

    YtDlpProvider._inject_tiktok_playable_formats(
        parsed_info,
        raw_item,
        post_url,
        cookie_hdr="tt_chain_token=abc123",
    )

    formats = parsed_info["formats"]
    assert formats[0]["format_id"].startswith("tt_play_")
    assert formats[0]["url"].startswith("https://www.tiktok.com/aweme/v1/play/")
    assert parsed_info["url"] == "https://www.tiktok.com/aweme/v1/play/?file_id=h264_540"
    assert parsed_info["http_headers"]["Cookie"] == "tt_chain_token=abc123"
    assert parsed_info["http_headers"]["Referer"] == post_url
    webapp_fmts = [f for f in formats if "webapp-prime.tiktok.com" in f["url"]]
    assert all(f["preference"] == -50 for f in webapp_fmts)


def test_favorite_cache_seeded_from_db_downloads_and_manifests(tmp_path: Path) -> None:
    from xakumedia.downloader.library import (
        LibraryLookupContext,
        collect_manifest_settled_for_source,
        record_skipped,
    )
    from xakumedia.models.queue import DownloadTask, TaskStatus

    db_path = tmp_path / "seeded.db"
    repo = MediaRepository(db_path)
    source_url = "https://www.tiktok.com/@creator"
    repo.save_source(
        SavedSource(
            id="src-seed",
            url=source_url,
            title="Creator",
            platform="tiktok",
            is_favorite=True,
        )
    )
    repo.save_favorite_cache_results(
        source_url,
        "ytdlp",
        settled_entries=[],
        pending_entries=[],
        mark_initialized=True,
    )

    # 1. Complete single-item video recorded only in SQLite download_tasks
    downloaded_post = _make_media_post("7001001", source_url=source_url)
    downloaded_post.provider_post_id = "7001001"
    downloaded_post.media_items[0].provider_media_id = "tt:post:7001001"

    # 2. Skipped video recorded in folder manifest only
    skipped_post = _make_media_post("7001002", source_url=source_url)
    skipped_post.provider_post_id = "7001002"
    skipped_post.media_items[0].provider_media_id = "tt:post:7001002"

    # 3. Partial 2-item carousel where ONLY item 0 is downloaded in DB -> post must NOT settle
    carousel_post = Post(
        id="post-carousel-7001003",
        provider="ytdlp",
        provider_post_id="7001003",
        source_url=source_url,
        post_url="https://www.tiktok.com/@creator/photo/7001003",
        author="creator",
        media_items=[
            MediaItem(
                id="m-carousel-0",
                source_url=source_url,
                media_type=MediaType.IMAGE,
                title="slide 0",
                author="creator",
                original_url="https://cdn.example.com/slide0.jpg",
                provider="ytdlp",
                provider_media_id="7001003:0",
                post_id="post-carousel-7001003",
                post_url="https://www.tiktok.com/@creator/photo/7001003",
                attachment_index=0,
            ),
            MediaItem(
                id="m-carousel-1",
                source_url=source_url,
                media_type=MediaType.IMAGE,
                title="slide 1",
                author="creator",
                original_url="https://cdn.example.com/slide1.jpg",
                provider="ytdlp",
                provider_media_id="7001003:1",
                post_id="post-carousel-7001003",
                post_url="https://www.tiktok.com/@creator/photo/7001003",
                attachment_index=1,
            ),
        ],
    )

    scan_id = repo.create_scan(
        ClassifiedUrl(
            raw_url=source_url,
            normalized_url=source_url,
            category=UrlCategory.CHANNEL,
        ),
        provider="ytdlp",
    )
    repo.save_scan_posts(scan_id, [(downloaded_post, 0), (carousel_post, 1)])
    repo.save_download_task(
        DownloadTask(
            id="task-single",
            media_item=downloaded_post.media_items[0],
            status=TaskStatus.COMPLETED,
        )
    )
    repo.save_download_task(
        DownloadTask(
            id="task-partial-carousel",
            media_item=carousel_post.media_items[0],
            status=TaskStatus.COMPLETED,
        )
    )

    manifest_dir = tmp_path / "downloads" / "tiktok" / "creator" / "video"
    manifest_dir.mkdir(parents=True, exist_ok=True)
    with patch("xakumedia.downloader.library.default_config.download_dir", tmp_path / "downloads"):
        with patch(
            "xakumedia.downloader.layout.destination_directory",
            return_value=manifest_dir,
        ):
            record_skipped([skipped_post.media_items[0]])

        lib_ctx = LibraryLookupContext(base_dir=tmp_path / "downloads")
        m_ids, m_posts = collect_manifest_settled_for_source(source_url, context=lib_ctx)
        fav_ctx = repo.get_favorite_cache_state(
            source_url,
            manifest_identities=m_ids,
            manifest_post_keys=m_posts,
        )

    assert fav_ctx.has_warm_cache
    assert fav_ctx.is_settled("7001001")
    assert fav_ctx.is_settled("7001002")
    assert not fav_ctx.is_settled("7001003")


def test_x_stream_warm_favorite_cache_early_stops() -> None:
    from xakumedia.providers.gallerydl import _DiscoveryState
    from xakumedia.providers.platforms.x import XProvider
    from xakumedia.scanning.favorite_cache import FavoriteEarlyStopContext

    source_url = "https://x.com/creator"
    fav_ctx = FavoriteEarlyStopContext(
        source_key=canonical_source_cache_key(source_url),
        initialized=True,
        settled_keys={f"900{i}" for i in range(8)},
    )
    provider = XProvider()
    opts = ScanOptions(include_images=True, include_videos=True, use_favorite_cache=True)
    opts._favorite_cache_ctx = fav_ctx
    state = _DiscoveryState(options=opts)

    sample_posts = [_make_media_post(f"901{i}", source_url=source_url) for i in range(1)] + [
        _make_media_post(f"900{i}", source_url=source_url) for i in range(8)
    ]
    raw_tweets = [{"rest_id": p.id} for p in sample_posts]
    idx_iter = iter(sample_posts)

    with patch.object(
        provider,
        "_build_post_from_tweet",
        side_effect=lambda *a, **kw: next(idx_iter),
    ):
        emitted = list(
            provider._consume_tweet_stream(
                raw_tweets,
                source_url=source_url,
                target_handle="creator",
                strict_author=False,
                options=opts,
                cancel_event=threading.Event(),
                on_page=None,
                state=state,
                seen_tweet_ids=set(),
            )
        )

    assert len(emitted) == 1
    assert emitted[0].provider_post_id == "9010"
    assert getattr(fav_ctx, "_enumerated_with_cache", False) is True
