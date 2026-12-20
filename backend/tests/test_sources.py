"""Unit tests for Saved Sources, Incremental Rescan, and differential discovery."""

from pathlib import Path
from unittest.mock import patch

import pytest

from xakumedia.db.repository import MediaRepository
from xakumedia.models.media import MediaItem, MediaType
from xakumedia.models.source import IncrementalScanResult, RescanAllSummary, SavedSource
from xakumedia.models.url import ClassifiedUrl, UrlCategory
from xakumedia.server.dispatcher import RpcDispatcher
from xakumedia.server.protocol import JsonRpcRequest
from xakumedia.sources.rescan import incremental_rescan_source, rescan_all_sources


@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    """Create a temporary database path for sources tests."""
    return tmp_path / "test_sources.db"


@pytest.fixture
def repo(temp_db: Path) -> MediaRepository:
    """Instantiate MediaRepository on isolated temp database."""
    return MediaRepository(temp_db)


def test_saved_source_model() -> None:
    source = SavedSource(
        id="src-123",
        url="https://artstation.com/artist/projects",
        title="Artist Portfolio",
        platform="artstation",
        category="gallery",
        tags=["3d", "character"],
    )
    assert source.id == "src-123"
    assert source.platform == "artstation"
    assert "3d" in source.tags
    assert source.last_item_count == 0


def test_saved_sources_repository_crud(repo: MediaRepository) -> None:
    source = SavedSource(
        id="src-1",
        url="https://youtube.com/@techchannel",
        title="Tech Reviews Channel",
        platform="youtube",
        category="channel",
        author="TechGuru",
        tags=["tech", "video"],
    )
    saved = repo.save_source(source)
    assert saved.id == "src-1"
    assert saved.title == "Tech Reviews Channel"

    # Get by ID
    retrieved = repo.get_source("src-1")
    assert retrieved is not None
    assert retrieved.url == "https://youtube.com/@techchannel"
    assert retrieved.author == "TechGuru"
    assert "video" in retrieved.tags

    # Get by URL
    by_url = repo.get_source_by_url("https://youtube.com/@techchannel")
    assert by_url is not None
    assert by_url.id == "src-1"

    # Update stats
    repo.update_source_scan_stats("src-1", 42, "2026-10-24T12:00:00Z")
    updated = repo.get_source("src-1")
    assert updated.last_item_count == 42
    assert updated.last_scanned_at == "2026-10-24T12:00:00Z"

    # List & filter by tag
    source2 = SavedSource(
        id="src-2",
        url="https://deviantart.com/animeartist",
        title="Anime Illustrations",
        platform="deviantart",
        tags=["anime", "art"],
    )
    repo.save_source(source2)

    all_sources = repo.list_saved_sources()
    assert len(all_sources) == 2

    anime_sources = repo.list_saved_sources(tag="anime")
    assert len(anime_sources) == 1
    assert anime_sources[0].id == "src-2"

    # Delete
    deleted = repo.delete_saved_source("src-1")
    assert deleted is True
    assert repo.get_source("src-1") is None
    assert len(repo.list_saved_sources()) == 1


def test_incremental_rescan_differential_discovery(repo: MediaRepository) -> None:
    source = SavedSource(
        id="src-art",
        url="https://example.com/gallery/art",
        title="Concept Art",
        platform="example",
        category="gallery",
    )
    repo.save_source(source)

    # Media items: item1 is known from earlier scan, item2 is brand new
    item1 = MediaItem(
        id="item-old-1",
        source_url="https://example.com/gallery/art/old1",
        media_type=MediaType.IMAGE,
        title="Old Item 1",
        original_url="https://cdn.example.com/old1.jpg",
    )
    item2 = MediaItem(
        id="item-new-2",
        source_url="https://example.com/gallery/art/new2",
        media_type=MediaType.IMAGE,
        title="Brand New Item 2",
        original_url="https://cdn.example.com/new2.jpg",
    )

    # Seed initial scan with item1 so it becomes a known item
    classified = ClassifiedUrl(
        raw_url=source.url,
        normalized_url=source.url,
        category=UrlCategory.GALLERY,
    )
    repo.save_scan_result(classified, [item1])

    # Verify item1 is known
    known = repo.get_known_item_urls_for_source(source.url)
    assert item1.original_url in known

    # Mock scan_source_url returning both item1 (existing) and item2 (new)
    with patch(
        "xakumedia.sources.rescan.scan_source_url",
        return_value=(classified, [item1, item2]),
    ):
        result: IncrementalScanResult = incremental_rescan_source(source, repository=repo)

        assert result.total_found == 2
        assert result.new_item_count == 1
        assert len(result.new_items) == 1
        assert result.new_items[0].id == "item-new-2"
        assert len(result.existing_items) == 1
        assert result.existing_items[0].id == "item-old-1"
        assert result.source.last_item_count == 2


