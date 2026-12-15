"""Safe import, replacement, and Recover Storage workflows for Smart Collections."""

from __future__ import annotations

import json
import os
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..core.config import default_config
from ..core.logging import get_logger
from ..utils.stable_ids import stable_id
from .manifests import sync_collection_manifests
from .models import (
    SmartCollectionItem,
    SmartMediaAsset,
    SmartMediaFingerprint,
    SmartStorageOperation,
    StorageMode,
    StorageRecoveryCandidate,
    StorageRecoveryPlan,
    StorageRecoveryResult,
)
from .repository import SmartCollectionsRepository
from .storage import (
    _are_paths_hardlinked,
    _mark_library_manifest_skipped,
    allocate_next_collection_path,
    ensure_collection_dirs,
    get_link_count,
    import_asset_to_collection,
    is_readable_media_file,
    remove_file_safely,
    resolve_safe_relative,
    stream_file_sha256_or_blake3,
    to_relative_posix,
)

logger = get_logger("smart_collections.recovery")


def import_unique_or_keeper_asset(
    repo: SmartCollectionsRepository,
    collection_id: str,
    asset: SmartMediaAsset,
    *,
    exact_blake3: str = "",
    storage_mode: StorageMode | None = None,
    download_dir: Path | None = None,
    sync_manifests: bool = False,
) -> SmartCollectionItem:
    """Safely import a source asset into ``Collections/<Name>/{images,videos}/``."""
    base_dl = Path(download_dir) if download_dir else default_config.download_dir
    existing_items = repo.list_collection_items(collection_id, status="approved")
    for it in existing_items:
        if it.asset_id == asset.id or it.source_relative_path == asset.relative_path:
            dest_check = resolve_safe_relative(it.collection_relative_path, base_dl)
            if dest_check.is_file():
                return it

    img_ctr, vdo_ctr, folder_name, default_mode = repo.get_collection_counters(collection_id)
    summary = repo.get_collection(collection_id, download_dir=base_dl)
    col_display_name = summary.name if summary else folder_name
    mode = storage_mode or default_mode
    col_dir, _, _ = ensure_collection_dirs(folder_name, base_dl)

    src_path = resolve_safe_relative(asset.relative_path, base_dl)
    dest_path, next_img, next_vdo = allocate_next_collection_path(
        col_dir,
        col_display_name,
        asset.media_type,
        asset.extension or src_path.suffix.lstrip("."),
        img_ctr,
        vdo_ctr,
    )

    used_mode, size_bytes = import_asset_to_collection(src_path, dest_path, storage_mode=mode)
    repo.set_collection_counters(collection_id, image_counter=next_img, video_counter=next_vdo)

    col_rel = to_relative_posix(dest_path, base_dl)
    now = datetime.now(UTC).isoformat()
    digest = exact_blake3 or stream_file_sha256_or_blake3(dest_path)
    item = SmartCollectionItem(
        id=stable_id("sc_item", collection_id, col_rel),
        collection_id=collection_id,
        asset_id=asset.id,
        source_relative_path=asset.relative_path,
        source_platform=asset.platform,
        collection_relative_path=col_rel,
        media_type=asset.media_type,
        filename=dest_path.name,
        file_size=size_bytes,
        storage_mode_used=used_mode,
        exact_blake3=digest,
        status="approved",
        imported_at=now,
        updated_at=now,
    )
    repo.upsert_collection_items_batch([item])
    # Index collection copy immediately as an active origin='collection' target for future scans
    try:
        dest_stat = dest_path.stat()
        col_asset_id = stable_id("sc_asset", collection_id, col_rel)
        col_asset = SmartMediaAsset(
            id=col_asset_id,
            collection_id=collection_id,
            source_id=None,
            origin="collection",
            platform="Collection",
            relative_path=col_rel,
            filename=dest_path.name,
            media_type=asset.media_type,
            extension=dest_path.suffix.lstrip(".").lower() or asset.extension,
            file_size=size_bytes,
            mtime_ns=int(dest_stat.st_mtime_ns),
            width=asset.width,
            height=asset.height,
            duration_seconds=asset.duration_seconds,
            fps=asset.fps,
            bitrate_bps=asset.bitrate_bps,
            has_audio=asset.has_audio,
            video_codec=asset.video_codec,
            audio_codec=asset.audio_codec,
            sharpness_score=asset.sharpness_score,
            analysis_status=asset.analysis_status,
            analysis_error=asset.analysis_error,
            last_analyzed_at=now,
            is_missing=False,
        )
        repo.upsert_assets_batch([col_asset])
        src_fp = repo.get_fingerprints_map(collection_id).get(asset.id)
        if src_fp is not None:
            col_fp = SmartMediaFingerprint(
                asset_id=col_asset_id,
                collection_id=collection_id,
                algo_version=src_fp.algo_version,
                schema_version=src_fp.schema_version,
                exact_blake3=digest or src_fp.exact_blake3,
                decoded_pixel_blake3=src_fp.decoded_pixel_blake3,
                phash_64=src_fp.phash_64,
                dhash_64=src_fp.dhash_64,
                pdq_256=src_fp.pdq_256,
                region_hashes=src_fp.region_hashes,
                color_hist=src_fp.color_hist,
                video_frames=src_fp.video_frames,
                audio_fp=src_fp.audio_fp,
                updated_at=now,
            )
            repo.upsert_fingerprints_batch([col_fp])
    except Exception as exc:
        logger.debug(f"Immediate collection asset index update skipped: {exc}")
    repo.record_storage_operation(
        SmartStorageOperation(
            id=f"op_{uuid.uuid4().hex[:12]}",
            collection_id=collection_id,
            operation_type=f"import_{used_mode}",
            status="completed",
            source_path=asset.relative_path,
            dest_path=col_rel,
            logical_bytes=size_bytes,
            physical_bytes_delta=0 if used_mode in ("hardlink", "move") else size_bytes,
            completed_at=now,
        )
    )
    if sync_manifests:
        sync_collection_manifests(collection_id, repo, download_dir=base_dl)
    return item


