"""Comprehensive functional, storage, manifest, backup, and security tests."""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from xakumedia.db.backup import build_portable_backup, import_portable_backup
from xakumedia.db.repository import MediaRepository
from xakumedia.downloader.library import scan_download_library
from xakumedia.smart_collections.manager import SmartCollectionsManager
from xakumedia.smart_collections.repository import SmartCollectionsRepository
from xakumedia.smart_collections.storage import SmartCollectionStorageError


def _make_patterned_image(
    dest: Path,
    *,
    width: int = 360,
    height: int = 240,
    seed: int = 1,
    overlay_text: str | None = None,
    fmt: str = "PNG",
    quality: int = 92,
) -> Path:
    img = Image.new("RGB", (width, height))
    px = img.load()
    for y in range(height):
        for x in range(width):
            fx = (x / max(width, 1)) * 7.0
            fy = (y / max(height, 1)) * 7.0
            r = int((math.sin(fx + seed * 0.9) * 0.5 + 0.5) * 230)
            g = int((math.cos(fy * 1.4 + seed * 0.3) * 0.5 + 0.5) * 230)
            b = ((x * 3 ^ y * 5) + seed * 41) % 240
            px[x, y] = (r, g, b)
    if overlay_text:
        draw = ImageDraw.Draw(img)
        draw.rectangle([10, height - 34, width - 10, height - 8], fill=(10, 10, 10))
        draw.text((18, height - 28), overlay_text, fill=(255, 255, 255))
    dest.parent.mkdir(parents=True, exist_ok=True)
    save_kwargs = {"quality": quality} if fmt.upper() in ("JPEG", "WEBP") else {}
    img.save(dest, format=fmt, **save_kwargs)
    return dest


def _init_env(tmp_path: Path) -> tuple[Path, Path, MediaRepository, SmartCollectionsManager]:
    dl_dir = tmp_path / "Downloads"
    dl_dir.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "app.db"
    media_repo = MediaRepository(db_path=db_path)
    sc_repo = SmartCollectionsRepository(db_path=db_path)
    mgr = SmartCollectionsManager(repository=sc_repo, download_dir=dl_dir)
    return dl_dir, db_path, media_repo, mgr


def test_collection_structure_isolation_and_download_library_untouched(tmp_path: Path) -> None:
    dl_dir, _, _, mgr = _init_env(tmp_path)
    fb_dir = dl_dir / "Facebook" / "creator_fb" / "images"
    ig_dir = dl_dir / "Instagram" / "creator_ig" / "images"
    fb_dir.mkdir(parents=True, exist_ok=True)
    ig_dir.mkdir(parents=True, exist_ok=True)
    _make_patterned_image(fb_dir / "unique1.png", seed=1)
    _make_patterned_image(ig_dir / "unique2.png", seed=77)

    # Preserve existing Download Library manifest
    lib_manifest = dl_dir / "Facebook" / "creator_fb" / "xakumedia-library.json"
    lib_manifest.write_text(json.dumps({"items": {}}), encoding="utf-8")

    # Block linking Collections root or Download Root itself
    with pytest.raises(SmartCollectionStorageError):
        mgr.create_collection(
            name="Bad",
            source_folders=[
                {
                    "platform": "Collections",
                    "source_name": "Collections",
                    "relative_path": "Collections",
                }
            ],
        )

    col = mgr.create_collection(
        name="Hana Real",
        source_folders=[
            {
                "platform": "Facebook",
                "source_name": "creator_fb",
                "relative_path": "Facebook/creator_fb",
            },
            {
                "platform": "Instagram",
                "source_name": "creator_ig",
                "relative_path": "Instagram/creator_ig",
            },
        ],
    )

    col_root = Path(col["folder_path"])
    assert col_root.parent == dl_dir / "Collections"
    assert (col_root / "images").is_dir()
    assert (col_root / "videos").is_dir()
    assert (col_root / "collection.json").is_file()
    assert (col_root / "fingerprints.json").is_file()
    assert (col_root / "review_history.json").is_file()
    assert not any(col_root.joinpath("images").glob("*.json"))
    assert not any(col_root.joinpath("videos").glob("*.json"))

    session = mgr.start_scan(col["id"], background=False)
    assert session["status"] == "completed"
    assert session["unique_auto_imported"] == 2
    assert session["duplicate_groups"] == 0

    # Download Library must skip Collections/ and preserve xakumedia-library.json untouched
    snap = scan_download_library(dl_dir)
    assert all(p["name"].lower() != "collections" for p in snap["platforms"])
    assert json.loads(lib_manifest.read_text(encoding="utf-8")) == {"items": {}}


