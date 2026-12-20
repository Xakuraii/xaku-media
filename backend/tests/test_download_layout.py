"""Download folder layout tests for platform/user/media-type separation."""

from pathlib import Path

from xakumedia.downloader.layout import destination_directory, platform_folder, user_folder
from xakumedia.models.media import MediaItem, MediaType


def _item(
    *,
    provider: str,
    media_type: MediaType,
    extractor: str,
    source_url: str,
    author: str = "xakuraii",
    post_url: str | None = None,
    provider_media_id: str | None = None,
    metadata_extra: dict | None = None,
) -> MediaItem:
    extra = {"extractor": extractor}
    if metadata_extra:
        extra.update(metadata_extra)
    return MediaItem(
        id=f"{provider}-{extractor}-{media_type}",
        source_url=source_url,
        media_type=media_type,
        author=author,
        original_url="https://cdn.example.com/file.bin",
        provider=provider,
        provider_media_id=provider_media_id,
        post_id="post-hash",
        post_url=post_url,
        metadata_extra=extra,
    )


def test_tiktok_videos_and_slides_share_the_user_library(tmp_path: Path) -> None:
    video = _item(
        provider="ytdlp",
        media_type=MediaType.VIDEO,
        extractor="TikTok",
        source_url="https://www.tiktok.com/@alice",
        post_url="https://www.tiktok.com/@alice/video/7634207163103071508",
        provider_media_id="7634207163103071508",
    )
    slide = _item(
        provider="ytdlp",
        media_type=MediaType.IMAGE,
        extractor="TikTok",
        source_url="https://www.tiktok.com/@alice",
        post_url="https://www.tiktok.com/@alice/video/7634207163103071508",
        provider_media_id="7634207163103071508:2",
        metadata_extra={"post_id": "7634207163103071508", "slideshow": True},
    )

    assert destination_directory(video, tmp_path) == (
        tmp_path / "Tiktok" / "xakuraii" / "Videos"
    )
    assert destination_directory(slide, tmp_path) == (
        tmp_path / "Tiktok" / "xakuraii" / "Images"
    )


def test_instagram_videos_and_pictures_are_separate(tmp_path: Path) -> None:
    reel = _item(
        provider="gallerydl",
        media_type=MediaType.VIDEO,
        extractor="instagram",
        source_url="https://www.instagram.com/p/ABC/",
        post_url="https://www.instagram.com/p/ABC/",
    )
    picture = _item(
        provider="gallerydl",
        media_type=MediaType.IMAGE,
        extractor="instagram",
        source_url="https://www.instagram.com/p/ABC/",
        post_url="https://www.instagram.com/p/ABC/",
    )

    assert destination_directory(reel, tmp_path) == (
        tmp_path / "Instagram" / "xakuraii" / "Videos"
    )
    assert destination_directory(picture, tmp_path) == (
        tmp_path / "Instagram" / "xakuraii" / "Images"
    )


def test_youtube_videos_all_land_in_one_user_folder(tmp_path: Path) -> None:
    short = _item(
        provider="ytdlp",
        media_type=MediaType.VIDEO,
        extractor="Youtube",
        source_url="https://www.youtube.com/@alice/shorts",
        post_url="https://www.youtube.com/shorts/abc123",
    )
    video = _item(
        provider="ytdlp",
        media_type=MediaType.VIDEO,
        extractor="Youtube",
        source_url="https://www.youtube.com/@alice/videos",
        post_url="https://www.youtube.com/watch?v=abc123",
    )

    assert destination_directory(short, tmp_path) == (
        tmp_path / "Youtube" / "xakuraii" / "Videos"
    )
    assert destination_directory(video, tmp_path) == (
        tmp_path / "Youtube" / "xakuraii" / "Videos"
    )