def safe_replace_collection_item(
    repo: SmartCollectionsRepository,
    collection_id: str,
    old_item: SmartCollectionItem,
    replacement_asset: SmartMediaAsset,
    *,
    exact_blake3: str = "",
    storage_mode: StorageMode | None = None,
    download_dir: Path | None = None,
) -> SmartCollectionItem:
    """Replace an existing collection item recoverably: verify new file BEFORE retiring old."""
    base_dl = Path(download_dir) if download_dir else default_config.download_dir
    new_item = import_unique_or_keeper_asset(
        repo,
        collection_id,
        replacement_asset,
        exact_blake3=exact_blake3,
        storage_mode=storage_mode,
        download_dir=base_dl,
        sync_manifests=False,
    )
    new_abs = resolve_safe_relative(new_item.collection_relative_path, base_dl)
    if not is_readable_media_file(new_abs):
        raise RuntimeError(f"Replacement verification failed for '{new_abs}'")

    # Retire old collection item only after verified destination exists
    old_item.status = "replaced"
    old_item.updated_at = datetime.now(UTC).isoformat()
    repo.upsert_collection_items_batch([old_item])
    old_abs = resolve_safe_relative(old_item.collection_relative_path, base_dl)
    if old_abs.is_file():
        old_abs.unlink(missing_ok=True)
    old_col_asset_id = stable_id("sc_asset", collection_id, old_item.collection_relative_path)
    repo.mark_missing_assets(
        collection_id,
        {
            (a.origin, a.relative_path)
            for a in repo.list_assets(collection_id, include_missing=False)
            if a.id != old_col_asset_id
        },
    )
    sync_collection_manifests(collection_id, repo, download_dir=base_dl)
    return new_item