def test_cross_platform_initial_scan_review_incremental_and_storage_recovery(
    tmp_path: Path,
) -> None:
    dl_dir, _, _, mgr = _init_env(tmp_path)
    fb_img = dl_dir / "Facebook" / "acc_fb" / "images"
    ig_img = dl_dir / "Instagram" / "acc_ig" / "images"
    tt_img = dl_dir / "TikTok" / "acc_tt" / "images"
    fb_img.mkdir(parents=True)
    ig_img.mkdir(parents=True)
    tt_img.mkdir(parents=True)

    # Same visual image: high-res PNG on FB + resized compressed JPG on IG + distinct U1
    orig_img = _make_patterned_image(
        fb_img / "a_orig.png", width=480, height=320, seed=5, fmt="PNG"
    )
    with Image.open(orig_img) as im:
        im.resize((360, 240), Image.Resampling.LANCZOS).save(
            ig_img / "a_repost.jpg", format="JPEG", quality=75
        )

    # Distinct unique photo + 1 corrupted file
    _make_patterned_image(fb_img / "unique_u1.png", seed=88)
    (tt_img / "broken_empty.jpg").write_bytes(b"")
    (tt_img / "bad_corrupt.jpg").write_bytes(b"NOT_A_VALID_IMAGE_HEADER_XYZ")

    col = mgr.create_collection(
        name="Creator Unified",
        storage_mode="copy",
        source_folders=[
            {"platform": "Facebook", "source_name": "acc_fb", "relative_path": "Facebook/acc_fb"},
            {"platform": "Instagram", "source_name": "acc_ig", "relative_path": "Instagram/acc_ig"},
            {"platform": "TikTok", "source_name": "acc_tt", "relative_path": "TikTok/acc_tt"},
        ],
    )

    s1 = mgr.start_scan(col["id"], background=False)
    assert s1["status"] == "completed"
    assert s1["unique_auto_imported"] == 1
    assert s1["duplicate_groups"] == 1
    assert s1["failed_files"] == 2

    # Corrupted files must NEVER be auto-imported
    failed = mgr.list_failed_assets(col["id"])
    assert len(failed) == 2

    groups = mgr.list_duplicate_groups(col["id"], status="pending")
    assert len(groups) == 1
    grp = groups[0]
    assert {m["platform"] for m in grp["members"]} == {"Facebook", "Instagram"}
    # Recommended best version must be the sharper/larger PNG
    rec_member = next(m for m in grp["members"] if m["is_recommended"])
    assert rec_member["platform"] == "Facebook"

    # Resolve keeping recommended (Facebook PNG); Instagram JPG becomes excluded duplicate
    mgr.resolve_review_group(
        collection_id=col["id"],
        group_id=grp["id"],
        action="keep_recommended",
    )

    # Incremental New Scan with NO changes: reuses valid fingerprints without resurfacing pair
    s2 = mgr.start_scan(col["id"], background=False)
    assert s2["newly_analyzed"] == 0
    assert s2["reused_fingerprints"] >= 2
    assert s2["duplicate_groups"] == 0

    # Add a third version on TikTok (cropped/captioned repost of orig) and a brand new unique photo
    with Image.open(orig_img) as im:
        tt_im = im.resize((360, 240), Image.Resampling.LANCZOS).convert("RGB")
        draw = ImageDraw.Draw(tt_im)
        draw.rectangle([10, 206, 350, 232], fill=(10, 10, 10))
        draw.text((18, 212), "@creator", fill=(255, 255, 255))
        tt_im.save(tt_img / "a_tiktok.jpg", format="JPEG", quality=80)
    _make_patterned_image(tt_img / "new_unique.png", seed=123)

    s3 = mgr.start_scan(col["id"], background=False)
    assert s3["status"] == "completed"
    assert s3["unique_auto_imported"] == 1

    # Unified New Scan must compare TikTok repost against EXISTING Collection item
    new_groups = mgr.list_duplicate_groups(col["id"], status="pending")
    assert len(new_groups) == 1
    assert any(m["is_existing_collection"] for m in new_groups[0]["members"])

    # Resolve keeping the existing collection version -> TikTok version is excluded
    existing_mem = next(m for m in new_groups[0]["members"] if m["is_existing_collection"])
    mgr.resolve_review_group(
        collection_id=col["id"],
        group_id=new_groups[0]["id"],
        action="keep_selected",
        keeper_asset_ids=[existing_mem["asset_id"]],
    )

    # Plan & execute Recover Storage via quarantine (test Undo!)
    plan = mgr.plan_storage_recovery(col["id"])
    assert len(plan["candidates"]) == 2
    assert plan["estimated_physical_bytes"] > 0

    res = mgr.execute_storage_recovery(col["id"], method="quarantine")
    assert res["removed_count"] == 2
    assert res["can_undo"] is True
    assert not (ig_img / "a_repost.jpg").exists()

    undo_res = mgr.undo_storage_recovery(res["operation_id"])
    assert undo_res["restored"] == 2
    assert (ig_img / "a_repost.jpg").exists()