def test_rescan_all_sources(repo: MediaRepository) -> None:
    s1 = SavedSource(
        id="s1",
        url="https://example.com/feed1",
        title="Feed 1",
    )
    s2 = SavedSource(
        id="s2",
        url="https://example.com/feed2",
        title="Feed 2",
    )
    repo.save_source(s1)
    repo.save_source(s2)

    item = MediaItem(
        id="item-x",
        source_url="https://example.com/item_x",
        media_type=MediaType.IMAGE,
        original_url="https://cdn.example.com/x.jpg",
    )
    classified = ClassifiedUrl(
        raw_url="https://example.com/feed",
        normalized_url="https://example.com/feed",
        category=UrlCategory.GALLERY,
    )

    with patch(
        "xakumedia.sources.rescan.scan_source_url",
        return_value=(classified, [item]),
    ):
        summary: RescanAllSummary = rescan_all_sources(repository=repo)
        assert summary.sources_checked == 2
        assert summary.total_items_found == 2
        assert summary.total_new_items == 2
        assert len(summary.results) == 2


def test_dispatcher_source_endpoints(repo: MediaRepository) -> None:
    dispatcher = RpcDispatcher(repository=repo)

    # 1. save_source
    req = JsonRpcRequest(
        id="1",
        method="save_source",
        params={
            "id": "disp-src-1",
            "url": "https://artstation.com/coolartist",
            "title": "Cool Artist",
            "platform": "artstation",
            "tags": ["concept", "mecha"],
        },
    )
    res = dispatcher.dispatch(req)
    assert res.error is None
    assert res.result["source"]["id"] == "disp-src-1"
    assert res.result["source"]["title"] == "Cool Artist"

    # 2. get_saved_sources
    req = JsonRpcRequest(id="2", method="get_saved_sources")
    res = dispatcher.dispatch(req)
    assert res.error is None
    assert res.result["count"] == 1
    assert res.result["sources"][0]["id"] == "disp-src-1"

    # 3. get_source
    req = JsonRpcRequest(id="3", method="get_source", params={"source_id": "disp-src-1"})
    res = dispatcher.dispatch(req)
    assert res.error is None
    assert res.result["source"]["title"] == "Cool Artist"

    # 4. rescan_source (mocked)
    item = MediaItem(
        id="item-art-1",
        source_url="https://artstation.com/coolartist/artwork1",
        media_type=MediaType.IMAGE,
        original_url="https://cdn.artstation.com/img1.jpg",
    )
    classified = ClassifiedUrl(
        raw_url="https://artstation.com/coolartist",
        normalized_url="https://artstation.com/coolartist",
        category=UrlCategory.GALLERY,
    )

    with patch(
        "xakumedia.sources.rescan.scan_source_url",
        return_value=(classified, [item]),
    ):
        req = JsonRpcRequest(id="4", method="rescan_source", params={"source_id": "disp-src-1"})
        res = dispatcher.dispatch(req)
        assert res.error is None
        assert res.result["result"]["new_item_count"] == 1
        assert res.result["result"]["total_found"] == 1

    # 5. delete_saved_source
    req = JsonRpcRequest(
        id="5",
        method="delete_saved_source",
        params={"source_id": "disp-src-1"},
    )
    res = dispatcher.dispatch(req)
    assert res.error is None
    assert res.result["deleted"] is True


def test_enrich_source_metadata_infers_identity_and_uses_cached_pfp(repo: MediaRepository) -> None:
    from xakumedia.sources.rescan import enrich_source_metadata

    item = MediaItem(
        id="pfp-seed",
        source_url="https://www.tiktok.com/@xakuraii",
        media_type=MediaType.VIDEO,
        author="xakuraii",
        thumbnail_url="https://cdn.example.com/avatar.jpg",
        original_url="https://cdn.example.com/v.mp4",
    )
    classified = ClassifiedUrl(
        raw_url="https://www.tiktok.com/@xakuraii",
        normalized_url="https://www.tiktok.com/@xakuraii",
        category=UrlCategory.CHANNEL,
    )
    repo.save_scan_result(classified, [item])

    src = SavedSource(
        id="src-pfp",
        url="https://www.tiktok.com/@xakuraii",
        title="https://www.tiktok.com/@xakuraii",
    )
    enriched = enrich_source_metadata(src, repository=repo, fetch_remote=False)

    assert enriched.platform == "Tiktok"
    assert enriched.author == "xakuraii"
    assert enriched.title == "@xakuraii"
    assert enriched.thumbnail_url == "https://cdn.example.com/avatar.jpg"


def test_get_saved_sources_repairs_bad_queue_avatars_and_gallery_author(
    repo: MediaRepository,
) -> None:
    classified = ClassifiedUrl(
        raw_url="https://www.facebook.com/zerm.mer",
        normalized_url="https://www.facebook.com/zerm.mer",
        category=UrlCategory.GALLERY,
    )
    bad_queue_item = MediaItem(
        id="bad-queue-1",
        source_url="https://www.facebook.com/zerm.mer",
        media_type=MediaType.IMAGE,
        author="gallery",
        thumbnail_url="https://www.facebook.com/zerm.mer/photos",
        original_url="https://www.facebook.com/zerm.mer/photos",
    )
    real_img_item = MediaItem(
        id="real-img-1",
        source_url="https://www.facebook.com/zerm.mer",
        media_type=MediaType.IMAGE,
        author="zerm.mer",
        thumbnail_url=None,
        original_url="https://scontent.xx.fbcdn.net/v/t39.30808-6/photo.jpg",
    )
    repo.save_scan_result(classified, [bad_queue_item, real_img_item])
    repo.save_source(
        SavedSource(
            id="src-fb-broken",
            url="https://www.facebook.com/zerm.mer",
            title="facebook.com",
            platform="Facebook",
            author="gallery",
            thumbnail_url="https://www.facebook.com/zerm.mer/photos",
        )
    )

    dispatcher = RpcDispatcher(repository=repo)
    res = dispatcher.dispatch(JsonRpcRequest(id="fix-1", method="get_saved_sources"))
    assert res.error is None
    src = res.result["sources"][0]
    assert src["author"] == "zerm.mer"
    assert src["title"] == "@zerm.mer"
    assert src["thumbnail_url"] == "https://scontent.xx.fbcdn.net/v/t39.30808-6/photo.jpg"