def test_facebook_and_x_split_videos_from_pictures(tmp_path: Path) -> None:
    facebook_video = _item(
        provider="gallerydl",
        media_type=MediaType.VIDEO,
        extractor="facebook",
        source_url="https://www.facebook.com/reel/123",
    )
    facebook_photo = _item(
        provider="gallerydl",
        media_type=MediaType.IMAGE,
        extractor="facebook",
        source_url="https://www.facebook.com/alice",
    )
    x_video = _item(
        provider="gallerydl",
        media_type=MediaType.VIDEO,
        extractor="twitter",
        source_url="https://x.com/alice/status/123",
    )
    x_photo = _item(
        provider="gallerydl",
        media_type=MediaType.IMAGE,
        extractor="twitter",
        source_url="https://x.com/alice/status/123",
    )

    assert destination_directory(facebook_video, tmp_path) == (
        tmp_path / "Facebook" / "xakuraii" / "Videos"
    )
    assert destination_directory(facebook_photo, tmp_path) == (
        tmp_path / "Facebook" / "xakuraii" / "Images"
    )
    assert destination_directory(x_video, tmp_path) == (
        tmp_path / "X" / "xakuraii" / "Videos"
    )
    assert destination_directory(x_photo, tmp_path) == (
        tmp_path / "X" / "xakuraii" / "Images"
    )


def test_unlisted_platforms_share_one_others_folder(tmp_path: Path) -> None:
    reddit = _item(
        provider="gallerydl",
        media_type=MediaType.IMAGE,
        extractor="reddit",
        source_url="https://www.reddit.com/r/pics/",
        author="bad:user/name",
    )
    artstation = _item(
        provider="gallerydl",
        media_type=MediaType.IMAGE,
        extractor="artstation",
        source_url="https://www.artstation.com/alice",
        author="bad:user/name",
    )

    assert platform_folder(reddit) == "Others"
    assert platform_folder(artstation) == "Others"
    assert destination_directory(reddit, tmp_path) == (
        tmp_path / "Others" / "bad_user_name" / "Images"
    )
    assert destination_directory(artstation, tmp_path) == (
        tmp_path / "Others" / "bad_user_name" / "Images"
    )


def test_missing_author_falls_back_to_media_folder(tmp_path: Path) -> None:
    item = _item(
        provider="direct",
        media_type=MediaType.VIDEO,
        extractor="",
        source_url="https://example.com/clip.mp4",
        author="",
    )

    assert destination_directory(item, tmp_path) == (
        tmp_path / "Others" / "media" / "Videos"
    )


def test_short_host_aliases_map_to_canonical_platform_folders(tmp_path: Path) -> None:
    fb_watch = _item(
        provider="gallerydl",
        media_type=MediaType.VIDEO,
        extractor="",
        source_url="https://fb.watch/abc123/",
        author="xakuraii",
    )
    ig_short = _item(
        provider="gallerydl",
        media_type=MediaType.IMAGE,
        extractor="",
        source_url="https://instagr.am/p/xyz/",
        author="xakuraii",
    )

    assert platform_folder(fb_watch) == "Facebook"
    assert platform_folder(ig_short) == "Instagram"


def test_facebook_user_folder_reuses_existing_legacy_display_name_directory(tmp_path: Path) -> None:
    legacy_dir = tmp_path / "Facebook" / "NI CH" / "Videos"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "NI_CH-vdo-1.mp4").write_bytes(b"video")

    new_item = MediaItem(
        id="fb-1",
        original_url="https://scontent.example.com/2.jpg",
        media_type=MediaType.IMAGE,
        provider="gallerydl",
        extractor="facebook",
        source_url="https://www.facebook.com/slkemneakag66",
        author="slkemneakag66",
        metadata_extra={
            "profile_slug": "slkemneakag66",
            "author_display_name": "NI CH",
        },
    )

    assert user_folder(new_item, base_dir=tmp_path) == "NI CH"
    assert destination_directory(new_item, tmp_path) == (
        tmp_path / "Facebook" / "NI CH" / "Images"
    )


def test_third_party_domains_with_focus_substrings_stay_in_others(tmp_path: Path) -> None:
    mirror_item = _item(
        provider="web",
        media_type=MediaType.VIDEO,
        extractor="web",
        source_url="https://youtube-dl-mirror.org/videos/demo",
        author="demo",
    )
    adult_item = _item(
        provider="ytdlp",
        media_type=MediaType.VIDEO,
        extractor="XVideos",
        source_url="https://www.xvideos.com/video.123/test",
        author="creator",
    )
    gallery_item = _item(
        provider="web",
        media_type=MediaType.IMAGE,
        extractor="web",
        source_url="https://sexy.pixibb.com/dongeuran-arrest-restraint-189-photos/",
        author="sexy.pixibb",
    )
    real_x = _item(
        provider="gallerydl",
        media_type=MediaType.IMAGE,
        extractor="twitter",
        source_url="https://x.com/nasa/status/1",
        author="nasa",
    )

    assert platform_folder(mirror_item) == "Others"
    assert platform_folder(adult_item) == "Others"
    assert platform_folder(gallery_item) == "Others"
    assert destination_directory(gallery_item, tmp_path) == (
        tmp_path / "Others" / "sexy.pixibb" / "Images"
    )
    assert platform_folder(real_x) == "X"