def test_cross_device_relocation_and_backup_restore_preserve_progress(tmp_path: Path) -> None:
    dl_a, db_a, media_repo_a, mgr_a = _init_env(tmp_path / "pc_old")
    fb = dl_a / "Facebook" / "star" / "images"
    _make_patterned_image(fb / "p1.png", seed=10)
    _make_patterned_image(fb / "p2.png", seed=20)
    _make_patterned_image(fb / "p2_dup.png", seed=20)

    col = mgr_a.create_collection(
        name="Star Archive",
        storage_mode="hardlink",
        source_folders=[
            {"platform": "Facebook", "source_name": "star", "relative_path": "Facebook/star"}
        ],
    )
    mgr_a.start_scan(col["id"], background=False)
    grps = mgr_a.list_duplicate_groups(col["id"], status="pending")
    assert len(grps) == 1
    # Persist pending selection
    mgr_a.update_group_selection(grps[0]["id"], [grps[0]["members"][0]["asset_id"]])
    mgr_a.sync_manifests(col["id"])

    # Backup DB to JSON
    backup_payload = build_portable_backup(media_repo_a)
    assert backup_payload["includes_media_files"] is False
    assert backup_payload["counts"]["smart_collections"] == 1
    assert backup_payload["counts"]["smart_fingerprints"] >= 3
    backup_file = tmp_path / "backup.json"
    backup_file.write_text(json.dumps(backup_payload), encoding="utf-8")

    # Simulate physical relocation of Download Root to PC B drive E:/Media
    dl_b = tmp_path / "pc_new" / "E_Media"
    shutil.copytree(dl_a, dl_b)
    db_b = tmp_path / "pc_new" / "app_b.db"
    media_repo_b = MediaRepository(db_path=db_b)
    sc_repo_b = SmartCollectionsRepository(db_path=db_b)

    # Case A: Restore from Database Backup
    restore_res = import_portable_backup(backup_file, media_repo_b, mode="merge")
    assert restore_res["restored"]["smart_collections"] == 1
    mgr_b = SmartCollectionsManager(repository=sc_repo_b, download_dir=dl_b)
    restored_cols = mgr_b.list_collections()
    assert len(restored_cols) == 1

    # Case B: Fresh empty DB restoring directly from Collections/ JSON manifests on disk
    db_c = tmp_path / "pc_manifest" / "app_c.db"
    MediaRepository(db_path=db_c)
    mgr_c = SmartCollectionsManager(
        repository=SmartCollectionsRepository(db_path=db_c),
        download_dir=dl_b,
    )
    discovered = mgr_c.discover_collections_from_root()
    assert len(discovered) == 1
    # Counter & pending review selection survived portable manifest reconstruction
    assert discovered[0]["image_counter"] >= 1
    pending_c = mgr_c.list_duplicate_groups(discovered[0]["id"], status="pending")
    assert len(pending_c) == 1
    assert len(pending_c[0]["selected_keeper_ids"]) == 1

    # Incremental scan on relocated folder reuses fingerprints without re-decoding unchanged items
    s_reloc = mgr_c.start_scan(discovered[0]["id"], background=False)
    assert s_reloc["reused_fingerprints"] >= 3
    assert s_reloc["newly_analyzed"] == 0