def test_tiktok_secuid_error_reports_clear_reason(monkeypatch) -> None:
    import threading

    from yt_dlp.utils import DownloadError

    from xakumedia.exceptions import MediaUnavailableError
    from xakumedia.providers.base import ScanOptions
    from xakumedia.providers.ytdlp import YtDlpProvider

    class _FakeYdl:
        def __init__(self, _opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url: str, download: bool = False):
            raise DownloadError(
                "ERROR: [tiktok:user] yuucy_21: Unable to extract secondary user ID."
            )

    monkeypatch.setattr("yt_dlp.YoutubeDL", _FakeYdl)
    provider = YtDlpProvider()
    try:
        list(
            provider.iter_posts(
                "https://www.tiktok.com/@yuucy_21",
                ScanOptions(max_posts=5),
                cancel_event=threading.Event(),
            )
        )
        raise AssertionError("Expected MediaUnavailableError")
    except MediaUnavailableError as exc:
        assert exc.details["reason"] == "tiktok_secuid_unavailable"
        assert exc.details["site"] == "tiktok"
        assert "@yuucy_21" in exc.message


def test_rescan_keeps_downloaded_library_when_creator_hides_or_deletes_posts(
    repo: MediaRepository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from xakumedia.core.config import default_config
    from xakumedia.downloader.library import record_download, scan_download_library
    from xakumedia.models.queue import DownloadTask, TaskStatus

    orig_dir = default_config.download_dir
    default_config.download_dir = tmp_path
    try:
        video_dir = tmp_path / "tiktok" / "creator_a" / "video"
        video_dir.mkdir(parents=True, exist_ok=True)
        local_file = video_dir / "creator_a_vdo_001.mp4"
        local_file.write_bytes(b"fake-mp4-data")

        item_old = MediaItem(
            id="old-vdo-1",
            source_url="https://www.tiktok.com/@creator_a",
            post_url="https://www.tiktok.com/@creator_a/video/111",
            original_url="https://www.tiktok.com/@creator_a/video/111",
            media_type=MediaType.VIDEO,
            provider="ytdlp",
            provider_media_id="111",
            title="Old video later hidden",
            author="creator_a",
        )
        source = SavedSource(
            id="src-creator-a",
            url="https://www.tiktok.com/@creator_a",
            title="@creator_a",
            platform="Tiktok",
        )
        repo.save_source(source)
        classified = ClassifiedUrl(
            raw_url=source.url,
            normalized_url=source.url,
            category=UrlCategory.CHANNEL,
            platform="tiktok",
        )
        repo.save_scan_result(classified, [item_old])
        repo.save_download_task(
            DownloadTask(
                id="task-old-1",
                media_item=item_old,
                status=TaskStatus.COMPLETED,
                destination_path=local_file,
            )
        )
        record_download(item_old, local_file)

        # Later, creator hides/deletes post 111 and uploads post 222 (or deletes all)
        item_new = MediaItem(
            id="new-vdo-2",
            source_url="https://www.tiktok.com/@creator_a",
            post_url="https://www.tiktok.com/@creator_a/video/222",
            original_url="https://www.tiktok.com/@creator_a/video/222",
            media_type=MediaType.VIDEO,
            provider="ytdlp",
            provider_media_id="222",
            title="Brand new video",
            author="creator_a",
        )
        with patch(
            "xakumedia.sources.rescan.scan_source_url",
            return_value=(classified, [item_new]),
        ):
            result = incremental_rescan_source(source, repository=repo)

        assert result.new_item_count == 1
        assert result.new_items[0].id == "new-vdo-2"

        # Old video remains on disk, in library manifest, and in SQLite history/tasks
        assert local_file.exists()
        lib_summary = scan_download_library(tmp_path)
        assert lib_summary["totals"]["downloaded"] == 1
        assert repo.get_download_task("task-old-1") is not None

        # Even if creator hides/deletes ALL videos later, rescan preserves existing library
        with patch(
            "xakumedia.sources.rescan.scan_source_url",
            return_value=(classified, []),
        ):
            empty_result = incremental_rescan_source(source, repository=repo)

        assert empty_result.total_found == 0
        assert local_file.exists()
        assert scan_download_library(tmp_path)["totals"]["downloaded"] == 1
        assert repo.get_download_task("task-old-1") is not None
    finally:
        default_config.download_dir = orig_dir


def test_scan_source_url_routes_tiktok_through_unified_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from xakumedia.models.post import Post
    from xakumedia.sources.rescan import scan_source_url

    sample_item = MediaItem(
        id="tt-item-1",
        source_url="https://www.tiktok.com/@creator_x",
        post_url="https://www.tiktok.com/@creator_x/video/999",
        original_url="https://www.tiktok.com/@creator_x/video/999",
        media_type=MediaType.VIDEO,
        provider="ytdlp",
        provider_media_id="999",
        title="Sample clip",
        author="creator_x",
    )
    sample_post = Post(
        id="tt-post-1",
        provider="ytdlp",
        source_url="https://www.tiktok.com/@creator_x",
        post_url="https://www.tiktok.com/@creator_x/video/999",
        author="creator_x",
        media_items=[sample_item],
    )

    class _FakeProvider:
        def classify(self, url: str) -> ClassifiedUrl:
            return ClassifiedUrl(
                raw_url=url,
                normalized_url=url,
                category=UrlCategory.CHANNEL,
                platform="tiktok",
            )

        def iter_posts(self, url: str, options: object, cancel_event: object):
            yield sample_post

    monkeypatch.setattr("xakumedia.sources.rescan.resolve_provider", lambda _u: _FakeProvider())
    classified, items = scan_source_url("https://www.tiktok.com/@creator_x")
    assert classified is not None
    assert classified.platform == "tiktok"
    assert [it.id for it in items] == ["tt-item-1"]


def test_tiktok_avatar_extraction_local_cache_and_rescan_refresh(
    repo: MediaRepository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import http.server
    import socketserver
    import threading

    from xakumedia.core.config import default_config
    from xakumedia.sources.avatars import (
        cache_avatar_image,
        extract_tiktok_profile_avatar_from_html,
        get_cached_avatar_path,
    )

    # 1. Extract TikTok avatar JSON payload safely
    html_sample = (
        '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">'
        '{"avatarLarger":"https:\\u002F\\u002Fcdn.example.com\\u002Ftt_avatar.jpg"}'
        "</script>"
    )
    extracted = extract_tiktok_profile_avatar_from_html(html_sample)
    assert extracted == "https://cdn.example.com/tt_avatar.jpg"

    # 2. Local HTTP server serving real PNG/JPEG bytes + 404 for expired
    jpg_bytes = b"\xff\xd8\xff\xe0" + b"0" * 64
    hits = {"avatar1": 0, "avatar2": 0}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/avatar1.jpg":
                hits["avatar1"] += 1
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpg_bytes)))
                self.end_headers()
                self.wfile.write(jpg_bytes)
                return
            if self.path == "/avatar2.jpg":
                hits["avatar2"] += 1
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpg_bytes)))
                self.end_headers()
                self.wfile.write(jpg_bytes)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args) -> None:
            return

    class _Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    srv = _Srv(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    orig_cache = default_config.cache_dir
    default_config.cache_dir = tmp_path / "cache"
    monkeypatch.setattr("xakumedia.sources.avatars.validate_url_security", lambda u, *a, **kw: u)
    try:
        src_url = "https://www.tiktok.com/@creator_avatar"
        cached1 = cache_avatar_image(src_url, f"{base}/avatar1.jpg")
        assert cached1 is not None and Path(cached1).is_file()
        assert hits["avatar1"] == 1

        # Second call reuses cache without hitting network
        cached_again = cache_avatar_image(src_url, f"{base}/avatar1.jpg")
        assert cached_again == cached1
        assert hits["avatar1"] == 1

        # Invalid/404 remote preserves existing healthy local cache cleanly
        fallback = cache_avatar_image(src_url, f"{base}/missing.jpg", force_refresh=True)
        assert fallback == cached1

        # Persist source + simulate expired remote refreshed during rescan
        source = repo.save_source(
            SavedSource(
                id="tt-av-1",
                url=src_url,
                title="@creator_avatar",
                platform="Tiktok",
                author="creator_avatar",
                thumbnail_url=f"{base}/avatar1.jpg",
            )
        )
        classified = ClassifiedUrl(
            raw_url=src_url,
            normalized_url=src_url,
            category=UrlCategory.CHANNEL,
            platform="Tiktok",
        )
        item = MediaItem(
            id="tt-item-av",
            source_url=src_url,
            original_url="https://cdn.example.com/v1.mp4",
            media_type=MediaType.VIDEO,
            author="creator_avatar",
            metadata_extra={"author_avatar": f"{base}/avatar2.jpg"},
        )
        with patch(
            "xakumedia.sources.rescan.scan_source_url",
            return_value=(classified, [item]),
        ):
            res = incremental_rescan_source(source, repository=repo)

        assert res.source.thumbnail_url == f"{base}/avatar2.jpg"
        assert res.source.cached_avatar_path is not None
        assert Path(res.source.cached_avatar_path).is_file()
        assert hits["avatar2"] == 1
        assert get_cached_avatar_path(src_url) == res.source.cached_avatar_path

        # Direct refresh_source_avatar RPC handles unavailable remote URL gracefully
        dispatcher = RpcDispatcher(repository=repo)
        monkeypatch.setattr(
            "xakumedia.sources.rescan._fetch_page_avatar",
            lambda _u: f"{base}/expired_404.jpg",
        )
        rpc_res = dispatcher.dispatch(
            JsonRpcRequest(
                id="av-ref",
                method="refresh_source_avatar",
                params={"source_id": "tt-av-1"},
            )
        )
        assert rpc_res.error is None
        assert rpc_res.result["source"]["id"] == "tt-av-1"
        assert Path(rpc_res.result["source"]["cached_avatar_path"]).is_file()

        # Saving a Facebook /reels or /photos URL stores canonical root profile URL
        monkeypatch.setattr(
            "xakumedia.providers.platforms.facebook.canonicalize_facebook_source_url",
            lambda _u, **_kw: ("https://www.facebook.com/slkemneakag66", "slkemneakag66", "NI CH"),
        )
        fb_save = dispatcher.dispatch(
            JsonRpcRequest(
                id="fb-save",
                method="save_source",
                params={"url": "https://www.facebook.com/slkemneakag66/reels"},
            )
        )
        assert fb_save.error is None
        assert fb_save.result["source"]["url"] == "https://www.facebook.com/slkemneakag66"
    finally:
        default_config.cache_dir = orig_cache
        srv.shutdown()
        srv.server_close()


def test_repair_saved_facebook_sources_merges_legacy_suffixes(repo: MediaRepository) -> None:
    """Legacy suffixed Facebook saved rows canonicalize and merge duplicates cleanly."""
    from xakumedia.sources.rescan import repair_saved_facebook_sources

    repo.save_source(
        SavedSource(
            id="fb-dup-1",
            url="https://www.facebook.com/61557041364418",
            title="Creator",
            platform="Facebook",
            author="61557041364418",
            tags=["keep"],
            last_item_count=5,
        )
    )
    repo.save_source(
        SavedSource(
            id="fb-dup-2",
            url="https://www.facebook.com/61557041364418/reels",
            title="Creator Reels",
            platform="Facebook",
            author="61557041364418",
            tags=["reels"],
            last_item_count=12,
        )
    )
    repo.save_source(
        SavedSource(
            id="fb-sub-3",
            url="https://www.facebook.com/sampleprofile/photos_by",
            title="Sample Profile",
            platform="Facebook",
        )
    )
    repaired_count = repair_saved_facebook_sources(repo, fetch_remote=False)
    assert repaired_count == 2
    merged_root = repo.get_source_by_url("https://www.facebook.com/61557041364418")
    assert merged_root is not None
    assert merged_root.last_item_count == 12
    assert set(merged_root.tags) == {"keep", "reels"}
    assert repo.get_source("fb-dup-2") is None
    assert repo.get_source("fb-sub-3").url == "https://www.facebook.com/sampleprofile"


def test_tiktok_cover_rejected_and_metadata_avatar_used(repo: MediaRepository) -> None:
    from xakumedia.sources.avatars import is_likely_video_cover_url
    from xakumedia.sources.rescan import enrich_source_metadata

    video_cover = "https://p16-sign-sg.tiktokcdn.com/tos-alisg-p-0037/abc~tplv-noop.image"
    real_avatar = (
        "https://p16-sign-sg.tiktokcdn.com/tos-alisg-avt-0068/"
        "xyz~tplv-tiktokx-cropcenter:1080:1080.jpeg"
    )
    assert is_likely_video_cover_url(video_cover) is True
    assert is_likely_video_cover_url(real_avatar) is False

    item = MediaItem(
        id="tt-item-1",
        original_url="https://www.tiktok.com/@dorybbi/video/123",
        media_type=MediaType.VIDEO,
        source_url="https://www.tiktok.com/@dorybbi",
        author="dorybbi",
        thumbnail_url=video_cover,
        metadata_extra={"author_avatar": real_avatar},
    )
    repo.save_scan_result(
        ClassifiedUrl(
            raw_url="https://www.tiktok.com/@dorybbi",
            normalized_url="https://www.tiktok.com/@dorybbi",
            category=UrlCategory.CHANNEL,
        ),
        [item],
    )

    saved = SavedSource(
        id="tt-src-1",
        url="https://www.tiktok.com/@dorybbi",
        title="@dorybbi",
        platform="Tiktok",
        author="dorybbi",
        thumbnail_url=video_cover,
    )
    enriched = enrich_source_metadata(saved, repo, fetch_remote=False)
    assert enriched.thumbnail_url == real_avatar


def test_fetch_profile_avatar_never_sends_facebook_cookies(
    repo: MediaRepository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from xakumedia.auth.models import CookieProfileRecord
    from xakumedia.db import default_repository
    from xakumedia.sources.avatars import fetch_profile_avatar_url

    cookie_file = tmp_path / "fb_cookie.txt"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n.facebook.com\tTRUE\t/\tTRUE\t0\tc_user\t123456\n",
        encoding="utf-8",
    )
    repo.save_cookie_profile(
        CookieProfileRecord(
            id="fb-ck-1",
            domain="facebook.com",
            browser="manual",
            cookie_file_path=str(cookie_file),
            cookie_count=1,
        )
    )
    monkeypatch.setattr(
        default_repository,
        "get_cookie_profile_for_domain",
        repo.get_cookie_profile_for_domain,
    )

    captured_cookies: list[dict[str, str]] = []

    class FakeClient:
        def __init__(self, *, cookies=None, **kwargs) -> None:
            _ = kwargs
            captured_cookies.append(dict(cookies or {}))

        def __enter__(self):
            return self

        def __exit__(self, *args) -> bool:
            return False

        def get(self, url: str):
            return type(
                "Resp",
                (),
                {
                    "status_code": 200,
                    "headers": {"content-type": "text/html"},
                    "url": url,
                    "text": '<meta property="og:image" content="https://cdn.example.com/av.jpg">',
                },
            )()

    with patch("xakumedia.sources.avatars.httpx.Client", FakeClient):
        avatar_url = fetch_profile_avatar_url("https://www.facebook.com/slkemneakag66")

    assert avatar_url == "https://cdn.example.com/av.jpg"
    assert captured_cookies == [{}]


def test_save_source_preserves_and_caches_chosen_tiktok_video_or_image_thumbnail(
    repo: MediaRepository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from xakumedia.core.config import default_config
    from xakumedia.sources.avatars import prefetch_missing_avatars_async

    monkeypatch.setattr(default_config, "data_dir", tmp_path)
    chosen_cover = "https://p16-sign-sg.tiktokcdn.com/tos-alisg-p-0037/video_cover~tplv-noop.image"
    profile_default = "https://p16-sign-sg.tiktokcdn.com/tos-alisg-avt-0068/default_pfp.jpeg"

    class FakeImgClient:
        def __init__(self, **kwargs) -> None:
            _ = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args) -> bool:
            return False

        def get(self, url: str):
            assert url == chosen_cover
            return type(
                "Resp",
                (),
                {
                    "status_code": 200,
                    "headers": {"content-type": "image/jpeg"},
                    "content": b"\xff\xd8\xff\xe0" + b"0" * 64,
                },
            )()

    dispatcher = RpcDispatcher(repository=repo)
    with (
        patch("xakumedia.sources.avatars.httpx.Client", FakeImgClient),
        patch("xakumedia.sources.rescan._fetch_page_avatar", return_value=profile_default),
        patch("xakumedia.sources.avatars.fetch_profile_avatar_url", return_value=profile_default),
    ):
        res = dispatcher.dispatch(
            JsonRpcRequest(
                id="save-tt-chosen",
                method="save_source",
                params={
                    "url": "https://www.tiktok.com/@creator_chosen",
                    "title": "@creator_chosen",
                    "author": "creator_chosen",
                    "thumbnail_url": chosen_cover,
                },
            )
        )
        assert res.error is None
        saved_src = res.result["source"]
        assert saved_src["thumbnail_url"] == chosen_cover
        assert saved_src["cached_avatar_path"]
        assert Path(saved_src["cached_avatar_path"]).is_file()

        # Listing saved sources & prefetching must NEVER overwrite the cached video/image avatar
        # with the creator's default TikTok profile picture.
        listed = dispatcher.dispatch(
            JsonRpcRequest(id="list-tt", method="get_saved_sources", params={})
        )
        assert listed.error is None
        src_row = next(s for s in listed.result["sources"] if s["url"].endswith("@creator_chosen"))
        assert src_row["thumbnail_url"] == chosen_cover
        prefetch_missing_avatars_async([repo.get_source(src_row["id"])], repository=repo)
        assert repo.get_source(src_row["id"]).thumbnail_url == chosen_cover


def test_saved_source_favorite_toggle_and_numeric_fb_identity(repo: MediaRepository) -> None:
    """Favorites persist cleanly via RPC and numeric profile.php URLs display ID safely."""
    from xakumedia.server.dispatcher import RpcDispatcher
    from xakumedia.server.protocol import JsonRpcRequest
    from xakumedia.sources.rescan import enrich_source_metadata, infer_source_identity

    platform, author = infer_source_identity(
        "https://www.facebook.com/profile.php?id=100065861130788"
    )
    assert platform == "Facebook"
    assert author == "100065861130788"

    id_only = SavedSource(
        id="fb-id-only",
        url="https://www.facebook.com/profile.php?id=100065861130788",
        title="https://www.facebook.com/profile.php?id=100065861130788",
    )
    enriched = enrich_source_metadata(id_only, repo, fetch_remote=False)
    assert enriched.url == "https://www.facebook.com/100065861130788"
    assert enriched.author == "100065861130788"
    assert enriched.title == "100065861130788"

    saved = repo.save_source(enriched)
    assert saved.is_favorite is False

    dispatcher = RpcDispatcher(repository=repo)
    fav_on = dispatcher.dispatch(
        JsonRpcRequest(
            id="fav-1",
            method="set_source_favorite",
            params={"source_id": saved.id, "is_favorite": True},
        )
    )
    assert fav_on.error is None
    assert fav_on.result["source"]["is_favorite"] is True

    # Re-saving same URL without explicit is_favorite must not erase favorite status.
    resaved = repo.save_source(
        SavedSource(
            id="fb-id-only-new",
            url="https://www.facebook.com/100065861130788",
            title="100065861130788",
            is_favorite=False,
        )
    )
    assert resaved.is_favorite is True

    fav_off = dispatcher.dispatch(
        JsonRpcRequest(
            id="fav-2",
            method="set_source_favorite",
            params={"source_id": saved.id, "is_favorite": False},
        )
    )
    assert fav_off.error is None
    assert fav_off.result["source"]["is_favorite"] is False


def test_invalidate_cached_avatar_removes_files_and_metadata(tmp_path: Path) -> None:
    from xakumedia.sources.avatars import (
        avatar_cache_key,
        get_cached_avatar_path,
        invalidate_cached_avatar,
    )

    source_url = "https://www.tiktok.com/@creator"
    key = avatar_cache_key(source_url)
    img = tmp_path / f"{key}.jpg"
    meta = tmp_path / f"{key}.json"
    img.write_bytes(b"\xff\xd8\xff\xe0test-jpg")
    meta.write_text('{"remote_url": "https://cdn.example.com/old.jpg"}', encoding="utf-8")

    assert get_cached_avatar_path(source_url, cache_dir=tmp_path) == str(img)
    invalidate_cached_avatar(source_url, cache_dir=tmp_path)
    assert not img.exists()
    assert not meta.exists()
    assert get_cached_avatar_path(source_url, cache_dir=tmp_path) is None


def test_save_source_with_explicit_thumbnail_invalidates_stale_avatar_and_returns_immediately(
    repo: MediaRepository,
    tmp_path: Path,
) -> None:
    from xakumedia.sources.avatars import avatar_cache_key

    source_url = "https://www.instagram.com/artist_one/"
    dispatcher = RpcDispatcher(repository=repo)
    repo.save_source(
        SavedSource(
            id="src-avatar-1",
            url=source_url,
            title="Artist One",
            platform="Instagram",
            thumbnail_url="https://cdn.example.com/old-avatar.jpg",
        )
    )

    avatar_dir = tmp_path / "avatars"
    avatar_dir.mkdir(parents=True, exist_ok=True)
    key = avatar_cache_key(source_url)
    old_img = avatar_dir / f"{key}.jpg"
    old_meta = avatar_dir / f"{key}.json"
    old_img.write_bytes(b"\xff\xd8\xff\xe0old-bytes")
    old_meta.write_text(
        '{"remote_url": "https://cdn.example.com/old-avatar.jpg"}',
        encoding="utf-8",
    )

    new_thumb = "https://cdn.example.com/new-avatar.jpg"
    async_calls: list[tuple[str, str | None, bool]] = []

    with (
        patch("xakumedia.sources.avatars._avatar_dir", return_value=avatar_dir),
        patch(
            "xakumedia.sources.avatars.cache_avatar_image_async",
            side_effect=lambda src, img_url, force_refresh=False, repository=None: (
                async_calls.append((src.url, img_url, force_refresh))
            ),
        ),
        patch("xakumedia.sources.rescan._fetch_page_avatar") as mock_remote,
    ):
        res = dispatcher.dispatch(
            JsonRpcRequest(
                id="save-new-avatar",
                method="save_source",
                params={
                    "url": source_url,
                    "title": "Artist One",
                    "thumbnail_url": new_thumb,
                },
            )
        )

    assert res.error is None
    src_data = res.result["source"]
    assert src_data["thumbnail_url"] == new_thumb
    assert src_data["cached_avatar_path"] is None
    assert not old_img.exists()
    assert not old_meta.exists()
    assert not mock_remote.called
    assert async_calls == [(source_url, new_thumb, True)]


def test_source_collections_repository_and_rpc_lifecycle(repo: MediaRepository) -> None:
    s_tt = repo.save_source(
        SavedSource(
            id="src-col-tt",
            url="https://www.tiktok.com/@gamer_one",
            title="Gamer One",
            platform="Tiktok",
            is_favorite=True,
        )
    )
    s_yt = repo.save_source(
        SavedSource(
            id="src-col-yt",
            url="https://www.youtube.com/@gamer_yt",
            title="Gamer YT",
            platform="Youtube",
            is_favorite=False,
        )
    )
    s_x = repo.save_source(
        SavedSource(
            id="src-col-x",
            url="https://x.com/gamer_x",
            title="Gamer X",
            platform="X",
            is_favorite=True,
        )
    )

    dispatcher = RpcDispatcher(repository=repo)

    # Create named cross-platform folder wrapping TikTok + YouTube users
    create_res = dispatcher.dispatch(
        JsonRpcRequest(
            id="col-1",
            method="create_source_collection",
            params={
                "name": "Gaming Creators",
                "color": "emerald",
                "source_ids": [s_tt.id, s_yt.id, "non-existent-id"],
            },
        )
    )
    assert create_res.error is None
    col = create_res.result["collection"]
    assert col["name"] == "Gaming Creators"
    assert col["color"] == "emerald"
    assert col["source_ids"] == [s_tt.id, s_yt.id]
    assert col["member_count"] == 2
    assert col["favorite_count"] == 1

    # Duplicate name raises cleanly unless merge_if_exists=True
    with pytest.raises(ValueError, match="already exists"):
        repo.create_source_collection("  gaming   creators ", source_ids=[s_x.id])

    # Add another favorite user via RPC
    add_res = dispatcher.dispatch(
        JsonRpcRequest(
            id="col-2",
            method="add_sources_to_collection",
            params={"collection_id": col["id"], "source_ids": [s_x.id]},
        )
    )
    assert add_res.error is None
    assert add_res.result["collection"]["source_ids"] == [s_tt.id, s_yt.id, s_x.id]
    assert add_res.result["collection"]["favorite_count"] == 2

    # Sources carry collection_ids back
    listed_sources = {s.id: s for s in repo.list_saved_sources()}
    assert col["id"] in listed_sources[s_tt.id].collection_ids
    assert col["id"] in listed_sources[s_x.id].collection_ids

    # Rename & recolor
    rename_res = dispatcher.dispatch(
        JsonRpcRequest(
            id="col-3",
            method="update_source_collection",
            params={"collection_id": col["id"], "name": "Top Gamers", "color": "cyan"},
        )
    )
    assert rename_res.error is None
    assert rename_res.result["collection"]["name"] == "Top Gamers"
    assert rename_res.result["collection"]["color"] == "cyan"

    # Remove single member leaves others intact and keeps saved source itself
    rem_res = dispatcher.dispatch(
        JsonRpcRequest(
            id="col-4",
            method="remove_sources_from_collection",
            params={"collection_id": col["id"], "source_ids": [s_yt.id]},
        )
    )
    assert rem_res.error is None
    assert rem_res.result["collection"]["source_ids"] == [s_tt.id, s_x.id]
    assert repo.get_source(s_yt.id) is not None

    # Deleting a collection deletes only the folder, keeping creators intact
    del_res = dispatcher.dispatch(
        JsonRpcRequest(
            id="col-5",
            method="delete_source_collection",
            params={"collection_id": col["id"]},
        )
    )
    assert del_res.error is None
    assert del_res.result["deleted"] is True
    assert repo.list_source_collections() == []
    assert repo.get_source(s_tt.id) is not None
    assert repo.get_source(s_x.id) is not None


def test_nested_source_collections_cycle_guard_and_promote_on_delete(
    repo: MediaRepository,
) -> None:
    s1 = repo.save_source(
        SavedSource(
            id="src-nest-1",
            url="https://www.tiktok.com/@nested_one",
            title="Nested One",
            platform="Tiktok",
            is_favorite=True,
        )
    )
    dispatcher = RpcDispatcher(repository=repo)

    root = repo.create_source_collection("Media Root", color="blue")
    child = dispatcher.dispatch(
        JsonRpcRequest(
            id="nest-1",
            method="create_source_collection",
            params={
                "name": "3D Art",
                "parent_id": root.id,
                "source_ids": [s1.id],
            },
        )
    ).result["collection"]
    grandchild = repo.create_source_collection("Blender Sculpt", parent_id=child["id"])

    assert child["parent_id"] == root.id
    assert grandchild.parent_id == child["id"]

    # Reject moving parent inside itself or a descendant subfolder
    with pytest.raises(ValueError, match="itself"):
        repo.update_source_collection(root.id, parent_id=root.id, update_parent=True)
    with pytest.raises(ValueError, match="subfolders"):
        repo.update_source_collection(root.id, parent_id=grandchild.id, update_parent=True)

    # Deleting middle folder promotes grandchild up (keeps grandchild under root.id)
    assert repo.delete_source_collection(child["id"]) is True
    promoted = repo.get_source_collection(grandchild.id)
    assert promoted is not None
    assert promoted.parent_id == root.id

    # Explicit move to root (parent_id=None) works cleanly
    moved = dispatcher.dispatch(
        JsonRpcRequest(
            id="nest-2",
            method="update_source_collection",
            params={"collection_id": grandchild.id, "parent_id": None},
        )
    ).result["collection"]
    assert moved["parent_id"] is None

    # Multi-pick child_ids wraps multiple folders on create and syncs on update
    f_a = repo.create_source_collection("Thailand Girls")
    f_b = repo.create_source_collection("Japan Girls")
    f_c = repo.create_source_collection("Korea Girls")

    wrapper = dispatcher.dispatch(
        JsonRpcRequest(
            id="nest-3",
            method="create_source_collection",
            params={"name": "Girls Hub", "child_ids": [f_a.id, f_b.id]},
        )
    ).result["collection"]
    assert repo.get_source_collection(f_a.id).parent_id == wrapper["id"]
    assert repo.get_source_collection(f_b.id).parent_id == wrapper["id"]

    # Syncing child_ids replaces f_b with f_c cleanly (promoting f_b back to root)
    dispatcher.dispatch(
        JsonRpcRequest(
            id="nest-4",
            method="update_source_collection",
            params={"collection_id": wrapper["id"], "child_ids": [f_a.id, f_c.id]},
        )
    )
    assert repo.get_source_collection(f_a.id).parent_id == wrapper["id"]
    assert repo.get_source_collection(f_b.id).parent_id is None
    assert repo.get_source_collection(f_c.id).parent_id == wrapper["id"]


def test_infer_source_identity_maps_arbitrary_and_adult_sites_to_others() -> None:
    from xakumedia.sources.rescan import infer_source_identity

    # 5 main platforms remain distinct
    assert infer_source_identity("https://www.youtube.com/@creator")[0] == "Youtube"
    assert infer_source_identity("https://x.com/creator")[0] == "X"
    assert infer_source_identity("https://www.tiktok.com/@creator")[0] == "Tiktok"
    assert infer_source_identity("https://www.facebook.com/creator")[0] == "Facebook"
    assert infer_source_identity("https://www.instagram.com/creator/")[0] == "Instagram"

    # Arbitrary web/adult/gallery sites all map cleanly into Others
    for url in (
        "https://sexy.pixibb.com/dongeuran-arrest-restraint-189-photos/",
        "https://www.pornhub.com/model/someone",
        "https://www.xvideos.com/profiles/someone",
        "https://example.org/photos/set-1",
    ):
        platform, author = infer_source_identity(url)
        assert platform == "Others"
        assert author
