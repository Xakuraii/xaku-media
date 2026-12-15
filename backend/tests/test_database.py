"""Unit tests for SQLite database schema, connections, and repository layer."""

from pathlib import Path

import pytest

from xakumedia.db.connection import get_db_connection, get_db_session
from xakumedia.db.repository import MediaRepository
from xakumedia.db.schema import CURRENT_SCHEMA_VERSION, get_current_version, init_schema
from xakumedia.models.media import MediaFormatInfo, MediaItem, MediaType
from xakumedia.models.queue import DownloadTask, TaskStatus
from xakumedia.models.url import ClassifiedUrl, UrlCategory
from xakumedia.providers.base import make_media_item, make_post
from xakumedia.server.dispatcher import RpcDispatcher
from xakumedia.server.protocol import JsonRpcRequest


@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    """Create a temporary sqlite database path for isolated test execution."""
    return tmp_path / "test_xakumedia.db"


@pytest.fixture
def repo(temp_db: Path) -> MediaRepository:
    """Instantiate MediaRepository against an isolated temporary database."""
    return MediaRepository(temp_db)


def test_schema_initialization(temp_db: Path) -> None:
    """Verify that init_schema creates all tables and sets the current schema version."""
    conn = get_db_connection(temp_db)
    try:
        init_schema(conn)
        assert get_current_version(conn) == CURRENT_SCHEMA_VERSION == 12

        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {row[0] for row in cursor.fetchall()}

        expected_tables = {
            "schema_version",
            "scan_history",
            "media_items",
            "scan_history_items",
            "download_tasks",
            "app_preferences",
            "cookie_profiles",
            "domain_headers",
            "saved_sources",
            "source_collections",
            "source_collection_items",
            "smart_collections",
            "smart_collection_categories",
            "smart_collection_sources",
            "smart_media_assets",
            "smart_media_fingerprints",
            "smart_collection_items",
            "smart_duplicate_groups",
            "smart_duplicate_group_members",
            "smart_review_decisions",
            "smart_scan_sessions",
            "smart_storage_operations",
            "posts",
            "scan_history_posts",
            "favorite_scan_cache",
        }
        assert expected_tables.issubset(tables)

        cursor.execute("SELECT name FROM sqlite_master WHERE type='index'")
        indexes = {row[0] for row in cursor.fetchall()}
        expected_indexes = {
            "idx_scan_history_items_media_id",
            "idx_download_tasks_media_id",
            "idx_media_items_author",
            "idx_download_tasks_updated_at",
            "idx_saved_sources_favorite",
            "idx_fav_cache_source_state",
        }
        assert expected_indexes.issubset(indexes)
    finally:
        conn.close()


def test_connection_pragmas(temp_db: Path) -> None:
    """Verify performance and foreign key pragmas on new connections."""
    conn = get_db_connection(temp_db)
    try:
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys")
        assert cursor.fetchone()[0] == 1

        cursor.execute("PRAGMA journal_mode")
        assert cursor.fetchone()[0].lower() == "wal"
    finally:
        conn.close()


def test_session_rollback_on_error(temp_db: Path) -> None:
    """Verify that get_db_session rolls back uncommitted changes on exceptions."""
    conn = get_db_connection(temp_db)
    init_schema(conn)
    conn.close()

    with pytest.raises(RuntimeError):
        with get_db_session(temp_db) as s:
            s.execute(
                "INSERT INTO app_preferences (key, value) VALUES ('test_key', 'test_val')"
            )
            raise RuntimeError("Forced error inside transaction")

    with get_db_session(temp_db) as s:
        cursor = s.execute("SELECT value FROM app_preferences WHERE key = 'test_key'")
        assert cursor.fetchone() is None


def test_save_and_query_scan_history(repo: MediaRepository) -> None:
    """Verify saving scan events and reconstructing items from history."""
    classified = ClassifiedUrl(
        raw_url="https://example.com/gallery/art123",
        normalized_url="https://example.com/gallery/art123",
        category=UrlCategory.GALLERY,
        platform="portfolio",
        domain="example.com",
        title_hint="Cyberpunk City",
        author_hint="artist_neo",
        is_supported=True,
    )

    item1 = MediaItem(
        source_url="https://example.com/gallery/art123",
        media_type=MediaType.IMAGE,
        title="Cyberpunk City - 1",
        author="artist_neo",
        thumbnail_url="https://example.com/thumb1.jpg",
        original_url="https://example.com/img1.jpg",
        width=1920,
        height=1080,
        available_formats=[
            MediaFormatInfo(format_id="orig", container="jpg", width=1920, height=1080)
        ],
    )
    item2 = MediaItem(
        source_url="https://example.com/gallery/art123",
        media_type=MediaType.IMAGE,
        title="Cyberpunk City - 2",
        author="artist_neo",
        thumbnail_url="https://example.com/thumb2.jpg",
        original_url="https://example.com/img2.jpg",
        width=2560,
        height=1440,
    )

    scan_id = repo.save_scan_result(classified, [item1, item2])
    assert scan_id is not None

    history = repo.get_scan_history(limit=10)
    assert len(history) == 1
    assert history[0]["id"] == scan_id
    assert history[0]["domain"] == "example.com"
    assert history[0]["item_count"] == 2
    assert history[0]["title_hint"] == "Cyberpunk City"
    assert history[0]["preview_thumbnail"] == "https://example.com/thumb1.jpg"

    scan_items = repo.get_scan_items(scan_id)
    assert len(scan_items) == 2
    assert scan_items[0].title == "Cyberpunk City - 1"
    assert scan_items[0].width == 1920
    assert scan_items[1].height == 1440


