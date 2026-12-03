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


def test_default_scan_ignores_favorite_cache(tmp_path: Path) -> None:
    repo = MediaRepository(db_path=tmp_path / "test.db")
    url = "https://www.tiktok.com/@creator"
    repo.save_source(
        SavedSource(
            id="src-1",
            url=url,
            title="Creator",
            platform="TikTok",
            is_favorite=True,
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
            assert getattr(options, "_favorite_cache_ctx", None) is None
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

    # Even with only_new=True, default Scan Media does not use/populate Favorite cache
    snap = _run_scan(
        repo,
        url,
        ScanOptions(only_new=True, use_favorite_cache=False),
        _Provider(),
        fake_annotate,
    )
    assert snap["status"] == "completed"
    assert len(seen_in_provider) == 10
    src = repo.get_source("src-1")
    assert src is not None
    assert src.last_favorite_scan_at is None
    assert src.favorite_cache_count == 0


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