def test_skipped_manifest_exclusion_and_prepare_playable_preview_rpc(tmp_path: Path) -> None:
    """Smart Collections ignores skipped library files and fixes prepare_playable_preview RPC."""
    import subprocess

    from xakumedia.processor.ffmpeg import find_ffmpeg
    from xakumedia.server.dispatcher import RpcDispatcher
    from xakumedia.server.protocol import JsonRpcRequest

    dl_dir, db_path, media_repo, mgr = _init_env(tmp_path)
    tt_dir = dl_dir / "TikTok" / "creator_tt" / "images"
    tt_dir.mkdir(parents=True, exist_ok=True)
    _make_patterned_image(tt_dir / "keep_me.png", seed=11)
    _make_patterned_image(tt_dir / "skipped_on_disk.png", seed=12)

    # Mark skipped_on_disk.png as 'skipped' in xakumedia-library.json
    (tt_dir / "xakumedia-library.json").write_text(
        json.dumps(
            {
                "items": {
                    "k1": {"filename": "keep_me.png", "status": "downloaded"},
                    "k2": {"filename": "skipped_on_disk.png", "status": "skipped"},
                }
            }
        ),
        encoding="utf-8",
    )

    col = mgr.create_collection(
        name="TT Star",
        storage_mode="hardlink",
        source_folders=[
            {
                "platform": "TikTok",
                "source_name": "creator_tt",
                "relative_path": "TikTok/creator_tt",
            }
        ],
    )
    s1 = mgr.start_scan(col["id"], background=False)
    assert s1["discovered_files"] == 1
    assert s1["unique_auto_imported"] == 1

    # Add duplicate matching keep_me into another linked source -> compares against Collection item!
    ig_dir = dl_dir / "Instagram" / "creator_ig" / "images"
    _make_patterned_image(ig_dir / "dup_of_kept.png", seed=11)
    mgr.update_sources(
        col["id"],
        add_sources=[
            {
                "platform": "Instagram",
                "source_name": "creator_ig",
                "relative_path": "Instagram/creator_ig",
            }
        ],
    )
    s2 = mgr.start_scan(col["id"], background=False)
    assert s2["duplicate_groups"] == 1
    grps = mgr.list_duplicate_groups(col["id"], status="pending")
    assert any(m["is_existing_collection"] for m in grps[0]["members"])

    # Verify prepare_playable_preview RPC handler accepts 'source_path' cleanly
    ffmpeg = find_ffmpeg()
    assert ffmpeg
    sample_mp4 = tmp_path / "sample_h264.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-v", "error", "-f", "lavfi",
            "-i", "testsrc2=size=128x128:rate=24:duration=1",
            "-c:v", "libx264", "-preset", "ultrafast", str(sample_mp4),
        ],
        check=True,
    )
    dispatcher = RpcDispatcher(repository=media_repo)
    resp = dispatcher.dispatch(
        JsonRpcRequest(
            id="pv-1",
            method="prepare_playable_preview",
            params={"source_path": str(sample_mp4)},
        )
    )
    assert resp.error is None
    assert resp.result is not None
    assert resp.result["preview_path"] == str(sample_mp4)
    assert resp.result["transcoded"] is False