def test_clear_scan_history(repo: MediaRepository) -> None:
    """Verify clearing single scan events vs full history wipe."""
    classified = ClassifiedUrl(
        raw_url="https://test.com/img.jpg",
        normalized_url="https://test.com/img.jpg",
        category=UrlCategory.DIRECT_IMAGE,
    )
    item = MediaItem(
        source_url="https://test.com/img.jpg",
        media_type=MediaType.IMAGE,
        original_url="https://test.com/img.jpg",
    )
    scan_id = repo.save_scan_result(classified, [item])

    assert len(repo.get_scan_history()) == 1
    deleted = repo.clear_scan_history(scan_id)
    assert deleted == 1
    assert len(repo.get_scan_history()) == 0


def test_saved_media_library(repo: MediaRepository) -> None:
    """Verify bookmarking, querying, toggling, and deleting saved media items."""
    item = MediaItem(
        source_url="https://example.com/clip.mp4",
        media_type=MediaType.VIDEO,
        title="Nature Clip",
        author="videographer",
        original_url="https://example.com/clip.mp4",
        duration_seconds=42.5,
    )

    repo.save_media_item(item, is_saved=True)
    saved_items = repo.get_saved_media()
    assert len(saved_items) == 1
    assert saved_items[0].title == "Nature Clip"

    # Toggle to un-saved
    new_state = repo.toggle_save_media(item.id)
    assert new_state is False
    assert len(repo.get_saved_media()) == 0

    # Toggle back to saved
    new_state = repo.toggle_save_media(item.id)
    assert new_state is True
    assert len(repo.get_saved_media()) == 1

    # Delete
    deleted = repo.delete_media_item(item.id)
    assert deleted is True
    assert len(repo.get_saved_media()) == 0


def test_download_task_persistence(repo: MediaRepository) -> None:
    """Verify persisting and querying download queue tasks."""
    media = MediaItem(
        source_url="https://example.com/song.mp3",
        media_type=MediaType.AUDIO,
        title="Soundtrack",
        original_url="https://example.com/song.mp3",
    )
    task = DownloadTask(
        media_item=media,
        status=TaskStatus.QUEUED,
        bytes_downloaded=5000,
        total_bytes=10000,
        progress_percent=50.0,
    )

    repo.save_download_task(task)
    tasks = repo.get_download_tasks(status=TaskStatus.QUEUED)
    assert len(tasks) == 1
    assert tasks[0].id == task.id
    assert tasks[0].media_item.title == "Soundtrack"
    assert tasks[0].progress_percent == 50.0


def test_dispatcher_database_rpc(temp_db: Path) -> None:
    """Verify JSON-RPC database handler registration and execution."""
    custom_repo = MediaRepository(temp_db)
    dispatcher = RpcDispatcher()

    # Pre-populate a saved media item using custom repo
    media = MediaItem(
        source_url="https://test.com/photo.png",
        media_type=MediaType.IMAGE,
        title="Wallpaper",
        original_url="https://test.com/photo.png",
    )
    custom_repo.save_media_item(media, is_saved=True)

    # Dispatch get_saved_media using monkeypatched default_repository
    import xakumedia.db as db_mod

    original_repo = db_mod.default_repository
    db_mod.default_repository = custom_repo

    try:
        req = JsonRpcRequest(
            id="test-db-1",
            method="get_saved_media",
            params={},
        )
        res = dispatcher.dispatch(req)
        assert res.error is None
        assert res.result is not None
        assert res.result["count"] == 1
        assert res.result["items"][0]["title"] == "Wallpaper"

        # Test toggle_save_media
        toggle_req = JsonRpcRequest(
            id="test-db-2",
            method="toggle_save_media",
            params={"media_id": media.id},
        )
        toggle_res = dispatcher.dispatch(toggle_req)
        assert toggle_res.result["is_saved"] is False

        # Test get_scan_history
        hist_req = JsonRpcRequest(
            id="test-db-3",
            method="get_scan_history",
            params={"limit": 10},
        )
        hist_res = dispatcher.dispatch(hist_req)
        assert hist_res.error is None
        assert "items" in hist_res.result
    finally:
        db_mod.default_repository = original_repo


