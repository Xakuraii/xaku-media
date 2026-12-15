"""Smart Collections export & restore helpers for portable SQLite backups."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from ..core.config import default_config
from ..core.logging import get_logger
from .manifests import sync_collection_manifests
from .repository import SmartCollectionsRepository

logger = get_logger("smart_collections.backup_sync")


def collect_smart_collections_backup_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Return Smart Collections table counts for Backup Overview UI."""
    try:
        cols = conn.execute("SELECT COUNT(*) FROM smart_collections").fetchone()[0]
        items = conn.execute(
            "SELECT COUNT(*) FROM smart_collection_items WHERE status = 'approved'"
        ).fetchone()[0]
        fps = conn.execute("SELECT COUNT(*) FROM smart_media_fingerprints").fetchone()[0]
        decs = conn.execute("SELECT COUNT(*) FROM smart_review_decisions").fetchone()[0]
        pending = conn.execute(
            "SELECT COUNT(*) FROM smart_duplicate_groups WHERE status = 'pending'"
        ).fetchone()[0]
        return {
            "smart_collections": int(cols or 0),
            "smart_collection_items": int(items or 0),
            "smart_fingerprints": int(fps or 0),
            "smart_review_decisions": int(decs or 0),
            "smart_pending_reviews": int(pending or 0),
        }
    except sqlite3.OperationalError:
        return {
            "smart_collections": 0,
            "smart_collection_items": 0,
            "smart_fingerprints": 0,
            "smart_review_decisions": 0,
            "smart_pending_reviews": 0,
        }


def _rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [{k: row[k] for k in row.keys()} for row in rows]


def export_smart_collections_payload(conn: sqlite3.Connection) -> dict[str, Any]:
    """Serialize all Smart Collections metadata, fingerprints, and decisions (no media blobs)."""
    try:
        collections = _rows_to_dicts(
            conn.execute("SELECT * FROM smart_collections ORDER BY created_at ASC").fetchall()
        )
    except sqlite3.OperationalError:
        return {}

    try:
        categories = _rows_to_dicts(
            conn.execute(
                "SELECT * FROM smart_collection_categories ORDER BY name COLLATE NOCASE ASC"
            ).fetchall()
        )
    except sqlite3.OperationalError:
        categories = []

    return {
        "categories": categories,
        "collections": collections,
        "sources": _rows_to_dicts(
            conn.execute("SELECT * FROM smart_collection_sources").fetchall()
        ),
        "assets": _rows_to_dicts(conn.execute("SELECT * FROM smart_media_assets").fetchall()),
        "fingerprints": _rows_to_dicts(
            conn.execute("SELECT * FROM smart_media_fingerprints").fetchall()
        ),
        "items": _rows_to_dicts(conn.execute("SELECT * FROM smart_collection_items").fetchall()),
        "duplicate_groups": _rows_to_dicts(
            conn.execute("SELECT * FROM smart_duplicate_groups").fetchall()
        ),
        "duplicate_group_members": _rows_to_dicts(
            conn.execute("SELECT * FROM smart_duplicate_group_members").fetchall()
        ),
        "review_decisions": _rows_to_dicts(
            conn.execute("SELECT * FROM smart_review_decisions").fetchall()
        ),
        "scan_sessions": _rows_to_dicts(
            conn.execute(
                "SELECT * FROM smart_scan_sessions ORDER BY started_at DESC LIMIT 200"
            ).fetchall()
        ),
        "storage_operations": _rows_to_dicts(
            conn.execute(
                "SELECT * FROM smart_storage_operations ORDER BY created_at DESC LIMIT 500"
            ).fetchall()
        ),
    }


def _safe_insert_rows(
    conn: sqlite3.Connection,
    table: str,
    rows: Any,
    *,
    mode: str,
) -> int:
    if not isinstance(rows, list) or not rows:
        return 0
    cols_info = conn.execute(f"PRAGMA table_info({table})").fetchall()
    valid_cols = {str(r[1]) for r in cols_info}
    count = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        keys = [k for k in row.keys() if k in valid_cols]
        if not keys:
            continue
        col_list = ", ".join(keys)
        placeholders = ", ".join("?" for _ in keys)
        vals = [
            json.dumps(row[k]) if isinstance(row[k], (dict, list)) else row[k]
            for k in keys
        ]
        verb = "INSERT OR REPLACE" if mode == "replace" else "INSERT OR IGNORE"
        conn.execute(f"{verb} INTO {table} ({col_list}) VALUES ({placeholders})", vals)
        count += 1
    return count


def import_smart_collections_payload(
    conn: sqlite3.Connection,
    payload: Any,
    *,
    mode: str,
) -> dict[str, int]:
    """Restore Smart Collections metadata cleanly without deleting media blobs on disk."""
    summary = {
        "smart_collections": 0,
        "smart_collection_items": 0,
        "smart_fingerprints": 0,
        "smart_review_decisions": 0,
    }
    if mode == "replace":
        for tbl in (
            "smart_storage_operations",
            "smart_scan_sessions",
            "smart_review_decisions",
            "smart_duplicate_group_members",
            "smart_duplicate_groups",
            "smart_collection_items",
            "smart_media_fingerprints",
            "smart_media_assets",
            "smart_collection_sources",
            "smart_collections",
            "smart_collection_categories",
        ):
            try:
                conn.execute(f"DELETE FROM {tbl}")
            except sqlite3.OperationalError:
                pass

    if not isinstance(payload, dict) or not payload:
        return summary

    _safe_insert_rows(
        conn, "smart_collection_categories", payload.get("categories"), mode=mode
    )
    summary["smart_collections"] = _safe_insert_rows(
        conn, "smart_collections", payload.get("collections"), mode=mode
    )
    _safe_insert_rows(conn, "smart_collection_sources", payload.get("sources"), mode=mode)
    _safe_insert_rows(conn, "smart_media_assets", payload.get("assets"), mode=mode)
    summary["smart_fingerprints"] = _safe_insert_rows(
        conn, "smart_media_fingerprints", payload.get("fingerprints"), mode=mode
    )
    summary["smart_collection_items"] = _safe_insert_rows(
        conn, "smart_collection_items", payload.get("items"), mode=mode
    )
    _safe_insert_rows(conn, "smart_duplicate_groups", payload.get("duplicate_groups"), mode=mode)
    _safe_insert_rows(
        conn, "smart_duplicate_group_members", payload.get("duplicate_group_members"), mode=mode
    )
    summary["smart_review_decisions"] = _safe_insert_rows(
        conn, "smart_review_decisions", payload.get("review_decisions"), mode=mode
    )
    _safe_insert_rows(conn, "smart_scan_sessions", payload.get("scan_sessions"), mode=mode)
    _safe_insert_rows(
        conn, "smart_storage_operations", payload.get("storage_operations"), mode=mode
    )
    return summary


def reconcile_smart_collections_after_restore(
    db_path: Path | None,
    *,
    download_dir: Path | None = None,
) -> None:
    """Sync portable manifests where collection folders exist cleanly after DB restore."""
    base_dl = Path(download_dir) if download_dir else default_config.download_dir
    try:
        repo = SmartCollectionsRepository(db_path=db_path)
        for col in repo.list_collections(download_dir=base_dl):
            col_dir = Path(col.folder_path)
            if col_dir.is_dir():
                sync_collection_manifests(col.id, repo, download_dir=base_dl)
    except Exception as exc:
        logger.debug(f"Smart Collections manifest reconciliation after restore skipped: {exc}")