def test_concurrent_hevc_thumbnails_and_retry_failed_manager_caching(
    tmp_path: Path, monkeypatch
) -> None:
    """Concurrent HEVC thumbnail extraction avoids temp collisions and retry_failed recovers."""
    import subprocess
    from concurrent.futures import ThreadPoolExecutor

    from xakumedia.core.config import default_config
    from xakumedia.processor.ffmpeg import find_ffmpeg
    from xakumedia.processor.thumbnail import generate_media_thumbnail
    from xakumedia.server.dispatcher import RpcDispatcher
    from xakumedia.smart_collections.rpc import _manager_for_dispatcher

    ffmpeg = find_ffmpeg()
    assert ffmpeg

    monkeypatch.setattr(default_config, "cache_dir", tmp_path / "cache")

    hevc_mp4 = tmp_path / "hevc_odd.mp4"
    subprocess.run(
        [
            ffmpeg, "-y", "-v", "error", "-f", "lavfi",
            "-i", "color=c=green:s=361x641:d=1.5",
            "-c:v", "libx265", "-pix_fmt", "yuv420p10le", str(hevc_mp4),
        ],
        check=True,
    )

    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(
                generate_media_thumbnail,
                hevc_mp4,
                "sc_same_asset_race_test",
                "video",
                True,
                0.5,
            )
            for _ in range(6)
        ]
        results = [f.result() for f in futs]

    assert len(results) == 6
    assert all(Path(r["thumbnail_path"]).exists() and r["size_bytes"] > 0 for r in results)

    # _manager_for_dispatcher caches per db_path so active scan tracking survives across calls
    _, _, media_repo, _ = _init_env(tmp_path / "rpc_cache")
    disp = RpcDispatcher(repository=media_repo)
    assert _manager_for_dispatcher(disp) is _manager_for_dispatcher(disp)

    # Retry failed clears failed_files once the file becomes readable/valid
    dl_dir, _, _, mgr = _init_env(tmp_path / "retry_env")
    tt_vid_dir = dl_dir / "TikTok" / "retry_user" / "videos"
    tt_vid_dir.mkdir(parents=True, exist_ok=True)
    bad_file = tt_vid_dir / "recoverable.mp4"
    bad_file.write_bytes(b"")  # empty/corrupt initially -> marked failed

    col = mgr.create_collection(
        name="Retry Test",
        storage_mode="hardlink",
        source_folders=[
            {
                "platform": "TikTok",
                "source_name": "retry_user",
                "relative_path": "TikTok/retry_user",
            }
        ],
    )
    s1 = mgr.start_scan(col["id"], background=False)
    assert s1["failed_files"] == 1
    assert len(mgr.list_failed_assets(col["id"])) == 1

    # Repair file with valid HEVC stream and retry_failed_only
    shutil.copyfile(hevc_mp4, bad_file)
    s2 = mgr.start_scan(col["id"], retry_failed_only=True, background=False)
    assert s2["failed_files"] == 0
    assert s2["unique_auto_imported"] == 1
    assert len(mgr.list_failed_assets(col["id"])) == 0


def test_delete_collection_removes_db_and_smart_collection_manifests(tmp_path: Path) -> None:
    """Deleting a collection cleans SQLite and manifest JSONs while keeping source media."""
    dl_dir, _, _, mgr = _init_env(tmp_path)
    fb_img = dl_dir / "Facebook" / "del_creator" / "images"
    _make_patterned_image(fb_img / "keep_source.png", seed=71)

    col = mgr.create_collection(
        name="Delete Me",
        storage_mode="hardlink",
        source_folders=[
            {
                "platform": "Facebook",
                "source_name": "del_creator",
                "relative_path": "Facebook/del_creator",
            }
        ],
    )
    mgr.start_scan(col["id"], background=False)
    col_dir = Path(col["folder_path"])
    assert (col_dir / "collection.json").is_file()
    assert (col_dir / "fingerprints.json").is_file()
    assert (col_dir / "review_history.json").is_file()

    # Case 1: Remove DB records & JSON manifests while keeping imported media files
    res1 = mgr.delete_collection(col["id"], delete_files=False)
    assert res1["deleted"] is True
    assert res1["manifests_removed"] is True
    assert res1["files_removed"] is False
    assert not (col_dir / "collection.json").exists()
    assert not (col_dir / "fingerprints.json").exists()
    assert not (col_dir / "review_history.json").exists()
    assert (fb_img / "keep_source.png").is_file()
    # Discover from root should NOT resurrect the deleted collection
    assert mgr.discover_collections_from_root() == []

    # Case 2: Re-create & delete with delete_files=True -> removes whole Collections/<Name>/ folder
    col2 = mgr.create_collection(
        name="Delete All",
        storage_mode="hardlink",
        source_folders=[
            {
                "platform": "Facebook",
                "source_name": "del_creator",
                "relative_path": "Facebook/del_creator",
            }
        ],
    )
    mgr.start_scan(col2["id"], background=False)
    col2_dir = Path(col2["folder_path"])
    assert col2_dir.is_dir()
    res2 = mgr.delete_collection(col2["id"], delete_files=True)
    assert res2["deleted"] is True
    assert res2["files_removed"] is True
    assert not col2_dir.exists()
    assert (fb_img / "keep_source.png").is_file()


