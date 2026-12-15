"""Portable three-manifest JSON synchronization and cross-device reconstruction."""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..core.config import default_config
from ..core.logging import get_logger
from ..db.connection import get_db_session
from ..utils.paths import validate_destination_path
from ..utils.stable_ids import stable_id
from .models import (
    SC_ALGO_VERSION,
    SC_MANIFEST_SCHEMA_VERSION,
    SmartCollectionItem,
    SmartDuplicateGroup,
    SmartDuplicateMember,
    SmartMediaAsset,
    SmartMediaFingerprint,
    SmartReviewDecision,
)
from .repository import SmartCollectionsRepository
from .storage import (
    ensure_collection_dirs,
    get_collections_root,
    resolve_safe_relative,
)

logger = get_logger("smart_collections.manifests")

COLLECTION_MANIFEST_FILE = "collection.json"
FINGERPRINTS_MANIFEST_FILE = "fingerprints.json"
REVIEW_HISTORY_MANIFEST_FILE = "review_history.json"
MANIFEST_FORMAT = "xakumedia-smart-collection"

_SYNC_LOCKS_GUARD = threading.Lock()
_SYNC_LOCKS: dict[str, threading.Lock] = {}


def _collection_lock(collection_id: str) -> threading.Lock:
    with _SYNC_LOCKS_GUARD:
        lock = _SYNC_LOCKS.get(collection_id)
        if lock is None:
            lock = threading.Lock()
            _SYNC_LOCKS[collection_id] = lock
        return lock


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{threading.get_ident()}.tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp_path, target)