def _make_post(post_key: str, provider_post_id: str, urls: list[str], media_id_prefix: str):
    items = [
        make_media_item(
            provider="test",
            source_url="https://example.com/post",
            media_url=url,
            media_type=MediaType.IMAGE,
            post_id="",
            provider_media_id=f"{media_id_prefix}:{index}",
            attachment_index=index,
        )
        for index, url in enumerate(urls)
    ]
    return make_post(
        provider="test",
        source_url="https://example.com/post",
        post_key=post_key,
        provider_post_id=provider_post_id,
        author="tester",
        title="test post",
        media_items=items,
    )


def test_toggle_save_post_updates_every_media_row(repo: MediaRepository) -> None:
    post = _make_post(
        "post",
        "post-1",
        ["https://cdn.example.com/a.jpg", "https://cdn.example.com/b.jpg"],
        "a",
    )
    repo.save_media_items(post.media_items, is_saved=False)
    assert len(repo.get_saved_media(limit=10)) == 0

    assert repo.toggle_save_post(post.id) is True
    assert len(repo.get_saved_media(limit=10)) == 2

    assert repo.toggle_save_post(post.id) is False
    assert len(repo.get_saved_media(limit=10)) == 0


def test_save_scan_posts_reuses_existing_provider_identity(repo: MediaRepository) -> None:
    """A changed post key must not abort the batch on the unique provider index."""
    classified = ClassifiedUrl(
        raw_url="https://example.com/post",
        normalized_url="https://example.com/post",
        category=UrlCategory.SOCIAL_POST,
    )
    scan_id = repo.create_scan(classified, provider="test")
    first = _make_post("first-key", "same-provider-id", ["https://cdn.example.com/1.jpg"], "first")
    repo.save_scan_posts(scan_id, [(first, 0)])

    second = _make_post(
        "second-key", "same-provider-id", ["https://cdn.example.com/2.jpg"], "second"
    )
    repo.save_scan_posts(scan_id, [(second, 1)])

    posts = repo.get_scan_posts(scan_id)
    assert len(posts) == 1
    assert posts[0].id == first.id
    assert len(posts[0].media_items) == 2


def test_delete_workspace_scan_purges_results_retains_history_and_preserves_downloads(
    repo: MediaRepository,
    tmp_path: Path,
) -> None:
    from xakumedia.models.queue import DownloadTask, TaskStatus
    from xakumedia.models.source import SavedSource
    from xakumedia.scanning.manager import ScanJob, ScanManager

    classified = ClassifiedUrl(
        raw_url="https://example.com/creator",
        normalized_url="https://example.com/creator",
        category=UrlCategory.CHANNEL,
    )
    scan_id = repo.create_scan(classified, provider="test")
    post_dl = _make_post("p-dl", "pid-dl", ["https://cdn.example.com/keep.jpg"], "dl")
    post_unused = _make_post("p-un", "pid-un", ["https://cdn.example.com/drop.jpg"], "un")
    repo.save_scan_posts(scan_id, [(post_dl, 0), (post_unused, 1)])
    repo.finalize_scan(scan_id, "completed", posts_count=2, images_count=2)

    downloaded_file = tmp_path / "kept.jpg"
    downloaded_file.write_bytes(b"real-media-bytes")
    task = DownloadTask(
        id="task-keep-1",
        media_item=post_dl.media_items[0],
        status=TaskStatus.COMPLETED,
        destination_path=str(downloaded_file),
    )
    repo.save_download_task(task)
    repo.save_source(
        SavedSource(
            id="src-keep-1",
            url="https://example.com/creator",
            title="Creator",
            platform="Example",
        )
    )

    mgr = ScanManager(repository=repo)
    job = ScanJob(job_id="job-del-1", url=classified.raw_url, scan_id=scan_id, provider="test")
    with mgr._lock:
        mgr._jobs[job.job_id] = job
        mgr._order.append(job.job_id)

    try:
        # Delete from Scan Media workspace: job removed, scan results purged,
        # Scan History entry retained until cleared in Scan History.
        res = mgr.delete_job(job_id="job-del-1", scan_id=scan_id)
        assert res["deleted"] is True
        assert mgr.list_jobs(20) == []
        assert repo.get_scan_posts(scan_id) == []
        history_rows = repo.get_scan_history()
        assert len(history_rows) == 1
        assert history_rows[0]["id"] == scan_id
        assert history_rows[0]["hidden_from_scan_media"] == 1

        # Downloaded media files, download task rows, and saved sources stay intact
        assert downloaded_file.is_file()
        assert repo.get_download_task("task-keep-1") is not None
        assert repo.get_source("src-keep-1") is not None

        # Clearing from Scan History permanently deletes the history row
        assert repo.clear_scan_history(scan_id) == 1
        assert repo.get_scan_history() == []
        assert downloaded_file.is_file()
        assert repo.get_download_task("task-keep-1") is not None
    finally:
        mgr.shutdown(wait=True)