def test_batch_resolve_and_archive_item_deletion_sync_db_and_manifests(tmp_path: Path) -> None:
    """Batch resolve and archive deletion keep DB, JSON manifests, and rescans synced."""
    dl_dir, _, _, mgr = _init_env(tmp_path)
    fb_img = dl_dir / "Facebook" / "batch_creator" / "images"
    ig_img = dl_dir / "Instagram" / "batch_creator" / "images"
    ig_img.mkdir(parents=True, exist_ok=True)

    # Two independent duplicate pairs + one unique file
    _make_patterned_image(fb_img / "p1_hq.png", seed=11, width=640, height=480)
    with Image.open(fb_img / "p1_hq.png") as im:
        im.resize((320, 240)).save(ig_img / "p1_lq.jpg", format="JPEG", quality=75)

    _make_patterned_image(fb_img / "p2_hq.png", seed=22, width=640, height=480)
    with Image.open(fb_img / "p2_hq.png") as im:
        im.resize((320, 240)).save(ig_img / "p2_lq.jpg", format="JPEG", quality=75)

    _make_patterned_image(fb_img / "u1.png", seed=33, width=480, height=360)

    col = mgr.create_collection(
        name="Batch Archive",
        storage_mode="hardlink",
        source_folders=[
            {
                "platform": "Facebook",
                "source_name": "batch_creator",
                "relative_path": "Facebook/batch_creator",
            },
            {
                "platform": "Instagram",
                "source_name": "batch_creator",
                "relative_path": "Instagram/batch_creator",
            },
        ],
    )
    s1 = mgr.start_scan(col["id"], background=False)
    assert s1["duplicate_groups"] == 2
    assert s1["unique_auto_imported"] == 1

    pending = mgr.list_duplicate_groups(col["id"], status="pending")
    assert len(pending) == 2

    # Resolve both groups at once via batch_resolve_review_groups
    resolutions = [
        {
            "group_id": g["id"],
            "action": "keep_recommended",
            "keeper_asset_ids": [g["recommended_asset_id"]],
        }
        for g in pending
    ]
    batch_res = mgr.batch_resolve_review_groups(collection_id=col["id"], resolutions=resolutions)
    assert batch_res["resolved_count"] == 2
    assert batch_res["errors"] == []
    assert len(mgr.list_duplicate_groups(col["id"], status="pending")) == 0

    archive = mgr.list_collection_items(col["id"])
    assert len(archive) == 3

    # Manually delete 1 item from Collection Archive
    to_del = next(it for it in archive if "u1.png" in it["source_relative_path"])
    col_file = Path(to_del["absolute_path"])
    assert col_file.is_file()

    del_res = mgr.delete_collection_items(collection_id=col["id"], item_ids=[to_del["id"]])
    assert del_res["deleted_count"] == 1
    assert del_res["renamed_count"] >= 1
    # Original source file remains safe in Facebook folder
    assert (fb_img / "u1.png").is_file()

    remaining_archive = mgr.list_collection_items(col["id"])
    assert len(remaining_archive) == 2
    assert all(
        it["source_relative_path"] != to_del["source_relative_path"]
        for it in remaining_archive
    )

    # Remaining files on disk must be renumbered sequentially from _0001.._0002
    col_dir = Path(col["folder_path"])
    disk_images = sorted(p.name for p in (col_dir / "images").iterdir() if p.is_file())
    assert [n.rsplit(".", 1)[0] for n in disk_images] == [
        "Batch_Archive_img_0001",
        "Batch_Archive_img_0002",
    ]
    refreshed_col = mgr.get_collection(col["id"])
    assert refreshed_col is not None
    assert refreshed_col["image_counter"] == 2

    # collection.json & fingerprints.json & review_history.json must reflect deletion & renumbering
    col_manifest = json.loads((col_dir / "collection.json").read_text(encoding="utf-8"))
    assert all(
        it["source_relative_path"] != to_del["source_relative_path"]
        for it in col_manifest["items"]
    )
    assert col_manifest["collection"]["image_counter"] == 2
    assert sorted(it["filename"] for it in col_manifest["items"]) == disk_images

    fp_manifest = json.loads((col_dir / "fingerprints.json").read_text(encoding="utf-8"))
    col_assets = [a for a in fp_manifest["assets"] if a["origin"] == "collection"]
    assert sorted(a["filename"] for a in col_assets) == disk_images

    rev_manifest = json.loads((col_dir / "review_history.json").read_text(encoding="utf-8"))
    assert any(
        to_del["source_relative_path"] in dec["excluded_keys"]
        for dec in rev_manifest["decisions"]
    )

    # Incremental New Scan must NOT re-import deleted item & reuses resequenced fingerprints
    s2 = mgr.start_scan(col["id"], background=False)
    assert s2["unique_auto_imported"] == 0
    assert s2["reused_fingerprints"] >= 2
    assert len(mgr.list_collection_items(col["id"])) == 2

    # Adding a brand-new unique file now takes slot _0003 right after _0002
    _make_patterned_image(fb_img / "u2.png", seed=77, width=480, height=360)
    s3 = mgr.start_scan(col["id"], background=False)
    assert s3["unique_auto_imported"] == 1
    names_after = sorted(it["filename"] for it in mgr.list_collection_items(col["id"]))
    assert names_after[-1].startswith("Batch_Archive_img_0003.")