def _read_json_safe(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.is_file():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None, f"{path.name}: top-level value must be a JSON object"
        return data, None
    except Exception as exc:
        return None, f"{path.name}: corrupted JSON ({exc})"


def sync_collection_manifests(
    collection_id: str,
    repo: SmartCollectionsRepository,
    download_dir: Path | None = None,
) -> dict[str, Any]:
    """Write ``collection.json``, ``fingerprints.json``, and ``review_history.json`` atomically.

    All three files are stored directly at ``Collections/<folder_name>/`` and NEVER
    inside ``images/`` or ``videos/``.
    """
    base_dl = Path(download_dir) if download_dir else default_config.download_dir
    with _collection_lock(collection_id):
        summary = repo.get_collection(collection_id, download_dir=base_dl)
        if summary is None:
            raise ValueError(f"Smart Collection '{collection_id}' not found.")

        col_dir, _, _ = ensure_collection_dirs(summary.folder_name, base_dl)
        rev = repo.update_collection_scan_meta(collection_id, bump_manifest_revision=True)
        now = datetime.now(UTC).isoformat()

        items = repo.list_collection_items(collection_id, status=None)
        assets = repo.list_assets(collection_id, include_missing=True)
        fps = repo.get_fingerprints_map(collection_id)
        decisions = repo.list_review_decisions(collection_id)
        groups = repo.list_duplicate_groups(collection_id, download_dir=base_dl)

        collection_payload = {
            "format": MANIFEST_FORMAT,
            "manifest": "collection",
            "schema_version": SC_MANIFEST_SCHEMA_VERSION,
            "revision": rev,
            "updated_at": now,
            "collection": {
                "id": summary.id,
                "name": summary.name,
                "folder_name": summary.folder_name,
                "category": summary.category,
                "storage_mode": summary.storage_mode,
                "image_counter": summary.image_counter,
                "video_counter": summary.video_counter,
                "last_scan_at": summary.last_scan_at,
                "last_scan_status": summary.last_scan_status,
                "recovered_bytes_actual": summary.recovered_bytes_actual,
                "excluded_duplicate_bytes": summary.excluded_duplicate_bytes,
                "created_at": summary.created_at,
            },
            "linked_sources": [
                {
                    "id": s.id,
                    "platform": s.platform,
                    "source_name": s.source_name,
                    "relative_path": s.relative_path,
                    "status": s.status,
                    "added_at": s.added_at,
                }
                for s in summary.linked_sources
            ],
            "items": [it.model_dump() for it in items],
        }

        fingerprints_payload = {
            "format": MANIFEST_FORMAT,
            "manifest": "fingerprints",
            "schema_version": SC_MANIFEST_SCHEMA_VERSION,
            "algo_version": SC_ALGO_VERSION,
            "revision": rev,
            "updated_at": now,
            "collection_id": summary.id,
            "assets": [a.model_dump() for a in assets],
            "fingerprints": [fp.model_dump() for fp in fps.values()],
        }

        review_payload = {
            "format": MANIFEST_FORMAT,
            "manifest": "review_history",
            "schema_version": SC_MANIFEST_SCHEMA_VERSION,
            "revision": rev,
            "updated_at": now,
            "collection_id": summary.id,
            "decisions": [d.model_dump() for d in decisions],
            "duplicate_groups": [
                {
                    "id": g.id,
                    "scan_id": g.scan_id,
                    "media_type": g.media_type,
                    "match_kind": g.match_kind,
                    "status": g.status,
                    "recommended_asset_id": g.recommended_asset_id,
                    "recommendation_reason": g.recommendation_reason,
                    "confidence": g.confidence,
                    "summary_reason": g.summary_reason,
                    "selected_keeper_ids": g.selected_keeper_ids,
                    "created_at": g.created_at,
                    "updated_at": g.updated_at,
                    "members": [
                        {
                            "group_id": m.group_id,
                            "asset_id": m.asset_id,
                            "is_existing_collection": m.is_existing_collection,
                            "similarity_score": m.similarity_score,
                            "match_kind": m.match_kind,
                            "match_reason": m.match_reason,
                            "overlap_seconds": m.overlap_seconds,
                            "overlap_coverage": m.overlap_coverage,
                            "quality_score": m.quality_score,
                            "quality_notes": m.quality_notes,
                            "decision": m.decision,
                        }
                        for m in g.members
                    ],
                }
                for g in groups
            ],
        }

        _atomic_write_json(
            validate_destination_path(col_dir / COLLECTION_MANIFEST_FILE, col_dir),
            collection_payload,
        )
        _atomic_write_json(
            validate_destination_path(col_dir / FINGERPRINTS_MANIFEST_FILE, col_dir),
            fingerprints_payload,
        )
        _atomic_write_json(
            validate_destination_path(col_dir / REVIEW_HISTORY_MANIFEST_FILE, col_dir),
            review_payload,
        )

        return {
            "collection_id": collection_id,
            "revision": rev,
            "collection_dir": str(col_dir),
            "items_count": len(items),
            "fingerprints_count": len(fps),
            "decisions_count": len(decisions),
        }


def restore_collection_from_dir(
    col_dir: Path,
    repo: SmartCollectionsRepository,
    download_dir: Path | None = None,
) -> dict[str, Any]:
    """Reconstruct/reconcile one Smart Collection into SQLite from its 3 portable JSON manifests."""
    base_dl = Path(download_dir) if download_dir else default_config.download_dir
    cols_root = get_collections_root(base_dl).resolve()
    safe_dir = validate_destination_path(col_dir, cols_root)

    col_json, col_err = _read_json_safe(safe_dir / COLLECTION_MANIFEST_FILE)
    if col_json is None:
        raise ValueError(col_err or f"Missing {COLLECTION_MANIFEST_FILE} in {safe_dir}")
    if col_json.get("format") != MANIFEST_FORMAT:
        raise ValueError(f"Unsupported manifest format in {safe_dir / COLLECTION_MANIFEST_FILE}")

    fp_json, fp_err = _read_json_safe(safe_dir / FINGERPRINTS_MANIFEST_FILE)
    rev_json, rev_err = _read_json_safe(safe_dir / REVIEW_HISTORY_MANIFEST_FILE)
    warnings = [w for w in (fp_err, rev_err) if w]

    meta = col_json.get("collection") or {}
    col_id = str(meta.get("id") or "").strip()
    name = " ".join(str(meta.get("name") or safe_dir.name).strip().split())
    folder_name = safe_dir.name
    if not col_id or not name:
        raise ValueError("collection.json is missing required id or name fields.")

    norm_name = name.lower()
    cat_raw = " ".join(str(meta.get("category") or "").strip().split()) or None
    now = datetime.now(UTC).isoformat()
    storage_mode = str(meta.get("storage_mode") or "hardlink")
    if storage_mode not in ("hardlink", "copy", "move"):
        storage_mode = "hardlink"

    ensure_collection_dirs(folder_name, base_dl)

    with get_db_session(repo.db_path) as conn:
        conn.execute(
            """
            INSERT INTO smart_collections (
                id, name, normalized_name, folder_name, category, storage_mode,
                image_counter, video_counter, manifest_revision,
                last_scan_at, last_scan_status, recovered_bytes_actual,
                excluded_duplicate_bytes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                normalized_name = excluded.normalized_name,
                folder_name = excluded.folder_name,
                category = COALESCE(excluded.category, smart_collections.category),
                storage_mode = excluded.storage_mode,
                image_counter = MAX(smart_collections.image_counter, excluded.image_counter),
                video_counter = MAX(smart_collections.video_counter, excluded.video_counter),
                manifest_revision = MAX(
                    smart_collections.manifest_revision, excluded.manifest_revision
                ),
                last_scan_at = COALESCE(excluded.last_scan_at, smart_collections.last_scan_at),
                last_scan_status = COALESCE(
                    excluded.last_scan_status, smart_collections.last_scan_status
                ),
                recovered_bytes_actual = MAX(
                    smart_collections.recovered_bytes_actual, excluded.recovered_bytes_actual
                ),
                excluded_duplicate_bytes = MAX(
                    smart_collections.excluded_duplicate_bytes, excluded.excluded_duplicate_bytes
                ),
                updated_at = excluded.updated_at
            """,
            (
                col_id,
                name,
                norm_name,
                folder_name,
                cat_raw,
                storage_mode,
                int(meta.get("image_counter") or 0),
                int(meta.get("video_counter") or 0),
                int(col_json.get("revision") or 1),
                meta.get("last_scan_at"),
                meta.get("last_scan_status"),
                int(meta.get("recovered_bytes_actual") or 0),
                int(meta.get("excluded_duplicate_bytes") or 0),
                meta.get("created_at") or now,
                now,
            ),
        )
        if cat_raw:
            cat_norm = repo._normalize_name(cat_raw)
            conn.execute(
                """
                INSERT OR IGNORE INTO smart_collection_categories (
                    id, name, normalized_name, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (stable_id("sc_cat", cat_norm), cat_raw, cat_norm, now),
            )

        # Linked sources validated cleanly against relocated root
        linked_sources = col_json.get("linked_sources") or []
        valid_sources = []
        for s in linked_sources:
            if not isinstance(s, dict):
                continue
            rel = str(s.get("relative_path") or "").strip()
            try:
                resolved = resolve_safe_relative(rel, base_dl)
                status = "active" if resolved.is_dir() else "missing"
            except Exception:
                continue
            valid_sources.append({**s, "relative_path": rel, "status": status})
        repo._upsert_sources_conn(conn, col_id, valid_sources, now)

    # Validate relative paths before restoring assets & fingerprints & collection items
    restored_assets: list[SmartMediaAsset] = []
    if fp_json and isinstance(fp_json.get("assets"), list):
        for raw_a in fp_json["assets"]:
            if not isinstance(raw_a, dict):
                continue
            try:
                resolve_safe_relative(str(raw_a.get("relative_path") or ""), base_dl)
                restored_assets.append(SmartMediaAsset.model_validate(raw_a))
            except Exception:
                continue
    if restored_assets:
        repo.upsert_assets_batch(restored_assets)

    restored_fps: list[SmartMediaFingerprint] = []
    valid_asset_ids = {a.id for a in restored_assets}
    if fp_json and isinstance(fp_json.get("fingerprints"), list):
        for raw_fp in fp_json["fingerprints"]:
            if not isinstance(raw_fp, dict):
                continue
            try:
                fp = SmartMediaFingerprint.model_validate(raw_fp)
                if not valid_asset_ids or fp.asset_id in valid_asset_ids:
                    restored_fps.append(fp)
            except Exception:
                continue
    if restored_fps:
        repo.upsert_fingerprints_batch(restored_fps)

    restored_items: list[SmartCollectionItem] = []
    for raw_it in col_json.get("items") or []:
        if not isinstance(raw_it, dict):
            continue
        try:
            resolve_safe_relative(str(raw_it.get("collection_relative_path") or ""), base_dl)
            restored_items.append(SmartCollectionItem.model_validate(raw_it))
        except Exception:
            continue
    if restored_items:
        repo.upsert_collection_items_batch(restored_items)

    if rev_json:
        decisions = []
        for raw_d in rev_json.get("decisions") or []:
            if isinstance(raw_d, dict):
                try:
                    decisions.append(SmartReviewDecision.model_validate(raw_d))
                except Exception:
                    continue
        if decisions:
            repo.upsert_review_decisions_batch(decisions)

        groups: list[SmartDuplicateGroup] = []
        for raw_g in rev_json.get("duplicate_groups") or []:
            if not isinstance(raw_g, dict):
                continue
            try:
                members = [
                    SmartDuplicateMember.model_validate(m)
                    for m in (raw_g.get("members") or [])
                    if isinstance(m, dict)
                ]
                grp = SmartDuplicateGroup(
                    id=str(raw_g["id"]),
                    collection_id=col_id,
                    scan_id=raw_g.get("scan_id"),
                    media_type=raw_g.get("media_type", "image"),
                    match_kind=raw_g.get("match_kind", "visual"),
                    status=raw_g.get("status", "pending"),
                    recommended_asset_id=raw_g.get("recommended_asset_id"),
                    recommendation_reason=raw_g.get("recommendation_reason"),
                    confidence=float(raw_g.get("confidence") or 0.0),
                    summary_reason=raw_g.get("summary_reason"),
                    selected_keeper_ids=list(raw_g.get("selected_keeper_ids") or []),
                    members=members,
                    created_at=str(raw_g.get("created_at") or now),
                    updated_at=str(raw_g.get("updated_at") or now),
                )
                groups.append(grp)
            except Exception:
                continue
        if groups:
            repo.save_duplicate_groups_batch(col_id, groups, clear_pending=False)

    return {
        "collection_id": col_id,
        "name": name,
        "items": len(restored_items),
        "fingerprints": len(restored_fps),
        "warnings": warnings,
    }


def discover_and_restore_collections_from_root(
    repo: SmartCollectionsRepository,
    download_dir: Path | None = None,
) -> dict[str, Any]:
    """Scan ``<download_dir>/Collections/*`` and recover any missing/relocated collections."""
    base_dl = Path(download_dir) if download_dir else default_config.download_dir
    cols_root = get_collections_root(base_dl)
    if not cols_root.is_dir():
        return {"discovered": 0, "restored": [], "errors": []}

    restored: list[dict[str, Any]] = []
    errors: list[str] = []
    for entry in sorted(cols_root.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_dir() or entry.is_symlink():
            continue
        if not (entry / COLLECTION_MANIFEST_FILE).is_file():
            continue
        try:
            res = restore_collection_from_dir(entry, repo, download_dir=base_dl)
            restored.append(res)
        except Exception as exc:
            errors.append(f"{entry.name}: {exc}")

    return {"discovered": len(restored), "restored": restored, "errors": errors}