def plan_storage_recovery(
    repo: SmartCollectionsRepository,
    collection_id: str,
    *,
    download_dir: Path | None = None,
) -> StorageRecoveryPlan:
    """Identify excluded duplicate originals that have verified retained collection copies."""
    base_dl = Path(download_dir) if download_dir else default_config.download_dir
    summary = repo.get_collection(collection_id, download_dir=base_dl)
    if summary is None:
        raise ValueError(f"Smart Collection '{collection_id}' not found.")

    groups = repo.list_duplicate_groups(collection_id, status="resolved", download_dir=base_dl)
    items = repo.list_collection_items(collection_id, status="approved")
    item_by_asset = {it.asset_id: it for it in items}
    item_by_source_rel = {it.source_relative_path: it for it in items}
    item_by_col_rel = {it.collection_relative_path: it for it in items}
    assets_by_id = {a.id: a for a in repo.list_assets(collection_id, include_missing=False)}

    candidates: list[StorageRecoveryCandidate] = []
    seen_source_paths: set[str] = set()
    total_logical = 0
    estimated_physical = 0
    hardlinked_count = 0

    for grp in groups:
        keepers = [m for m in grp.members if m.decision == "keep" and m.asset_id in item_by_asset]
        if not keepers:
            # Map keeper via source_relative_path or existing collection_relative_path
            keepers = [
                m
                for m in grp.members
                if m.decision == "keep"
                and (
                    m.asset_id in item_by_asset
                    or m.relative_path in item_by_source_rel
                    or m.relative_path in item_by_col_rel
                )
            ]
        if not keepers:
            continue

        retained_item = (
            item_by_asset.get(keepers[0].asset_id)
            or item_by_source_rel.get(keepers[0].relative_path)
            or item_by_col_rel.get(keepers[0].relative_path)
        )
        if retained_item is None:
            continue
        try:
            retained_abs = resolve_safe_relative(retained_item.collection_relative_path, base_dl)
        except Exception:
            continue
        if not is_readable_media_file(retained_abs):
            continue

        for m in grp.members:
            if m.decision != "exclude" or m.is_existing_collection:
                continue
            asset = assets_by_id.get(m.asset_id)
            if asset is None or asset.relative_path in seen_source_paths:
                continue
            try:
                src_abs = resolve_safe_relative(asset.relative_path, base_dl)
            except Exception:
                continue
            if not src_abs.is_file():
                continue
            # Never delete the sole copy; confirm retained copy stays intact
            nlink = get_link_count(src_abs)
            if _are_paths_hardlinked(src_abs, retained_abs):
                # Removing one hardlink preserves retained_abs (nlink-1); 0 physical freed
                reclaimable = 0
                hardlinked_count += 1
            elif nlink > 1:
                reclaimable = 0
                hardlinked_count += 1
            else:
                reclaimable = int(src_abs.stat().st_size)

            seen_source_paths.add(asset.relative_path)
            sz = int(src_abs.stat().st_size)
            total_logical += sz
            estimated_physical += reclaimable
            candidates.append(
                StorageRecoveryCandidate(
                    asset_id=asset.id,
                    platform=asset.platform,
                    source_relative_path=asset.relative_path,
                    source_absolute_path=str(src_abs),
                    retained_collection_path=retained_item.collection_relative_path,
                    retained_absolute_path=str(retained_abs),
                    file_size=sz,
                    nlink_count=nlink,
                    reclaimable_physical_bytes=reclaimable,
                    reason=(
                        f"Excluded duplicate ({m.match_kind}); retained in {retained_item.filename}"
                    ),
                )
            )

    return StorageRecoveryPlan(
        collection_id=collection_id,
        collection_name=summary.name,
        candidates=candidates,
        total_logical_bytes=total_logical,
        estimated_physical_bytes=estimated_physical,
        hardlinked_shared_count=hardlinked_count,
    )