def test_smart_collection_categories_crud_manifest_and_backup(tmp_path: Path) -> None:
    """User-defined Smart Collection categories persist across DB, manifests, and backups."""
    dl_dir, _, media_repo, mgr = _init_env(tmp_path)
    fb_img = dl_dir / "Facebook" / "cat_creator" / "images"
    _make_patterned_image(fb_img / "c1.png", seed=5)

    extra_cat = mgr.create_category("Cosplay")
    assert extra_cat["name"] == "Cosplay"

    col = mgr.create_collection(
        name="Yuna",
        category="Models",
        storage_mode="hardlink",
        source_folders=[
            {
                "platform": "Facebook",
                "source_name": "cat_creator",
                "relative_path": "Facebook/cat_creator",
            }
        ],
    )
    assert col["category"] == "Models"
    cat_names = [c["name"] for c in mgr.list_categories()]
    assert "Cosplay" in cat_names
    assert "Models" in cat_names

    # Rename category updates both category registry and assigned collection
    mgr.rename_category("Models", "Top Models")
    col_after_rename = mgr.get_collection(col["id"])
    assert col_after_rename is not None
    assert col_after_rename["category"] == "Top Models"
    col_manifest = json.loads(
        (Path(col["folder_path"]) / "collection.json").read_text(encoding="utf-8")
    )
    assert col_manifest["collection"]["category"] == "Top Models"

    # Backup preserves category + custom empty category list
    backup_payload = build_portable_backup(media_repo)
    backup_file = tmp_path / "cat_backup.json"
    backup_file.write_text(json.dumps(backup_payload), encoding="utf-8")

    db_b = tmp_path / "restored.db"
    repo_b = MediaRepository(db_path=db_b)
    import_portable_backup(backup_file, repo_b, mode="merge")
    mgr_b = SmartCollectionsManager(
        repository=SmartCollectionsRepository(db_path=db_b),
        download_dir=dl_dir,
    )
    assert {c["name"] for c in mgr_b.list_categories()} >= {"Cosplay", "Top Models"}
    assert mgr_b.get_collection(col["id"])["category"] == "Top Models"

    # Delete category unassigns collections without deleting the collection
    mgr.delete_category("Top Models")
    assert mgr.get_collection(col["id"])["category"] is None

    # Update category via update_settings
    updated = mgr.update_settings(col["id"], category="Cosplay")
    assert updated is not None
    assert updated["category"] == "Cosplay"


