"""Tests for cross-device portable database & scan cache backup and restore."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from xakumedia.core.config import default_config
from xakumedia.db.backup import (
    BACKUP_FORMAT,
    canonical_source_id,
    export_portable_backup,
    get_backup_info,
    import_portable_backup,
)
from xakumedia.db.connection import get_db_read_session, get_db_session
from xakumedia.db.repository import MediaRepository
from xakumedia.downloader import default_throttler
from xakumedia.models.post import Post, PostType
from xakumedia.models.source import SavedSource
from xakumedia.models.url import ClassifiedUrl, UrlCategory
from xakumedia.server.dispatcher import RpcDispatcher
from xakumedia.server.protocol import JsonRpcRequest


@pytest.fixture
def device_a_repo(tmp_path: Path) -> MediaRepository:
    return MediaRepository(db_path=tmp_path / "device_a.db")


@pytest.fixture
def device_b_repo(tmp_path: Path) -> MediaRepository:
    return MediaRepository(db_path=tmp_path / "device_b.db")


def test_deterministic_cross_device_source_ids(tmp_path: Path) -> None:
    id_twitter = canonical_source_id("https://twitter.com/ArtistOne/")
    id_x = canonical_source_id("https://www.x.com/ArtistOne")
    assert id_twitter == id_x
    assert id_x.startswith("src_") or len(id_x) >= 12

    repo_a = MediaRepository(db_path=tmp_path / "a.db")
    repo_b = MediaRepository(db_path=tmp_path / "b.db")
    res_a = RpcDispatcher(repository=repo_a).dispatch(
        JsonRpcRequest(
            id="s1",
            method="save_source",
            params={"url": "https://twitter.com/ArtistOne/", "title": "Artist One"},
        )
    )
    res_b = RpcDispatcher(repository=repo_b).dispatch(
        JsonRpcRequest(
            id="s2",
            method="save_source",
            params={"url": "https://www.x.com/ArtistOne", "title": "Artist One"},
        )
    )
    assert res_a.error is None and res_b.error is None
    assert res_a.result["source"]["id"] == res_b.result["source"]["id"] == id_x


def test_cross_device_backup_roundtrip_and_warm_cache_restore(
    device_a_repo: MediaRepository,
    device_b_repo: MediaRepository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(default_config, "download_dir", tmp_path / "dl_a")
    monkeypatch.setattr(default_config, "data_dir", tmp_path / "data_a")

    # Populate Device A with sources, favorites, settled+pending cache, prefs, headers & cookies
    src = device_a_repo.save_source(
        SavedSource(
            id=canonical_source_id("https://www.tiktok.com/@creator_alpha"),
            url="https://www.tiktok.com/@creator_alpha",
            title="@creator_alpha",
            platform="Tiktok",
            author="creator_alpha",
            thumbnail_url="https://cdn.example.com/pfp.jpg",
            tags=["art", "animation"],
            is_favorite=True,
        )
    )
    pending_post = Post(
        id="post_pending_2",
        provider="tiktok",
        provider_post_id="tt:post:700002",
        source_url=src.url,
        post_url=f"{src.url}/video/700002",
        author="creator_alpha",
        post_type=PostType.VIDEO,
    )
    device_a_repo.save_favorite_cache_results(
        src.url,
        provider="tiktok",
        settled_entries=[("tt:post:700001", "", ["tt:post:700001", "700001"])],
        pending_entries=[("tt:post:700002", "", pending_post)],
        mark_initialized=True,
    )

    device_a_repo.update_preferences(
        {
            "download_dir": str(tmp_path / "DeviceA_Downloads"),
            "default_video_resolution": "2160p",
            "max_download_speed_kbps": 5000,
            "theme": "light",
        }
    )
    device_a_repo.save_domain_headers(
        "reddit.com",
        {
            "User-Agent": "CustomReader/1.0",
            "Referer": "https://www.reddit.com/",
            "Authorization": "Bearer super-secret-token",
            "Cookie": "session=secret123",
        },
    )
    device_a_repo.create_scan(
        ClassifiedUrl(
            raw_url=src.url,
            normalized_url=src.url,
            category=UrlCategory.GALLERY,
            platform="tiktok",
            domain="tiktok.com",
            title_hint="@creator_alpha",
            author_hint="creator_alpha",
        ),
        provider="tiktok",
        status="completed",
    )
    with get_db_session(device_a_repo.db_path) as conn:
        conn.execute(
            """
            INSERT INTO cookie_profiles (id, domain, browser_source, cookie_file_path, cookie_count)
            VALUES ('cp1', 'facebook.com', 'chrome', 'C:/Users/Alice/cookies.txt', 25)
            """
        )

    # Configure Device B's local machine folder and cookies that must NOT be overwritten
    device_b_local_dir = str(tmp_path / "DeviceB_Downloads")
    device_b_repo.update_preferences({"download_dir": device_b_local_dir})
    with get_db_session(device_b_repo.db_path) as conn:
        conn.execute(
            """
            INSERT INTO cookie_profiles (id, domain, browser_source, cookie_file_path, cookie_count)
            VALUES ('cp_b', 'instagram.com', 'edge', 'D:/DeviceB/ig.txt', 10)
            """
        )

    backup_file = tmp_path / "exports" / "xakumedia-backup.json"
    info_a = get_backup_info(repository=device_a_repo)
    assert info_a["saved_sources"] == 1
    assert info_a["favorites"] == 1
    assert info_a["scan_cache_entries"] == 2
    assert info_a["scan_history"] == 1

    with patch(
        "xakumedia.db.backup.collect_manifest_settled_for_source",
        return_value=(set(), set()),
    ):
        export_res = export_portable_backup(backup_file, repository=device_a_repo)

    assert Path(export_res["file_path"]).is_file()
    raw = json.loads(backup_file.read_text(encoding="utf-8"))
    assert raw["format"] == BACKUP_FORMAT

    # Verify secrets, local machine paths, and cookie_profiles were NOT exported
    exported_prefs = raw["data"]["preferences"]
    assert "download_dir" not in exported_prefs
    assert exported_prefs["default_video_resolution"] == "2160p"
    assert exported_prefs["max_download_speed_kbps"] == 5000
    assert exported_prefs["theme"] == "light"
    exported_reddit_hdrs = raw["data"]["domain_headers"]["reddit.com"]
    assert exported_reddit_hdrs == {
        "User-Agent": "CustomReader/1.0",
        "Referer": "https://www.reddit.com/",
    }
    assert "cookie_profiles" not in raw["data"]
    assert "media_items" not in raw["data"]

    try:
        # Import into fresh Device B
        with patch("xakumedia.db.backup.prefetch_missing_avatars_async"):
            import_res = import_portable_backup(backup_file, repository=device_b_repo, mode="merge")

        assert import_res["restored"]["saved_sources"] == 1
        assert import_res["restored"]["favorites"] == 1
        assert import_res["restored"]["scan_cache_entries"] == 2
        assert import_res["restored"]["scan_history"] == 1

        # Verify Device B sources & warm scan cache are immediately active for New Only scans
        sources_b = device_b_repo.list_saved_sources()
        assert len(sources_b) == 1
        assert sources_b[0].is_favorite is True
        assert sources_b[0].tags == ["art", "animation"]

        cache_ctx_b = device_b_repo.get_favorite_cache_state(src.url)
        assert cache_ctx_b.initialized is True
        assert "tt:post:700001" in cache_ctx_b.settled_keys

        # Verify Device B's local download path and local cookies were preserved
        prefs_b = device_b_repo.get_all_stored_preferences()
        assert prefs_b["download_dir"] == device_b_local_dir
        assert prefs_b["default_video_resolution"] == "2160p"
        with get_db_read_session(device_b_repo.db_path) as conn:
            cp_rows = conn.execute("SELECT id FROM cookie_profiles").fetchall()
            assert [r["id"] for r in cp_rows] == ["cp_b"]
    finally:
        default_throttler.set_speed_limit(0)


def test_merge_deduplicates_variants_and_prefers_settled_cache(
    device_a_repo: MediaRepository,
    device_b_repo: MediaRepository,
    tmp_path: Path,
) -> None:
    device_a_repo.save_source(
        SavedSource(
            id=canonical_source_id("https://x.com/CreatorVariant"),
            url="https://x.com/CreatorVariant",
            title="Creator Variant",
            tags=["comic"],
            is_favorite=True,
        )
    )
    device_a_repo.save_favorite_cache_results(
        "https://x.com/CreatorVariant",
        provider="x",
        settled_entries=[("x:status:999", "", ["x:status:999"])],
        pending_entries=[],
    )

    device_b_repo.save_source(
        SavedSource(
            id="legacy-random-id",
            url="https://twitter.com/CreatorVariant/",
            title="Creator Variant",
            tags=["sketch"],
            is_favorite=False,
        )
    )
    device_b_repo.save_favorite_cache_results(
        "https://twitter.com/CreatorVariant/",
        provider="x",
        settled_entries=[],
        pending_entries=[
            (
                "x:status:999",
                "",
                Post(
                    id="p1",
                    provider="x",
                    provider_post_id="x:status:999",
                    source_url="https://twitter.com/CreatorVariant/",
                    post_url="https://twitter.com/CreatorVariant/status/999",
                ),
            )
        ],
    )

    backup_file = tmp_path / "merge-test.json"
    with (
        patch(
            "xakumedia.db.backup.collect_manifest_settled_for_source",
            return_value=(set(), set()),
        ),
        patch("xakumedia.db.backup.prefetch_missing_avatars_async"),
    ):
        export_portable_backup(backup_file, repository=device_a_repo)
        import_portable_backup(backup_file, repository=device_b_repo, mode="merge")

    merged_sources = device_b_repo.list_saved_sources()
    assert len(merged_sources) == 1
    assert merged_sources[0].is_favorite is True
    assert set(merged_sources[0].tags) == {"sketch", "comic"}

    ctx = device_b_repo.get_favorite_cache_state("https://twitter.com/CreatorVariant/")
    assert "x:status:999" in ctx.settled_keys


def test_replace_mode_and_invalid_backup_handling(
    device_a_repo: MediaRepository,
    device_b_repo: MediaRepository,
    tmp_path: Path,
) -> None:
    device_a_repo.save_source(
        SavedSource(
            id=canonical_source_id("https://www.instagram.com/new_only/"),
            url="https://www.instagram.com/new_only/",
            title="New Only",
        )
    )
    device_b_repo.save_source(
        SavedSource(
            id="old-source-id",
            url="https://www.instagram.com/old_gone/",
            title="Old Gone",
        )
    )
    device_b_repo.update_preferences({"download_dir": str(tmp_path / "KeepMe")})

    backup_file = tmp_path / "replace-test.json"
    with (
        patch(
            "xakumedia.db.backup.collect_manifest_settled_for_source",
            return_value=(set(), set()),
        ),
        patch("xakumedia.db.backup.prefetch_missing_avatars_async"),
    ):
        export_portable_backup(backup_file, repository=device_a_repo)
        import_portable_backup(backup_file, repository=device_b_repo, mode="replace")

    urls = [s.url for s in device_b_repo.list_saved_sources()]
    assert urls == ["https://www.instagram.com/new_only/"]
    assert device_b_repo.get_all_stored_preferences()["download_dir"] == str(tmp_path / "KeepMe")

    bad_file = tmp_path / "corrupt.json"
    bad_file.write_text('{"format": "not-xakumedia"}', encoding="utf-8")
    with pytest.raises(ValueError, match="not a valid XakuMedia portable backup"):
        import_portable_backup(bad_file, repository=device_b_repo, mode="merge")
    assert [s.url for s in device_b_repo.list_saved_sources()] == [
        "https://www.instagram.com/new_only/"
    ]


def test_dispatcher_backup_rpc_endpoints(
    device_a_repo: MediaRepository,
    device_b_repo: MediaRepository,
    tmp_path: Path,
) -> None:
    device_a_repo.save_source(
        SavedSource(
            id=canonical_source_id("https://www.youtube.com/@StudioX"),
            url="https://www.youtube.com/@StudioX",
            title="Studio X",
            platform="Youtube",
        )
    )
    disp_a = RpcDispatcher(repository=device_a_repo)
    disp_b = RpcDispatcher(repository=device_b_repo)

    info_res = disp_a.dispatch(JsonRpcRequest(id="b1", method="get_database_backup_info"))
    assert info_res.error is None
    assert info_res.result["saved_sources"] == 1

    backup_path = str(tmp_path / "rpc_backup.json")
    with (
        patch(
            "xakumedia.db.backup.collect_manifest_settled_for_source",
            return_value=(set(), set()),
        ),
        patch("xakumedia.db.backup.prefetch_missing_avatars_async"),
    ):
        exp_res = disp_a.dispatch(
            JsonRpcRequest(
                id="b2",
                method="export_database_backup",
                params={"file_path": backup_path},
            )
        )
        assert exp_res.error is None
        assert exp_res.result["counts"]["saved_sources"] == 1

        imp_res = disp_b.dispatch(
            JsonRpcRequest(
                id="b3",
                method="import_database_backup",
                params={"file_path": backup_path, "mode": "merge"},
            )
        )
        assert imp_res.error is None
        assert imp_res.result["restored"]["saved_sources"] == 1


def test_cross_device_backup_preserves_source_collections(
    device_a_repo: MediaRepository,
    device_b_repo: MediaRepository,
    tmp_path: Path,
) -> None:
    s1 = device_a_repo.save_source(
        SavedSource(
            id="legacy-device-a-1",
            url="https://www.tiktok.com/@cosplay_a",
            title="Cosplay A",
            platform="Tiktok",
            is_favorite=True,
        )
    )
    s2 = device_a_repo.save_source(
        SavedSource(
            id="legacy-device-a-2",
            url="https://www.instagram.com/cosplay_b/",
            title="Cosplay B",
            platform="Instagram",
            is_favorite=True,
        )
    )
    col = device_a_repo.create_source_collection(
        "Cosplay Creators",
        source_ids=[s1.id],
        color="rose",
    )
    sub_col = device_a_repo.create_source_collection(
        "Cosplay Instagram",
        source_ids=[s2.id],
        color="violet",
        parent_id=col.id,
    )

    info = get_backup_info(repository=device_a_repo)
    assert info["source_collections"] == 2

    backup_file = tmp_path / "collections_backup.json"
    with (
        patch(
            "xakumedia.db.backup.collect_manifest_settled_for_source",
            return_value=(set(), set()),
        ),
        patch("xakumedia.db.backup.prefetch_missing_avatars_async"),
    ):
        exp = export_portable_backup(backup_file, repository=device_a_repo)
        assert exp["counts"]["source_collections"] == 2

        imp = import_portable_backup(backup_file, repository=device_b_repo, mode="merge")
        assert imp["restored"]["source_collections"] == 2

    restored_by_name = {c.name: c for c in device_b_repo.list_source_collections()}
    assert set(restored_by_name.keys()) == {col.name, sub_col.name}
    assert restored_by_name[col.name].parent_id is None
    assert restored_by_name[sub_col.name].parent_id == restored_by_name[col.name].id
    assert restored_by_name[col.name].color == "rose"
    assert restored_by_name[sub_col.name].member_count == 1
    assert restored_by_name[sub_col.name].favorite_count == 1

    # Replace mode replaces collections cleanly while retaining nested hierarchy
    imp_rep = import_portable_backup(backup_file, repository=device_b_repo, mode="replace")
    assert imp_rep["restored"]["source_collections"] == 2
    assert len(device_b_repo.list_source_collections()) == 2


def test_portable_backup_preserves_and_restores_cached_avatars(
    device_a_repo: MediaRepository,
    device_b_repo: MediaRepository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cached source avatars are embedded in backup JSON and restored cleanly on new devices."""
    from xakumedia.core.config import default_config
    from xakumedia.sources.avatars import avatar_cache_key, get_cached_avatar_path

    src_url = "https://www.tiktok.com/@avatar_backup_test"
    cache_a = tmp_path / "cache_a"
    cache_b = tmp_path / "cache_b"
    avatars_a = cache_a / "avatars"
    avatars_a.mkdir(parents=True, exist_ok=True)
    key = avatar_cache_key(src_url)
    avatar_bytes = b"\xff\xd8\xff\xe0MOCK_JPEG_AVATAR_BYTES_123456"
    (avatars_a / f"{key}.jpg").write_bytes(avatar_bytes)
    (avatars_a / f"{key}.json").write_text(
        json.dumps({"remote_url": "https://expired-cdn.example.com/pfp.jpg"}),
        encoding="utf-8",
    )

    device_a_repo.save_source(
        SavedSource(
            id=canonical_source_id(src_url),
            url=src_url,
            title="@avatar_backup_test",
            platform="Tiktok",
            author="avatar_backup_test",
            thumbnail_url="https://expired-cdn.example.com/pfp.jpg",
        )
    )

    backup_file = tmp_path / "avatar_backup.json"
    monkeypatch.setattr(default_config, "cache_dir", cache_a)
    with (
        patch(
            "xakumedia.db.backup.collect_manifest_settled_for_source",
            return_value=(set(), set()),
        ),
        patch("xakumedia.db.backup.prefetch_missing_avatars_async"),
    ):
        info = get_backup_info(repository=device_a_repo)
        assert info["cached_avatars"] == 1
        exp = export_portable_backup(backup_file, repository=device_a_repo)
        assert exp["counts"]["cached_avatars"] == 1

        # Simulate restoring onto device B whose CDN links expired and cache is empty
        monkeypatch.setattr(default_config, "cache_dir", cache_b)
        assert get_cached_avatar_path(src_url) is None
        imp = import_portable_backup(backup_file, repository=device_b_repo, mode="merge")
        assert imp["restored"]["cached_avatars"] == 1
        restored_path = get_cached_avatar_path(src_url)
        assert restored_path is not None
        assert Path(restored_path).read_bytes() == avatar_bytes
