"""Milestone 4 tests: per-scan manifest caching, parallel tab enum, and parallel rescan."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import patch

from xakumedia.core.config import default_config
from xakumedia.db import MediaRepository
from xakumedia.downloader.library import LibraryLookupContext, annotate_items, record_download
from xakumedia.models.media import MediaItem, MediaType
from xakumedia.models.post import ScanOptions
from xakumedia.models.source import IncrementalScanResult, SavedSource
from xakumedia.providers.ytdlp import YtDlpProvider
from xakumedia.sources.rescan import rescan_all_sources


def _make_item(idx: int) -> MediaItem:
    return MediaItem(
        id=f"m4-{idx}",
        source_url="https://example.com/u/alice",
        original_url=f"https://cdn.example.com/{idx}.jpg",
        post_url=f"https://example.com/u/alice/post/{idx}",
        author="alice",
        media_type=MediaType.IMAGE,
        provider="direct",
        provider_media_id=f"pid-{idx}",
    )


def test_library_lookup_context_single_walk_and_live_refresh(tmp_path: Path) -> None:
    dl_root = tmp_path / "dl"
    moved = dl_root / "Moved" / "Videos"
    moved.mkdir(parents=True)
    saved_item = _make_item(999)
    saved_file = moved / "saved.jpg"
    saved_file.write_bytes(b"ok")

    with patch.object(default_config, "download_dir", dl_root):
        record_download(saved_item, saved_file)
        ctx = LibraryLookupContext(base_dir=dl_root)
        walk_calls = 0

        from xakumedia.downloader import library as lib_mod

        orig_discover = lib_mod._discover_manifest_dirs

        def counting_discover(base_dir=None, max_depth=5):
            nonlocal walk_calls
            walk_calls += 1
            return orig_discover(base_dir, max_depth=max_depth)

        with patch.object(lib_mod, "_discover_manifest_dirs", side_effect=counting_discover):
            for i in range(50):
                annotate_items([_make_item(i)], context=ctx)
        assert walk_calls == 1

        # Simulate mid-scan concurrent download updating destination folder manifest
        live_item = _make_item(42)
        target_dir = dl_root / "Others" / "alice" / "Images"
        target_dir.mkdir(parents=True, exist_ok=True)
        live_file = target_dir / "alice-img-1.jpg"
        live_file.write_bytes(b"live")
        record_download(live_item, live_file)

        probe = _make_item(42)
        annotate_items([probe], context=ctx)
        assert probe.library_status == "downloaded"


def test_ytdlp_parallel_tab_enumeration_preserves_order() -> None:
    provider = YtDlpProvider()
    active = 0
    peak_active = 0
    lock = threading.Lock()

    def fake_enum(self_arg, enum_opts, enum_url):
        nonlocal active, peak_active
        with lock:
            active += 1
            peak_active = max(peak_active, active)
        time.sleep(0.1)
        with lock:
            active -= 1
        tag = enum_url.rsplit("/", 1)[-1]
        return {
            "entries": [
                {
                    "id": f"{tag}_id_1",
                    "url": f"https://www.youtube.com/watch?v={tag}123456",
                    "title": f"{tag} item",
                }
            ]
        }

    emitted_ids: list[str] = []

    def fake_hydrate(self_arg, entries, hydrate_opts, limit, cancel_event, warn, src, opts):
        from xakumedia.providers.base import make_media_item, make_post

        for e in entries:
            emitted_ids.append(e["id"])
            item = make_media_item(
                provider="ytdlp",
                source_url=src,
                media_url=e["url"],
                media_type=MediaType.VIDEO,
                post_id=e["id"],
                provider_media_id=e["id"],
            )
            yield make_post(
                provider="ytdlp",
                source_url=src,
                post_key=e["id"],
                provider_post_id=e["id"],
                author="example",
                title=e["title"],
                media_items=[item],
            )

    with (
        patch.object(YtDlpProvider, "_candidate_cookie_paths", return_value=[]),
        patch.object(YtDlpProvider, "_enumerate_tab", fake_enum),
        patch.object(YtDlpProvider, "_hydrate_entries", fake_hydrate),
    ):
        posts = list(
            provider.iter_posts(
                "https://www.youtube.com/@example",
                ScanOptions(max_posts=10),
                cancel_event=threading.Event(),
            )
        )

    assert peak_active >= 2
    assert [p.provider_post_id for p in posts] == [
        "videos_id_1",
        "shorts_id_1",
        "streams_id_1",
    ]


def test_rescan_all_sources_parallel_cross_host_and_serialized_same_host(tmp_path: Path) -> None:
    repo = MediaRepository(tmp_path / "rescan.db")
    repo.save_source(SavedSource(id="s1", url="https://alpha.example.com/u1", title="A1"))
    repo.save_source(SavedSource(id="s2", url="https://alpha.example.com/u2", title="A2"))
    repo.save_source(SavedSource(id="s3", url="https://beta.example.com/u3", title="B3"))

    alpha_active = 0
    alpha_peak = 0
    global_active = 0
    global_peak = 0
    lock = threading.Lock()

    def fake_rescan(src: SavedSource, repository=None):
        nonlocal alpha_active, alpha_peak, global_active, global_peak
        is_alpha = "alpha.example.com" in src.url
        with lock:
            global_active += 1
            global_peak = max(global_peak, global_active)
            if is_alpha:
                alpha_active += 1
                alpha_peak = max(alpha_peak, alpha_active)
        time.sleep(0.1)
        with lock:
            global_active -= 1
            if is_alpha:
                alpha_active -= 1
        return IncrementalScanResult(
            source=src,
            total_found=1,
            new_items=[],
            existing_items=[],
            new_item_count=1 if src.id != "s2" else 0,
            scanned_at="2026-01-01T00:00:00Z",
        )

    with patch("xakumedia.sources.rescan.incremental_rescan_source", side_effect=fake_rescan):
        summary = rescan_all_sources(repository=repo, max_workers=3)

    assert summary.sources_checked == 3
    assert summary.total_items_found == 3
    assert summary.total_new_items == 2
    assert alpha_peak == 1
    assert global_peak >= 2


def test_scan_manager_only_new_filters_downloaded_and_skipped(tmp_path: Path) -> None:
    """ScanOptions(only_new=True) drops already downloaded/skipped items during discovery."""
    from xakumedia.models.media import MediaItem, MediaType
    from xakumedia.models.post import Post, ProviderCapabilities, ScanOptions
    from xakumedia.models.url import ClassifiedUrl, UrlCategory
    from xakumedia.providers.base import BaseProvider
    from xakumedia.scanning.manager import ScanManager

    repo = MediaRepository(tmp_path / "only_new.db")

    posts_fixture = [
        Post(
            id="p-old-dl",
            provider="mock",
            source_url="https://example.com/u",
            author="u",
            media_items=[
                MediaItem(
                    id="m-dl",
                    original_url="https://cdn.example.com/dl.jpg",
                    media_type=MediaType.IMAGE,
                    source_url="https://example.com/u",
                    provider="mock",
                    provider_media_id="dl1",
                    post_id="p-old-dl",
                )
            ],
        ),
        Post(
            id="p-old-skip",
            provider="mock",
            source_url="https://example.com/u",
            author="u",
            media_items=[
                MediaItem(
                    id="m-skip",
                    original_url="https://cdn.example.com/skip.jpg",
                    media_type=MediaType.IMAGE,
                    source_url="https://example.com/u",
                    provider="mock",
                    provider_media_id="skip1",
                    post_id="p-old-skip",
                )
            ],
        ),
        Post(
            id="p-new",
            provider="mock",
            source_url="https://example.com/u",
            author="u",
            media_items=[
                MediaItem(
                    id="m-new",
                    original_url="https://cdn.example.com/new.mp4",
                    media_type=MediaType.VIDEO,
                    source_url="https://example.com/u",
                    provider="mock",
                    provider_media_id="new1",
                    post_id="p-new",
                )
            ],
        ),
    ]

    class _MockProvider(BaseProvider):
        name = "mock"
        capabilities = ProviderCapabilities(provider="mock", label="Mock")

        @classmethod
        def match(cls, url: str) -> bool:
            return "example.com" in url

        def classify(self, url: str) -> ClassifiedUrl:
            return ClassifiedUrl(raw_url=url, normalized_url=url, category=UrlCategory.CHANNEL)

        def iter_posts(self, url, options, cancel_event, **kwargs):
            yield from posts_fixture

    def fake_annotate(items, context=None):
        del context
        for item in items:
            if item.id == "m-dl":
                item.library_status = "downloaded"
            elif item.id == "m-skip":
                item.library_status = "skipped"
            else:
                item.library_status = None

    mgr = ScanManager(repository=repo, max_workers=1)
    try:
        with (
            patch("xakumedia.scanning.manager.resolve_provider", return_value=_MockProvider()),
            patch(
                "xakumedia.scanning.manager.provider_capabilities",
                return_value=ProviderCapabilities(provider="mock", label="Mock"),
            ),
            patch("xakumedia.downloader.library.annotate_items", side_effect=fake_annotate),
        ):
            started = mgr.start("https://example.com/u", ScanOptions(only_new=True))
            job_id = started["job_id"]
            deadline = time.monotonic() + 5.0
            snap = mgr.get(job_id)
            while snap["status"] in ("queued", "running") and time.monotonic() < deadline:
                time.sleep(0.05)
                snap = mgr.get(job_id)

        assert snap["status"] == "completed"
        assert [p["id"] for p in snap["posts"]] == ["p-new"]
        assert snap["progress"]["posts_discovered"] == 1
        assert snap["progress"]["media_discovered"] == 1
        assert snap["progress"]["duplicates_skipped"] == 2
    finally:
        mgr.shutdown(wait=True)