def test_rescan_all_detects_existing_archive_duplicates_and_cleans_dropped_item(
    tmp_path: Path,
) -> None:
    """Rescan All checks existing Collection items against each other and removes dropped dups."""
    dl_dir, _, _, mgr = _init_env(tmp_path)
    fb_img = dl_dir / "Facebook" / "rescan_user" / "images"
    ig_img = dl_dir / "Instagram" / "rescan_user" / "images"
    fb_img.mkdir(parents=True, exist_ok=True)
    ig_img.mkdir(parents=True, exist_ok=True)

    # First import 1 original photo + 1 unique photo cleanly
    orig_p = _make_patterned_image(fb_img / "a_orig.png", width=640, height=480, seed=44)
    _make_patterned_image(fb_img / "unique_keep.png", width=480, height=360, seed=91)

    col = mgr.create_collection(
        name="Rescan Star",
        storage_mode="copy",
        source_folders=[
            {
                "platform": "Facebook",
                "source_name": "rescan_user",
                "relative_path": "Facebook/rescan_user",
            },
            {
                "platform": "Instagram",
                "source_name": "rescan_user",
                "relative_path": "Instagram/rescan_user",
            },
        ],
    )
    s1 = mgr.start_scan(col["id"], background=False)
    assert s1["unique_auto_imported"] == 2
    assert s1["duplicate_groups"] == 0

    # Simulate an older missed duplicate already imported into Collections/Rescan Star/images/
    # (e.g. a mirrored/flipped copy of a_orig.png that slipped through before v3)
    dup_src = ig_img / "a_mirrored.jpg"
    with Image.open(orig_p) as im:
        im.transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(dup_src, format="JPEG", quality=82)

    from xakumedia.smart_collections.models import SmartMediaAsset
    from xakumedia.smart_collections.recovery import import_unique_or_keeper_asset
    from xakumedia.utils.stable_ids import stable_id

    dup_rel = "Instagram/rescan_user/images/a_mirrored.jpg"
    dup_asset = SmartMediaAsset(
        id=stable_id("sc_asset", col["id"], dup_rel),
        collection_id=col["id"],
        source_id=col["linked_sources"][1]["id"],
        origin="source",
        platform="Instagram",
        relative_path=dup_rel,
        filename=dup_src.name,
        media_type="image",
        extension="jpg",
        file_size=dup_src.stat().st_size,
        mtime_ns=int(dup_src.stat().st_mtime_ns),
        analysis_status="ok",
    )
    mgr.repo.upsert_assets_batch([dup_asset])
    import_unique_or_keeper_asset(
        mgr.repo,
        col["id"],
        dup_asset,
        storage_mode="copy",
        download_dir=dl_dir,
    )
    assert len(mgr.list_collection_items(col["id"])) == 3

    # Run Rescan All -> MUST compare existing Collection archive items against each other!
    s_rescan = mgr.start_scan(col["id"], rescan_all=True, background=False)
    assert s_rescan["status"] == "completed"
    assert s_rescan["scan_type"] == "rescan"
    assert s_rescan["duplicate_groups"] == 1

    groups = mgr.list_duplicate_groups(col["id"], status="pending")
    assert len(groups) == 1
    grp = groups[0]
    assert len(grp["members"]) == 2
    assert all(m["is_existing_collection"] for m in grp["members"])

    # Resolving with keep_recommended MUST keep the better existing copy and remove the other!
    mgr.resolve_review_group(
        collection_id=col["id"],
        group_id=grp["id"],
        action="keep_recommended",
    )
    remaining = mgr.list_collection_items(col["id"])
    assert len(remaining) == 2

    # Files on disk must be cleanly resequenced _0001.._0002 with no orphaned duplicate
    col_dir = Path(col["folder_path"])
    disk_files = sorted(p.name for p in (col_dir / "images").iterdir() if p.is_file())
    assert len(disk_files) == 2
    assert [n.rsplit(".", 1)[0] for n in disk_files] == [
        "Rescan_Star_img_0001",
        "Rescan_Star_img_0002",
    ]

    # Follow-up incremental New Scan must NOT re-import the dropped duplicate source!
    s_next = mgr.start_scan(col["id"], background=False)
    assert s_next["unique_auto_imported"] == 0
    assert s_next["duplicate_groups"] == 0
    assert len(mgr.list_collection_items(col["id"])) == 2