def test_album_subfolder_routing_separates_albums_and_persists_rules(tmp_path: Path) -> None:
    from xakumedia.db.backup import _is_portable_pref_key
    from xakumedia.db.repository import MediaRepository
    from xakumedia.downloader.layout import album_folder, album_rule_key
    from xakumedia.downloader.library import (
        MANIFEST_FILENAME,
        record_download,
        scan_download_library,
    )

    assert _is_portable_pref_key("source_album_rules") is True

    url_a = "https://sexy.pixibb.com/dongeuran-arrest-restraint-189-photos/"
    url_b = "https://sexy.pixibb.com/dongeuran-party-256-photos/"
    assert album_rule_key(url_a) != album_rule_key(url_b)

    fb_a = "https://www.facebook.com/media/set/?set=a.111"
    fb_b = "https://www.facebook.com/media/set/?set=a.222"
    assert album_rule_key(fb_a) != album_rule_key(fb_b)

    # All 5 main platforms support album subfolders & keep distinct keys per album/playlist
    assert album_rule_key("https://www.facebook.com/permalink.php?story_fbid=101&id=9") != (
        album_rule_key("https://www.facebook.com/permalink.php?story_fbid=202&id=9")
    )
    assert album_rule_key("https://www.youtube.com/playlist?list=PLAAA") != (
        album_rule_key("https://www.youtube.com/playlist?list=PLBBB")
    )
    for plat_name, extractor_name, sample_url, sample_author, sample_album in (
        ("Facebook", "facebook", fb_a, "fbuser", "Summer Album"),
        ("Instagram", "instagram", "https://www.instagram.com/p/C123/", "iguser", "Lookbook"),
        ("Tiktok", "tiktok", "https://www.tiktok.com/@tt/playlist/mix-123", "tt", "Dance Mix"),
        ("X", "twitter", "https://x.com/i/lists/123456", "xuser", "Saved List"),
        (
            "Youtube",
            "youtube",
            "https://www.youtube.com/playlist?list=PL123",
            "ytuser",
            "Favorites",
        ),
    ):
        it = _item(
            provider="gallerydl",
            media_type=MediaType.VIDEO,
            extractor=extractor_name,
            source_url=sample_url,
            author=sample_author,
        )
        it.metadata_extra["album_folder"] = sample_album
        assert destination_directory(it, tmp_path / "dl5") == (
            tmp_path / "dl5" / plat_name / sample_author / sample_album / "Videos"
        )

    db_path = tmp_path / "test.db"
    repo = MediaRepository(db_path=db_path)

    _, rule_a = repo.set_source_album_rule(url_a, "album", "Arrest Restraint Set")
    _, rule_b = repo.set_source_album_rule(url_b, "album", "Party 256 Set")
    assert rule_a == {"mode": "album", "name": "Arrest Restraint Set"}
    assert rule_b == {"mode": "album", "name": "Party 256 Set"}

    item_a = _item(
        provider="web",
        media_type=MediaType.IMAGE,
        extractor="web",
        source_url=url_a,
        author="pixibb.com",
    )
    item_b = _item(
        provider="web",
        media_type=MediaType.IMAGE,
        extractor="web",
        source_url=url_b,
        author="pixibb.com",
    )
    item_vid = _item(
        provider="web",
        media_type=MediaType.VIDEO,
        extractor="web",
        source_url=url_a,
        author="pixibb.com",
    )
    repo.apply_source_album_rules([item_a, item_b, item_vid])

    assert album_folder(item_a) == "Arrest Restraint Set"
    assert album_folder(item_b) == "Party 256 Set"

    dl_root = tmp_path / "downloads"
    dir_a = destination_directory(item_a, dl_root)
    dir_b = destination_directory(item_b, dl_root)
    dir_vid = destination_directory(item_vid, dl_root)

    assert dir_a == dl_root / "Others" / "pixibb.com" / "Arrest Restraint Set" / "Images"
    assert dir_b == dl_root / "Others" / "pixibb.com" / "Party 256 Set" / "Images"
    assert dir_vid == dl_root / "Others" / "pixibb.com" / "Arrest Restraint Set" / "Videos"

    # Each album subfolder receives its own JSON manifest and is discovered by library scan
    dir_a.mkdir(parents=True)
    dir_b.mkdir(parents=True)
    file_a = dir_a / "pixibb.com-img-1.jpg"
    file_b = dir_b / "pixibb.com-img-1.jpg"
    file_a.write_bytes(b"img-a")
    file_b.write_bytes(b"img-b")
    record_download(item_a, file_a)
    record_download(item_b, file_b)

    assert (dir_a / MANIFEST_FILENAME).is_file()
    assert (dir_b / MANIFEST_FILENAME).is_file()

    lib = scan_download_library(dl_root, include_items=False)
    others = next(p for p in lib["platforms"] if p["name"] == "Others")
    user = next(u for u in others["users"] if u["name"] == "pixibb.com")
    folder_names = sorted(f["name"] for f in user["folders"])
    assert folder_names == ["Arrest Restraint Set/Images", "Party 256 Set/Images"]

    # Reserved names are rejected safely
    with __import__("pytest").raises(ValueError):
        repo.set_source_album_rule(url_a, "album", "Images")

    bad_item = _item(
        provider="web",
        media_type=MediaType.IMAGE,
        extractor="web",
        source_url="https://example.org/test",
        author="example.org",
    )
    bad_item.metadata_extra["album_folder"] = "Collections"
    assert album_folder(bad_item) is None
    assert destination_directory(bad_item, dl_root) == dl_root / "Others" / "example.org" / "Images"

    # Direct and clear modes work cleanly
    _, direct_rule = repo.set_source_album_rule(url_a, "direct")
    assert direct_rule == {"mode": "direct", "name": ""}
    _, cleared = repo.set_source_album_rule(url_a, "clear")
    assert cleared is None