def execute_storage_recovery(
    repo: SmartCollectionsRepository,
    collection_id: str,
    asset_ids: list[str],
    *,
    use_recycle_bin: bool = True,
    download_dir: Path | None = None,
) -> StorageRecoveryResult:
    """Execute user-authorized removal of verified duplicate originals cleanly & honestly."""
    base_dl = Path(download_dir) if download_dir else default_config.download_dir
    plan = plan_storage_recovery(repo, collection_id, download_dir=base_dl)
    target_set = set(asset_ids)
    selected = [c for c in plan.candidates if c.asset_id in target_set]
    if not selected:
        return StorageRecoveryResult(
            method="recycle_bin" if use_recycle_bin else "quarantine",
            can_undo=False,
        )

    op_id = f"recover_{uuid.uuid4().hex[:12]}"
    removed = 0
    skipped = 0
    logical_removed = 0
    actual_reclaimed = 0
    quarantine_records: list[dict[str, str]] = []
    errors: list[str] = []
    used_method: str = "recycle_bin" if (use_recycle_bin and os.name == "nt") else "quarantine"
    q_dir_for_op: Path | None = None

    for cand in selected:
        src_abs = Path(cand.source_absolute_path)
        ret_abs = Path(cand.retained_absolute_path)
        # Revalidate retained copy & target right before deletion
        if not is_readable_media_file(ret_abs) or not src_abs.is_file():
            skipped += 1
            errors.append(
                f"Skipped '{cand.source_relative_path}': retained copy or source missing."
            )
            continue

        was_hardlinked = _are_paths_hardlinked(src_abs, ret_abs) or get_link_count(src_abs) > 1
        sz = int(src_abs.stat().st_size)

        try:
            method, q_dest = remove_file_safely(
                src_abs,
                download_dir=base_dl,
                operation_id=op_id,
                use_recycle_bin=use_recycle_bin,
            )
            used_method = method
            if q_dest is not None:
                q_dir_for_op = q_dest.parent
                quarantine_records.append(
                    {
                        "source_relative_path": cand.source_relative_path,
                        "quarantine_path": str(q_dest),
                        "asset_id": cand.asset_id,
                    }
                )
            _mark_library_manifest_skipped(src_abs, reason="recovered_smart_collection_duplicate")
            removed += 1
            logical_removed += sz
            # Note: Quarantine moves bytes onto the same drive (0 freed until purged);
            # Windows Recycle Bin also holds bytes until emptied. Only standalone unlinks free
            # disk blocks immediately — report honestly!
            if not was_hardlinked and method == "quarantine":
                # Quarantine retains bytes on disk so can_undo works cleanly (0 bytes freed yet)
                actual_reclaimed += 0
            elif not was_hardlinked and method == "recycle_bin":
                # Recycle bin holds bytes until user empties Recycle Bin (report 0 physical yet)
                actual_reclaimed += 0
        except Exception as exc:
            skipped += 1
            errors.append(f"Failed removing '{cand.source_relative_path}': {exc}")

    now = datetime.now(UTC).isoformat()
    op = SmartStorageOperation(
        id=op_id,
        collection_id=collection_id,
        operation_type="recover_storage",
        status="completed",
        quarantine_path=str(q_dir_for_op) if q_dir_for_op else None,
        logical_bytes=logical_removed,
        physical_bytes_delta=-actual_reclaimed,
        details={"method": used_method, "entries": quarantine_records, "removed_count": removed},
        created_at=now,
        completed_at=now,
    )
    repo.record_storage_operation(op)
    repo.update_collection_scan_meta(
        collection_id,
        recovered_bytes_delta=actual_reclaimed,
    )
    sync_collection_manifests(collection_id, repo, download_dir=base_dl)

    return StorageRecoveryResult(
        operation_id=op_id,
        removed_count=removed,
        skipped_count=skipped,
        logical_bytes_removed=logical_removed,
        actual_physical_bytes_reclaimed=actual_reclaimed,
        method="recycle_bin" if used_method == "recycle_bin" else "quarantine",
        can_undo=bool(quarantine_records),
        errors=errors,
    )


def restore_quarantine_operation(
    repo: SmartCollectionsRepository,
    op_id: str,
    *,
    download_dir: Path | None = None,
) -> dict[str, Any]:
    """Undo a quarantined storage-recovery operation by restoring files to source folders."""
    base_dl = Path(download_dir) if download_dir else default_config.download_dir
    op = repo.get_storage_operation(op_id)
    if op is None:
        raise ValueError(f"Storage operation '{op_id}' not found.")
    entries = op.details.get("entries") or []
    restored = 0
    for ent in entries:
        q_path = Path(str(ent.get("quarantine_path") or ""))
        rel = str(ent.get("source_relative_path") or "")
        if not q_path.is_file() or not rel:
            continue
        dest = resolve_safe_relative(rel, base_dl)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            shutil.move(str(q_path), str(dest))
            # Revert library manifest back to downloaded
            try:
                from ..downloader.library import (
                    MANIFEST_FILENAME,
                    _dir_lock,
                    _invalidate_manifest_cache,
                )

                mf = dest.parent / MANIFEST_FILENAME
                if mf.is_file():
                    with _dir_lock(dest.parent):
                        data = json.loads(mf.read_text(encoding="utf-8"))
                        for item in (data.get("items") or {}).values():
                            if isinstance(item, dict) and item.get("filename") == dest.name:
                                item["status"] = "downloaded"
                                item.pop("smart_collection_note", None)
                        tmp = mf.with_name(f".{mf.name}.undo.tmp")
                        tmp.write_text(
                            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
                        )
                        os.replace(tmp, mf)
                        _invalidate_manifest_cache(dest.parent)
            except Exception:
                pass
            restored += 1

    op.status = "reverted"
    op.completed_at = datetime.now(UTC).isoformat()
    repo.record_storage_operation(op)
    sync_collection_manifests(op.collection_id, repo, download_dir=base_dl)
    return {
        "operation_id": op_id,
        "collection_id": op.collection_id,
        "restored": restored,
        "restored_count": restored,
        "errors": [],
    }