def test_delete_library_files_updates_json_manifests_and_keeps_others(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from xakumedia.core.config import default_config
    from xakumedia.db.repository import MediaRepository
    from xakumedia.downloader.library import load_manifest, record_download, record_skipped
    from xakumedia.server.dispatcher import RpcDispatcher
    from xakumedia.server.protocol import JsonRpcRequest

    dl_root = tmp_path / "dl"
    monkeypatch.setattr(default_config, "download_dir", dl_root)

    img_dir = dl_root / "Others" / "pixibb.com" / "Images"
    img_dir.mkdir(parents=True)
    f1 = img_dir / "pixibb.com-img-1.jpg"
    f2 = img_dir / "pixibb.com-img-2.jpg"
    f3 = img_dir / "pixibb.com-img-3.jpg"
    for f in (f1, f2, f3):
        f.write_bytes(b"data")

    it1 = _item(
        provider="web",
        media_type=MediaType.IMAGE,
        extractor="web",
        source_url="https://sexy.pixibb.com/a/",
        author="pixibb.com",
    )
    it2 = it1.model_copy(update={"id": "i2", "original_url": "https://cdn.example.com/2.jpg"})
    it3 = it1.model_copy(update={"id": "i3", "original_url": "https://cdn.example.com/3.jpg"})
    it_skip = it1.model_copy(
        update={"id": "i4", "original_url": "https://cdn.example.com/4.jpg"}
    )

    it_stale = it1.model_copy(
        update={"id": "i5", "original_url": "https://cdn.example.com/5.jpg"}
    )
    record_download(it1, f1)
    record_download(it2, f2)
    record_download(it3, f3)
    record_download(it_stale, img_dir / "old_missing_name.jpg")
    skip_ids = record_skipped([it_skip])
    stale_id = next(
        k
        for k, v in load_manifest(img_dir)["items"].items()
        if isinstance(v, dict) and v.get("filename") == "old_missing_name.jpg"
    )

    repo = MediaRepository(db_path=tmp_path / "lib.db")
    dispatcher = RpcDispatcher(repository=repo)
    resp = dispatcher.dispatch(
        JsonRpcRequest(
            id="del-1",
            method="delete_library_files",
            params={
                "file_paths": [str(f1), str(f2)],
                "file_identities": [{"folder_path": str(img_dir), "identity": stale_id}],
                "skipped_entries": [{"folder_path": str(img_dir), "identity": skip_ids[0]}],
            },
        )
    )
    assert resp.error is None
    assert resp.result["deleted_files"] == 2
    assert resp.result["manifest_removed"] == 3
    assert resp.result["skipped_removed"] == 1
    assert not f1.exists()
    assert not f2.exists()
    assert f3.exists()

    remaining_items = load_manifest(img_dir)["items"]
    remaining_names = [e.get("filename") for e in remaining_items.values() if isinstance(e, dict)]
    assert remaining_names == [f3.name]


def test_deleted_library_file_purges_download_tasks_and_settled_cache_so_rescan_is_new(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from xakumedia.core.config import default_config
    from xakumedia.db.connection import get_db_session
    from xakumedia.db.repository import MediaRepository
    from xakumedia.downloader.library import annotate_items, record_download
    from xakumedia.models.queue import DownloadTask, TaskStatus
    from xakumedia.scanning.favorite_cache import canonical_source_cache_key
    from xakumedia.server.dispatcher import RpcDispatcher
    from xakumedia.server.protocol import JsonRpcRequest

    dl_root = tmp_path / "dl"
    monkeypatch.setattr(default_config, "download_dir", dl_root)

    ig_dir = dl_root / "Instagram" / "creator" / "Images"
    ig_dir.mkdir(parents=True)
    f_del = ig_dir / "creator-img-1.jpg"
    f_keep = ig_dir / "creator-img-2.jpg"
    f_del.write_bytes(b"a")
    f_keep.write_bytes(b"b")

    src_url = "https://www.instagram.com/creator/"
    it_del = _item(
        provider="gallerydl",
        media_type=MediaType.IMAGE,
        extractor="instagram",
        source_url=src_url,
        author="creator",
    ).model_copy(
        update={
            "id": "ig-1",
            "post_id": "POST_DEL",
            "original_url": "https://cdn.example.com/ig-1.jpg",
        }
    )
    it_keep = it_del.model_copy(
        update={
            "id": "ig-2",
            "post_id": "POST_KEEP",
            "original_url": "https://cdn.example.com/ig-2.jpg",
        }
    )

    record_download(it_del, f_del)
    record_download(it_keep, f_keep)

    repo = MediaRepository(db_path=tmp_path / "purge.db")
    repo.save_media_item(it_del)
    repo.save_media_item(it_keep)

    # Simulate stored task path with forward slashes & different casing on Windows
    task_del = DownloadTask(
        id="t-del",
        media_item=it_del,
        status=TaskStatus.COMPLETED,
        destination_path=str(f_del).replace("\\", "/").upper(),
    )
    task_keep = DownloadTask(
        id="t-keep",
        media_item=it_keep,
        status=TaskStatus.COMPLETED,
        destination_path=str(f_keep),
    )
    repo.save_download_task(task_del)
    repo.save_download_task(task_keep)

    src_key = canonical_source_cache_key(src_url)
    with get_db_session(repo.db_path) as conn:
        conn.execute(
            "INSERT INTO favorite_scan_cache (source_key, provider, post_key, section, state) "
            "VALUES (?, 'gallerydl', 'instagram:POST_DEL', '', 'settled')",
            (src_key,),
        )
        conn.execute(
            "INSERT INTO favorite_scan_cache (source_key, provider, post_key, section, state) "
            "VALUES (?, 'gallerydl', 'instagram:POST_KEEP', '', 'settled')",
            (src_key,),
        )

    dispatcher = RpcDispatcher(repository=repo)
    resp = dispatcher.dispatch(
        JsonRpcRequest(
            id="del-ig",
            method="delete_library_files",
            params={
                "file_paths": [str(f_del)],
                "skipped_entries": [],
            },
        )
    )
    assert resp.error is None
    assert not f_del.exists()
    assert f_keep.exists()

    # Re-annotating both items must mark deleted item as NEW (None) and keep sibling downloaded
    it_del_fresh = it_del.model_copy(update={"library_status": None})
    it_keep_fresh = it_keep.model_copy(update={"library_status": None})
    annotate_items([it_del_fresh, it_keep_fresh])
    assert it_del_fresh.library_status is None
    assert it_keep_fresh.library_status == "downloaded"

    with get_db_session(repo.db_path) as conn:
        rem_tasks = [r[0] for r in conn.execute("SELECT id FROM download_tasks").fetchall()]
        rem_cache = [
            r[0] for r in conn.execute("SELECT post_key FROM favorite_scan_cache").fetchall()
        ]
    assert rem_tasks == ["t-keep"]
    assert rem_cache == ["instagram:POST_KEEP"]
