"""SQLite repository layer for Smart Collections (Migration V11)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..core.config import default_config
from ..core.logging import get_logger
from ..db.connection import ensure_database_initialized, get_db_read_session, get_db_session
from ..exceptions.base import DatabaseError
from ..utils.stable_ids import stable_id
from .models import (
    SC_ALGO_VERSION,
    SC_MANIFEST_SCHEMA_VERSION,
    SmartCollectionCategory,
    SmartCollectionItem,
    SmartCollectionSource,
    SmartCollectionSummary,
    SmartDuplicateGroup,
    SmartDuplicateMember,
    SmartMediaAsset,
    SmartMediaFingerprint,
    SmartReviewDecision,
    SmartScanSession,
    SmartStorageOperation,
    StorageMode,
)
from .storage import (
    compute_physical_extra_bytes,
    ensure_collection_dirs,
    rename_collection_folder_on_disk,
    resolve_safe_relative,
    sanitize_collection_folder_name,
    validate_source_folder_link,
)

logger = get_logger("smart_collections.repository")


class SmartCollectionsRepository:
    """Thread-safe SQLite repository with batched writes for Smart Collections."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = db_path
        ensure_database_initialized(self.db_path)

    @staticmethod
    def _normalize_name(name: str) -> str:
        return " ".join((name or "").strip().split()).lower()

    # ------------------------------------------------------------------
    # Collections CRUD & Linked Sources
    # ------------------------------------------------------------------

    def create_collection(
        self,
        name: str,
        *,
        category: str | None = None,
        source_folders: list[dict[str, str]] | None = None,
        storage_mode: StorageMode = "hardlink",
        download_dir: Path | None = None,
        collection_id: str | None = None,
        folder_name_override: str | None = None,
        validate_sources: bool = True,
    ) -> SmartCollectionSummary:
        cleaned = " ".join((name or "").strip().split())
        if not cleaned:
            raise ValueError("Collection name is required.")
        cleaned_cat = " ".join((category or "").strip().split()) or None
        norm = self._normalize_name(cleaned)
        if storage_mode not in ("hardlink", "copy", "move"):
            raise ValueError(f"Unsupported storage mode: {storage_mode}")

        base_dl = Path(download_dir) if download_dir else default_config.download_dir
        normalized_sources: list[dict[str, str]] = []
        if source_folders:
            for src in source_folders:
                raw_rel = str(src.get("relative_path") or "").strip()
                if not raw_rel:
                    continue
                if validate_sources:
                    _, canonical_rel = validate_source_folder_link(raw_rel, base_dl)
                else:
                    canonical_rel = raw_rel.replace("\\", "/")
                normalized_sources.append({**src, "relative_path": canonical_rel})
        now = datetime.now(UTC).isoformat()

        with get_db_session(self.db_path) as conn:
            conflict = conn.execute(
                "SELECT id, name FROM smart_collections WHERE normalized_name = ?",
                (norm,),
            ).fetchone()
            if conflict is not None:
                raise ValueError(f"Smart Collection '{conflict['name']}' already exists.")

            col_id = collection_id or stable_id("smart_collection", norm)
            if conn.execute("SELECT 1 FROM smart_collections WHERE id = ?", (col_id,)).fetchone():
                col_id = stable_id("smart_collection", f"{norm}:{uuid.uuid4().hex[:8]}")

            base_folder = sanitize_collection_folder_name(folder_name_override or cleaned)
            folder_name = base_folder
            suffix = 2
            while conn.execute(
                "SELECT 1 FROM smart_collections WHERE LOWER(folder_name) = LOWER(?)",
                (folder_name,),
            ).fetchone():
                folder_name = f"{base_folder}_{suffix}"
                suffix += 1

            ensure_collection_dirs(folder_name, base_dl)

            conn.execute(
                """
                INSERT INTO smart_collections (
                    id, name, normalized_name, folder_name, category, storage_mode,
                    image_counter, video_counter, manifest_revision,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, 0, 1, ?, ?)
                """,
                (col_id, cleaned, norm, folder_name, cleaned_cat, storage_mode, now, now),
            )
            if cleaned_cat:
                cat_norm = self._normalize_name(cleaned_cat)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO smart_collection_categories (
                        id, name, normalized_name, created_at
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (stable_id("sc_cat", cat_norm), cleaned_cat, cat_norm, now),
                )

            if normalized_sources:
                self._upsert_sources_conn(conn, col_id, normalized_sources, now)

        summary = self.get_collection(col_id, download_dir=base_dl)
        if summary is None:
            raise DatabaseError("Failed to retrieve created Smart Collection.")
        return summary

    def _upsert_sources_conn(
        self,
        conn: sqlite3.Connection,
        collection_id: str,
        source_folders: list[dict[str, str]],
        now: str,
    ) -> None:
        for src in source_folders:
            rel = str(src.get("relative_path") or "").strip()
            if not rel:
                continue
            platform = str(src.get("platform") or "Others").strip() or "Others"
            source_name = str(src.get("source_name") or Path(rel).name or rel).strip()
            sid = str(src.get("id") or stable_id("sc_src", collection_id, rel))
            status = str(src.get("status") or "active")
            conn.execute(
                """
                INSERT INTO smart_collection_sources (
                    id, collection_id, platform, source_name, relative_path, status, added_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(collection_id, relative_path) DO UPDATE SET
                    platform = excluded.platform,
                    source_name = excluded.source_name,
                    status = excluded.status
                """,
                (sid, collection_id, platform, source_name, rel, status, now),
            )

    def update_collection_sources(
        self,
        collection_id: str,
        *,
        add_sources: list[dict[str, str]] | None = None,
        remove_source_ids: list[str] | None = None,
        relink_map: dict[str, dict[str, str]] | None = None,
        download_dir: Path | None = None,
    ) -> SmartCollectionSummary | None:
        base_dl = Path(download_dir) if download_dir else default_config.download_dir
        validated_adds: list[dict[str, str]] = []
        if add_sources:
            for src in add_sources:
                raw_rel = str(src.get("relative_path") or "").strip()
                if raw_rel:
                    _, crel = validate_source_folder_link(raw_rel, base_dl)
                    validated_adds.append({**src, "relative_path": crel})

        validated_relinks: dict[str, dict[str, str]] = {}
        if relink_map:
            for sid, info in relink_map.items():
                raw_rel = str(info.get("relative_path") or "").strip()
                if raw_rel:
                    _, crel = validate_source_folder_link(raw_rel, base_dl)
                    validated_relinks[sid] = {**info, "relative_path": crel}

        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            if not conn.execute(
                "SELECT 1 FROM smart_collections WHERE id = ?", (collection_id,)
            ).fetchone():
                return None

            if remove_source_ids:
                placeholders = ",".join("?" for _ in remove_source_ids)
                # Preserve approved collection items; remove link and let source refresh reconcile
                conn.execute(
                    f"DELETE FROM smart_collection_sources "
                    f"WHERE collection_id = ? AND id IN ({placeholders})",
                    [collection_id, *remove_source_ids],
                )
            if validated_relinks:
                for sid, info in validated_relinks.items():
                    new_rel = info["relative_path"]
                    conn.execute(
                        """
                        UPDATE smart_collection_sources
                        SET relative_path = ?, platform = COALESCE(?, platform),
                            source_name = COALESCE(?, source_name), status = 'active'
                        WHERE id = ? AND collection_id = ?
                        """,
                        (
                            new_rel,
                            info.get("platform"),
                            info.get("source_name"),
                            sid,
                            collection_id,
                        ),
                    )
            if validated_adds:
                self._upsert_sources_conn(conn, collection_id, validated_adds, now)

            conn.execute(
                "UPDATE smart_collections SET updated_at = ? WHERE id = ?",
                (now, collection_id),
            )
        return self.get_collection(collection_id, download_dir=download_dir)

    def update_source_stats(
        self,
        collection_id: str,
        updates: list[tuple[str, int, int, str]],
    ) -> None:
        """Persist availability status (active/missing) per linked source folder."""
        if not updates:
            return
        params = [
            (str(status), str(source_id), str(collection_id))
            for source_id, _file_count, _total_bytes, status in updates
        ]
        with get_db_session(self.db_path) as conn:
            conn.executemany(
                """
                UPDATE smart_collection_sources
                SET status = ?
                WHERE id = ? AND collection_id = ?
                """,
                params,
            )

    def rename_collection(
        self,
        collection_id: str,
        new_name: str,
        *,
        download_dir: Path | None = None,
    ) -> SmartCollectionSummary | None:
        cleaned = " ".join((new_name or "").strip().split())
        if not cleaned:
            raise ValueError("New collection name cannot be empty.")
        norm = self._normalize_name(cleaned)
        base_dl = Path(download_dir) if download_dir else default_config.download_dir
        now = datetime.now(UTC).isoformat()

        with get_db_session(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM smart_collections WHERE id = ?", (collection_id,)
            ).fetchone()
            if row is None:
                return None
            conflict = conn.execute(
                "SELECT name FROM smart_collections WHERE normalized_name = ? AND id != ?",
                (norm, collection_id),
            ).fetchone()
            if conflict is not None:
                raise ValueError(f"Smart Collection '{conflict['name']}' already exists.")

            old_folder = str(row["folder_name"])
            base_folder = sanitize_collection_folder_name(cleaned)
            new_folder = base_folder
            suffix = 2
            while conn.execute(
                "SELECT 1 FROM smart_collections WHERE LOWER(folder_name) = LOWER(?) AND id != ?",
                (new_folder, collection_id),
            ).fetchone():
                new_folder = f"{base_folder}_{suffix}"
                suffix += 1

            if old_folder != new_folder:
                rename_collection_folder_on_disk(old_folder, new_folder, base_dl)
                old_prefix = f"Collections/{old_folder}/"
                new_prefix = f"Collections/{new_folder}/"
                # Rewrite stored collection-origin asset and item relative paths
                conn.execute(
                    """
                    UPDATE smart_collection_items
                    SET collection_relative_path = ? || SUBSTR(collection_relative_path, ?),
                        updated_at = ?
                    WHERE collection_id = ? AND collection_relative_path LIKE ?
                    """,
                    (new_prefix, len(old_prefix) + 1, now, collection_id, f"{old_prefix}%"),
                )
                conn.execute(
                    """
                    UPDATE smart_media_assets
                    SET relative_path = ? || SUBSTR(relative_path, ?)
                    WHERE collection_id = ? AND origin = 'collection' AND relative_path LIKE ?
                    """,
                    (new_prefix, len(old_prefix) + 1, collection_id, f"{old_prefix}%"),
                )

            conn.execute(
                """
                UPDATE smart_collections
                SET name = ?, normalized_name = ?, folder_name = ?, updated_at = ?
                WHERE id = ?
                """,
                (cleaned, norm, new_folder, now, collection_id),
            )
        return self.get_collection(collection_id, download_dir=base_dl)

    def update_collection_settings(
        self,
        collection_id: str,
        *,
        storage_mode: StorageMode | None = None,
        category: str | None = None,
        clear_category: bool = False,
        download_dir: Path | None = None,
    ) -> SmartCollectionSummary | None:
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            row = conn.execute(
                "SELECT id FROM smart_collections WHERE id = ?", (collection_id,)
            ).fetchone()
            if row is None:
                return None
            if storage_mode is not None:
                if storage_mode not in ("hardlink", "copy", "move"):
                    raise ValueError(f"Unsupported storage mode: {storage_mode}")
                conn.execute(
                    "UPDATE smart_collections SET storage_mode = ?, updated_at = ? WHERE id = ?",
                    (storage_mode, now, collection_id),
                )
            if clear_category:
                conn.execute(
                    "UPDATE smart_collections SET category = NULL, updated_at = ? WHERE id = ?",
                    (now, collection_id),
                )
            elif category is not None:
                cleaned_cat = " ".join(category.strip().split()) or None
                conn.execute(
                    "UPDATE smart_collections SET category = ?, updated_at = ? WHERE id = ?",
                    (cleaned_cat, now, collection_id),
                )
                if cleaned_cat:
                    cat_norm = self._normalize_name(cleaned_cat)
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO smart_collection_categories (
                            id, name, normalized_name, created_at
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (stable_id("sc_cat", cat_norm), cleaned_cat, cat_norm, now),
                    )
        return self.get_collection(collection_id, download_dir=download_dir)

    # ------------------------------------------------------------------
    # User-Defined Smart Collection Categories
    # ------------------------------------------------------------------

    def list_categories(self) -> list[SmartCollectionCategory]:
        with get_db_read_session(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM smart_collection_categories ORDER BY name COLLATE NOCASE ASC"
            ).fetchall()
            cats = [
                SmartCollectionCategory(
                    id=str(r["id"]),
                    name=str(r["name"]),
                    created_at=str(r["created_at"]),
                )
                for r in rows
            ]
            seen_norm = {self._normalize_name(c.name) for c in cats}
            # Include any category names restored from disk/collection manifests
            extra_rows = conn.execute(
                "SELECT DISTINCT category FROM smart_collections "
                "WHERE category IS NOT NULL AND TRIM(category) != ''"
            ).fetchall()
            for er in extra_rows:
                cname = " ".join(str(er["category"]).strip().split())
                if not cname:
                    continue
                cnorm = self._normalize_name(cname)
                if cnorm not in seen_norm:
                    seen_norm.add(cnorm)
                    cats.append(
                        SmartCollectionCategory(
                            id=stable_id("sc_cat", cnorm),
                            name=cname,
                        )
                    )
            cats.sort(key=lambda c: c.name.lower())
            return cats

    def create_category(self, name: str) -> SmartCollectionCategory:
        cleaned = " ".join((name or "").strip().split())
        if not cleaned:
            raise ValueError("Category name cannot be empty.")
        norm = self._normalize_name(cleaned)
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            existing = conn.execute(
                "SELECT * FROM smart_collection_categories WHERE normalized_name = ?",
                (norm,),
            ).fetchone()
            if existing is not None:
                return SmartCollectionCategory(
                    id=str(existing["id"]),
                    name=str(existing["name"]),
                    created_at=str(existing["created_at"]),
                )
            cat_id = stable_id("sc_cat", norm)
            conn.execute(
                """
                INSERT INTO smart_collection_categories (id, name, normalized_name, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (cat_id, cleaned, norm, now),
            )
            return SmartCollectionCategory(id=cat_id, name=cleaned, created_at=now)

    def rename_category(self, old_name: str, new_name: str) -> SmartCollectionCategory:
        old_clean = " ".join((old_name or "").strip().split())
        new_clean = " ".join((new_name or "").strip().split())
        if not old_clean or not new_clean:
            raise ValueError("Both existing and new category names are required.")
        old_norm = self._normalize_name(old_clean)
        new_norm = self._normalize_name(new_clean)
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM smart_collection_categories WHERE normalized_name = ?",
                (old_norm,),
            ).fetchone()
            conflict = conn.execute(
                "SELECT * FROM smart_collection_categories WHERE normalized_name = ?",
                (new_norm,),
            ).fetchone()
            if conflict and (row is None or conflict["id"] != row["id"]):
                raise ValueError(f"Category '{conflict['name']}' already exists.")
            conn.execute(
                "UPDATE smart_collections SET category = ?, updated_at = ? "
                "WHERE LOWER(TRIM(COALESCE(category, ''))) = ?",
                (new_clean, now, old_norm),
            )
            if row is not None:
                conn.execute(
                    "UPDATE smart_collection_categories "
                    "SET name = ?, normalized_name = ? WHERE id = ?",
                    (new_clean, new_norm, str(row["id"])),
                )
                return SmartCollectionCategory(
                    id=str(row["id"]), name=new_clean, created_at=str(row["created_at"])
                )
            cat_id = stable_id("sc_cat", new_norm)
            conn.execute(
                """
                INSERT OR REPLACE INTO smart_collection_categories (
                    id, name, normalized_name, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (cat_id, new_clean, new_norm, now),
            )
            return SmartCollectionCategory(id=cat_id, name=new_clean, created_at=now)

    def delete_category(self, name: str) -> dict[str, Any]:
        cleaned = " ".join((name or "").strip().split())
        if not cleaned:
            return {"deleted": False, "affected_collections": []}
        norm = self._normalize_name(cleaned)
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            affected = [
                str(r["id"])
                for r in conn.execute(
                    "SELECT id FROM smart_collections "
                    "WHERE LOWER(TRIM(COALESCE(category, ''))) = ?",
                    (norm,),
                ).fetchall()
            ]
            if affected:
                conn.execute(
                    "UPDATE smart_collections SET category = NULL, updated_at = ? "
                    "WHERE LOWER(TRIM(COALESCE(category, ''))) = ?",
                    (now, norm),
                )
            cur = conn.execute(
                "DELETE FROM smart_collection_categories WHERE normalized_name = ?",
                (norm,),
            )
            return {
                "deleted": cur.rowcount > 0 or bool(affected),
                "affected_collections": affected,
            }

    def delete_collection(
        self,
        collection_id: str,
        *,
        delete_collection_files: bool = False,
        download_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Remove Smart Collection DB records and optionally its ``Collections/<Name>/`` folder.

        Never deletes source media in linked platform Download Library folders.
        """
        import shutil

        base_dl = Path(download_dir) if download_dir else default_config.download_dir
        with get_db_session(self.db_path) as conn:
            row = conn.execute(
                "SELECT folder_name FROM smart_collections WHERE id = ?",
                (collection_id,),
            ).fetchone()
            if row is None:
                return {"deleted": False, "collection_id": collection_id, "files_removed": False}
            folder_name = str(row["folder_name"])
            conn.execute("DELETE FROM smart_collections WHERE id = ?", (collection_id,))

        files_removed = False
        manifests_removed = False
        try:
            col_dir = resolve_safe_relative(f"Collections/{folder_name}", base_dl)
            if col_dir.is_dir():
                if delete_collection_files:
                    shutil.rmtree(col_dir)
                    files_removed = True
                    manifests_removed = True
                else:
                    # Always clean up Smart Collection JSON manifests on delete so
                    # deleted collections do not reappear on Restore From Disk.
                    for mname in ("collection.json", "fingerprints.json", "review_history.json"):
                        mf = col_dir / mname
                        if mf.exists():
                            mf.unlink(missing_ok=True)
                            manifests_removed = True
                    for tmpf in col_dir.glob("*.tmp*"):
                        if tmpf.is_file():
                            tmpf.unlink(missing_ok=True)
        except Exception as exc:
            logger.warning(f"Failed cleaning collection directory '{folder_name}': {exc}")

        return {
            "deleted": True,
            "collection_id": collection_id,
            "files_removed": files_removed,
            "manifests_removed": manifests_removed,
        }

    def list_collections(self, download_dir: Path | None = None) -> list[SmartCollectionSummary]:
        with get_db_read_session(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM smart_collections ORDER BY updated_at DESC, name COLLATE NOCASE ASC"
            ).fetchall()
            return [self._hydrate_summary(conn, r, download_dir=download_dir) for r in rows]

    def get_collection(
        self, collection_id: str, download_dir: Path | None = None
    ) -> SmartCollectionSummary | None:
        with get_db_read_session(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM smart_collections WHERE id = ?", (collection_id,)
            ).fetchone()
            if row is None:
                return None
            return self._hydrate_summary(conn, row, download_dir=download_dir)

    def _hydrate_summary(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        *,
        download_dir: Path | None = None,
    ) -> SmartCollectionSummary:
        base_dl = Path(download_dir) if download_dir else default_config.download_dir
        col_id = str(row["id"])
        folder_name = str(row["folder_name"])
        col_dir = base_dl / "Collections" / folder_name

        src_rows = conn.execute(
            "SELECT * FROM smart_collection_sources WHERE collection_id = ? ORDER BY added_at ASC",
            (col_id,),
        ).fetchall()
        asset_stats_by_src = {
            str(r["source_id"]): (int(r["cnt"] or 0), int(r["sz"] or 0))
            for r in conn.execute(
                "SELECT source_id, COUNT(*) AS cnt, COALESCE(SUM(file_size), 0) AS sz "
                "FROM smart_media_assets "
                "WHERE collection_id = ? AND origin = 'source' AND is_missing = 0 "
                "GROUP BY source_id",
                (col_id,),
            ).fetchall()
            if r["source_id"]
        }
        linked_sources: list[SmartCollectionSource] = []
        platforms_seen: list[str] = []
        for srow in src_rows:
            rel = str(srow["relative_path"])
            try:
                resolved = resolve_safe_relative(rel, base_dl)
                status = "active" if resolved.is_dir() else "missing"
            except Exception:
                status = "missing"
            fc, tb = asset_stats_by_src.get(str(srow["id"]), (0, 0))
            plat = str(srow["platform"] or "Others")
            if plat not in platforms_seen:
                platforms_seen.append(plat)
            linked_sources.append(
                SmartCollectionSource(
                    id=str(srow["id"]),
                    collection_id=col_id,
                    platform=plat,
                    source_name=str(srow["source_name"]),
                    relative_path=rel,
                    status=status,
                    file_count=fc,
                    total_bytes=tb,
                    added_at=str(srow["added_at"]),
                )
            )

        items_rows = conn.execute(
            "SELECT * FROM smart_collection_items WHERE collection_id = ? AND status = 'approved'",
            (col_id,),
        ).fetchall()
        items_dicts = [dict(r) for r in items_rows]
        photos_count = sum(1 for r in items_rows if r["media_type"] == "image")
        videos_count = sum(1 for r in items_rows if r["media_type"] == "video")
        logical_bytes, additional_bytes = compute_physical_extra_bytes(items_dicts, base_dl)

        # Pick first image item as folder thumbnail if present
        thumb_path: str | None = None
        for r in items_rows:
            if r["media_type"] == "image":
                try:
                    cand = resolve_safe_relative(str(r["collection_relative_path"]), base_dl)
                    if cand.is_file():
                        thumb_path = str(cand)
                        break
                except Exception:
                    continue

        idx_row = conn.execute(
            "SELECT "
            "SUM(CASE WHEN analysis_status = 'ok' AND is_missing = 0 "
            "THEN 1 ELSE 0 END) AS ok_cnt, "
            "SUM(CASE WHEN analysis_status = 'failed' AND is_missing = 0 "
            "THEN 1 ELSE 0 END) AS fail_cnt "
            "FROM smart_media_assets WHERE collection_id = ?",
            (col_id,),
        ).fetchone()
        pending_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM smart_duplicate_groups "
            "WHERE collection_id = ? AND status = 'pending'",
            (col_id,),
        ).fetchone()

        return SmartCollectionSummary(
            id=col_id,
            name=str(row["name"]),
            folder_name=folder_name,
            folder_path=str(col_dir),
            category=(row["category"] if "category" in row.keys() else None),
            thumbnail_path=thumb_path,
            storage_mode=str(row["storage_mode"] or "hardlink"),  # type: ignore[arg-type]
            image_counter=int(row["image_counter"] or 0),
            video_counter=int(row["video_counter"] or 0),
            manifest_revision=int(row["manifest_revision"] or 1),
            last_scan_at=row["last_scan_at"],
            last_scan_status=row["last_scan_status"],
            recovered_bytes_actual=int(row["recovered_bytes_actual"] or 0),
            excluded_duplicate_bytes=int(row["excluded_duplicate_bytes"] or 0),
            photos_count=photos_count,
            videos_count=videos_count,
            approved_count=len(items_rows),
            collection_size_bytes=logical_bytes,
            additional_physical_bytes=additional_bytes,
            indexed_count=int(idx_row["ok_cnt"] or 0) if idx_row else 0,
            pending_review_count=int(pending_row["cnt"] or 0) if pending_row else 0,
            failed_count=int(idx_row["fail_cnt"] or 0) if idx_row else 0,
            linked_sources=linked_sources,
            linked_platforms=platforms_seen,
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def get_collection_counters(self, collection_id: str) -> tuple[int, int, str, StorageMode]:
        with get_db_read_session(self.db_path) as conn:
            row = conn.execute(
                "SELECT image_counter, video_counter, folder_name, storage_mode "
                "FROM smart_collections WHERE id = ?",
                (collection_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Smart Collection '{collection_id}' not found.")
            return (
                int(row["image_counter"] or 0),
                int(row["video_counter"] or 0),
                str(row["folder_name"]),
                str(row["storage_mode"] or "hardlink"),  # type: ignore[return-value]
            )

    def set_collection_counters(
        self,
        collection_id: str,
        *,
        image_counter: int,
        video_counter: int,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            conn.execute(
                "UPDATE smart_collections SET image_counter = ?, video_counter = ?, "
                "updated_at = ? WHERE id = ?",
                (max(0, image_counter), max(0, video_counter), now, collection_id),
            )

    def update_collection_scan_meta(
        self,
        collection_id: str,
        *,
        last_scan_at: str | None = None,
        last_scan_status: str | None = None,
        excluded_bytes_delta: int = 0,
        recovered_bytes_delta: int = 0,
        bump_manifest_revision: bool = False,
    ) -> int:
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            conn.execute(
                """
                UPDATE smart_collections
                SET last_scan_at = COALESCE(?, last_scan_at),
                    last_scan_status = COALESCE(?, last_scan_status),
                    excluded_duplicate_bytes = MAX(0, excluded_duplicate_bytes + ?),
                    recovered_bytes_actual = MAX(0, recovered_bytes_actual + ?),
                    manifest_revision = manifest_revision + ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    last_scan_at,
                    last_scan_status,
                    int(excluded_bytes_delta),
                    int(recovered_bytes_delta),
                    1 if bump_manifest_revision else 0,
                    now,
                    collection_id,
                ),
            )
            row = conn.execute(
                "SELECT manifest_revision FROM smart_collections WHERE id = ?",
                (collection_id,),
            ).fetchone()
            return int(row["manifest_revision"] or 1) if row else 1

    # ------------------------------------------------------------------
    # Batched Assets & Fingerprints
    # ------------------------------------------------------------------

    def list_assets(
        self,
        collection_id: str,
        *,
        origin: str | None = None,
        include_missing: bool = False,
    ) -> list[SmartMediaAsset]:
        with get_db_read_session(self.db_path) as conn:
            sql = "SELECT * FROM smart_media_assets WHERE collection_id = ?"
            params: list[Any] = [collection_id]
            if origin is not None:
                sql += " AND origin = ?"
                params.append(origin)
            if not include_missing:
                sql += " AND is_missing = 0"
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_asset(r) for r in rows]

    @staticmethod
    def _row_to_asset(r: sqlite3.Row) -> SmartMediaAsset:
        return SmartMediaAsset(
            id=str(r["id"]),
            collection_id=str(r["collection_id"]),
            source_id=r["source_id"],
            origin=str(r["origin"]),  # type: ignore[arg-type]
            platform=str(r["platform"] or "Others"),
            relative_path=str(r["relative_path"]),
            filename=str(r["filename"]),
            media_type=str(r["media_type"]),  # type: ignore[arg-type]
            extension=str(r["extension"] or ""),
            file_size=int(r["file_size"] or 0),
            mtime_ns=int(r["mtime_ns"] or 0),
            file_inode=int(r["file_inode"] or 0),
            width=r["width"],
            height=r["height"],
            duration_seconds=r["duration_seconds"],
            fps=r["fps"],
            bitrate_bps=r["bitrate_bps"],
            has_audio=bool(r["has_audio"]),
            video_codec=r["video_codec"],
            audio_codec=r["audio_codec"],
            sharpness_score=r["sharpness_score"],
            analysis_status=str(r["analysis_status"] or "pending"),
            analysis_error=r["analysis_error"],
            last_analyzed_at=r["last_analyzed_at"],
            is_missing=bool(r["is_missing"]),
        )

    def upsert_assets_batch(self, assets: list[SmartMediaAsset]) -> None:
        if not assets:
            return
        with get_db_session(self.db_path) as conn:
            conn.executemany(
                """
                INSERT INTO smart_media_assets (
                    id, collection_id, source_id, origin, platform, relative_path, filename,
                    media_type, extension, file_size, mtime_ns, file_inode,
                    width, height, duration_seconds, fps, bitrate_bps, has_audio,
                    video_codec, audio_codec, sharpness_score,
                    analysis_status, analysis_error, last_analyzed_at, is_missing
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(collection_id, origin, relative_path) DO UPDATE SET
                    source_id = COALESCE(excluded.source_id, smart_media_assets.source_id),
                    platform = excluded.platform,
                    filename = excluded.filename,
                    media_type = excluded.media_type,
                    extension = excluded.extension,
                    file_size = excluded.file_size,
                    mtime_ns = excluded.mtime_ns,
                    file_inode = excluded.file_inode,
                    width = COALESCE(excluded.width, smart_media_assets.width),
                    height = COALESCE(excluded.height, smart_media_assets.height),
                    duration_seconds = COALESCE(
                        excluded.duration_seconds, smart_media_assets.duration_seconds
                    ),
                    fps = COALESCE(excluded.fps, smart_media_assets.fps),
                    bitrate_bps = COALESCE(excluded.bitrate_bps, smart_media_assets.bitrate_bps),
                    has_audio = MAX(smart_media_assets.has_audio, excluded.has_audio),
                    video_codec = COALESCE(excluded.video_codec, smart_media_assets.video_codec),
                    audio_codec = COALESCE(excluded.audio_codec, smart_media_assets.audio_codec),
                    sharpness_score = COALESCE(
                        excluded.sharpness_score, smart_media_assets.sharpness_score
                    ),
                    analysis_status = excluded.analysis_status,
                    analysis_error = excluded.analysis_error,
                    last_analyzed_at = COALESCE(
                        excluded.last_analyzed_at, smart_media_assets.last_analyzed_at
                    ),
                    is_missing = excluded.is_missing
                """,
                [
                    (
                        a.id,
                        a.collection_id,
                        a.source_id,
                        a.origin,
                        a.platform,
                        a.relative_path,
                        a.filename,
                        a.media_type,
                        a.extension,
                        a.file_size,
                        a.mtime_ns,
                        a.file_inode,
                        a.width,
                        a.height,
                        a.duration_seconds,
                        a.fps,
                        a.bitrate_bps,
                        1 if a.has_audio else 0,
                        a.video_codec,
                        a.audio_codec,
                        a.sharpness_score,
                        a.analysis_status,
                        a.analysis_error,
                        a.last_analyzed_at,
                        1 if a.is_missing else 0,
                    )
                    for a in assets
                ],
            )

    def mark_missing_assets(
        self, collection_id: str, present_keys: set[tuple[str, str]]
    ) -> int:
        """Mark previously indexed assets not present on disk cleanly without deleting rows."""
        with get_db_session(self.db_path) as conn:
            rows = conn.execute(
                "SELECT id, origin, relative_path, is_missing FROM smart_media_assets "
                "WHERE collection_id = ?",
                (collection_id,),
            ).fetchall()
            to_mark_missing = []
            to_mark_present = []
            for r in rows:
                key = (str(r["origin"]), str(r["relative_path"]))
                in_disk = key in present_keys
                was_missing = bool(r["is_missing"])
                if not in_disk and not was_missing:
                    to_mark_missing.append((str(r["id"]),))
                elif in_disk and was_missing:
                    to_mark_present.append((str(r["id"]),))
            if to_mark_missing:
                conn.executemany(
                    "UPDATE smart_media_assets SET is_missing = 1 WHERE id = ?",
                    to_mark_missing,
                )
            if to_mark_present:
                conn.executemany(
                    "UPDATE smart_media_assets SET is_missing = 0 WHERE id = ?",
                    to_mark_present,
                )
            return len(to_mark_missing)

    def get_fingerprints_map(self, collection_id: str) -> dict[str, SmartMediaFingerprint]:
        with get_db_read_session(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM smart_media_fingerprints WHERE collection_id = ?",
                (collection_id,),
            ).fetchall()
            out: dict[str, SmartMediaFingerprint] = {}
            for r in rows:
                fp = self._row_to_fingerprint(r)
                out[fp.asset_id] = fp
            return out

    @staticmethod
    def _row_to_fingerprint(r: sqlite3.Row) -> SmartMediaFingerprint:
        return SmartMediaFingerprint(
            asset_id=str(r["asset_id"]),
            collection_id=str(r["collection_id"]),
            algo_version=int(r["algo_version"] or SC_ALGO_VERSION),
            schema_version=int(r["schema_version"] or SC_MANIFEST_SCHEMA_VERSION),
            exact_blake3=str(r["exact_blake3"] or ""),
            decoded_pixel_blake3=r["decoded_pixel_blake3"],
            phash_64=r["phash_64"],
            dhash_64=r["dhash_64"],
            pdq_256=r["pdq_256"],
            region_hashes=json.loads(r["region_hashes_json"] or "[]"),
            color_hist=json.loads(r["color_hist_json"] or "[]"),
            video_frames=json.loads(r["video_frames_json"] or "[]"),
            audio_fp=r["audio_fp"],
            updated_at=str(r["updated_at"]),
        )

    def upsert_fingerprints_batch(self, fingerprints: list[SmartMediaFingerprint]) -> None:
        if not fingerprints:
            return
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            conn.executemany(
                """
                INSERT INTO smart_media_fingerprints (
                    asset_id, collection_id, algo_version, schema_version,
                    exact_blake3, decoded_pixel_blake3, phash_64, dhash_64, pdq_256,
                    region_hashes_json, color_hist_json, video_frames_json, audio_fp, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(asset_id) DO UPDATE SET
                    algo_version = excluded.algo_version,
                    schema_version = excluded.schema_version,
                    exact_blake3 = COALESCE(
                        NULLIF(excluded.exact_blake3, ''), smart_media_fingerprints.exact_blake3
                    ),
                    decoded_pixel_blake3 = COALESCE(
                        excluded.decoded_pixel_blake3, smart_media_fingerprints.decoded_pixel_blake3
                    ),
                    phash_64 = COALESCE(excluded.phash_64, smart_media_fingerprints.phash_64),
                    dhash_64 = COALESCE(excluded.dhash_64, smart_media_fingerprints.dhash_64),
                    pdq_256 = COALESCE(excluded.pdq_256, smart_media_fingerprints.pdq_256),
                    region_hashes_json = excluded.region_hashes_json,
                    color_hist_json = excluded.color_hist_json,
                    video_frames_json = excluded.video_frames_json,
                    audio_fp = COALESCE(excluded.audio_fp, smart_media_fingerprints.audio_fp),
                    updated_at = excluded.updated_at
                """,
                [
                    (
                        fp.asset_id,
                        fp.collection_id,
                        fp.algo_version,
                        fp.schema_version,
                        fp.exact_blake3,
                        fp.decoded_pixel_blake3,
                        fp.phash_64,
                        fp.dhash_64,
                        fp.pdq_256,
                        json.dumps(fp.region_hashes),
                        json.dumps(fp.color_hist),
                        json.dumps(fp.video_frames),
                        fp.audio_fp,
                        fp.updated_at or now,
                    )
                    for fp in fingerprints
                ],
            )

    # ------------------------------------------------------------------
    # Collection Items, Duplicate Groups & Review Decisions
    # ------------------------------------------------------------------

    def list_collection_items(
        self, collection_id: str, *, status: str | None = "approved"
    ) -> list[SmartCollectionItem]:
        with get_db_read_session(self.db_path) as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM smart_collection_items "
                    "WHERE collection_id = ? AND status = ? ORDER BY imported_at DESC",
                    (collection_id, status),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM smart_collection_items WHERE collection_id = ? "
                    "ORDER BY imported_at DESC",
                    (collection_id,),
                ).fetchall()
            return [
                SmartCollectionItem(
                    id=str(r["id"]),
                    collection_id=str(r["collection_id"]),
                    asset_id=str(r["asset_id"]),
                    source_relative_path=str(r["source_relative_path"]),
                    source_platform=str(r["source_platform"] or "Others"),
                    collection_relative_path=str(r["collection_relative_path"]),
                    media_type=str(r["media_type"]),  # type: ignore[arg-type]
                    filename=str(r["filename"]),
                    file_size=int(r["file_size"] or 0),
                    storage_mode_used=str(r["storage_mode_used"] or "hardlink"),  # type: ignore[arg-type]
                    exact_blake3=str(r["exact_blake3"] or ""),
                    status=str(r["status"] or "approved"),
                    imported_at=str(r["imported_at"]),
                    updated_at=str(r["updated_at"]),
                )
                for r in rows
            ]

    def upsert_collection_items_batch(self, items: list[SmartCollectionItem]) -> None:
        if not items:
            return
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            conn.executemany(
                """
                INSERT INTO smart_collection_items (
                    id, collection_id, asset_id, source_relative_path, source_platform,
                    collection_relative_path, media_type, filename, file_size,
                    storage_mode_used, exact_blake3, status, imported_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(collection_id, collection_relative_path) DO UPDATE SET
                    asset_id = excluded.asset_id,
                    source_relative_path = excluded.source_relative_path,
                    source_platform = excluded.source_platform,
                    filename = excluded.filename,
                    file_size = excluded.file_size,
                    storage_mode_used = excluded.storage_mode_used,
                    exact_blake3 = excluded.exact_blake3,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                [
                    (
                        it.id,
                        it.collection_id,
                        it.asset_id,
                        it.source_relative_path,
                        it.source_platform,
                        it.collection_relative_path,
                        it.media_type,
                        it.filename,
                        it.file_size,
                        it.storage_mode_used,
                        it.exact_blake3,
                        it.status,
                        it.imported_at or now,
                        it.updated_at or now,
                    )
                    for it in items
                ],
            )

    def delete_collection_items_batch(
        self, collection_id: str, item_ids: list[str]
    ) -> list[SmartCollectionItem]:
        """Remove approved collection items and their collection-origin assets from SQLite."""
        cleaned = [str(iid).strip() for iid in item_ids if str(iid).strip()]
        if not cleaned:
            return []
        with get_db_session(self.db_path) as conn:
            placeholders = ",".join("?" for _ in cleaned)
            rows = conn.execute(
                f"SELECT * FROM smart_collection_items "
                f"WHERE collection_id = ? AND id IN ({placeholders})",
                [collection_id, *cleaned],
            ).fetchall()
            if not rows:
                return []
            deleted_items = [
                SmartCollectionItem(
                    id=str(r["id"]),
                    collection_id=str(r["collection_id"]),
                    asset_id=str(r["asset_id"]),
                    source_relative_path=str(r["source_relative_path"]),
                    source_platform=str(r["source_platform"] or "Others"),
                    collection_relative_path=str(r["collection_relative_path"]),
                    media_type=str(r["media_type"]),  # type: ignore[arg-type]
                    filename=str(r["filename"]),
                    file_size=int(r["file_size"] or 0),
                    storage_mode_used=str(r["storage_mode_used"] or "hardlink"),  # type: ignore[arg-type]
                    exact_blake3=str(r["exact_blake3"] or ""),
                    status=str(r["status"] or "approved"),
                    imported_at=str(r["imported_at"]),
                    updated_at=str(r["updated_at"]),
                )
                for r in rows
            ]
            found_ids = [it.id for it in deleted_items]
            id_ph = ",".join("?" for _ in found_ids)
            conn.execute(
                f"DELETE FROM smart_collection_items WHERE collection_id = ? AND id IN ({id_ph})",
                [collection_id, *found_ids],
            )
            col_rels = [
                it.collection_relative_path
                for it in deleted_items
                if it.collection_relative_path
            ]
            if col_rels:
                rel_ph = ",".join("?" for _ in col_rels)
                conn.execute(
                    f"DELETE FROM smart_media_assets "
                    f"WHERE collection_id = ? AND origin = 'collection' "
                    f"AND relative_path IN ({rel_ph})",
                    [collection_id, *col_rels],
                )
            return deleted_items

    def resequence_collection_items_batch(
        self,
        collection_id: str,
        renames: list[tuple[str, str, str, str]],
        *,
        image_counter: int | None = None,
        video_counter: int | None = None,
    ) -> None:
        """Atomically apply sequential path/filename renames & reset naming counters in SQLite.

        Each tuple in ``renames`` is ``(item_id, old_rel, new_rel, new_filename)``.
        """
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            if renames:
                tmp_tag = f"__reseq_{uuid.uuid4().hex[:8]}__"

                def _remap_collection_asset(
                    old_aid: str, target_aid: str, target_rel: str, target_fn: str
                ) -> None:
                    row = conn.execute(
                        "SELECT * FROM smart_media_assets WHERE id = ? AND collection_id = ?",
                        (old_aid, collection_id),
                    ).fetchone()
                    if row is None:
                        return
                    if old_aid == target_aid:
                        conn.execute(
                            "UPDATE smart_media_assets "
                            "SET relative_path = ?, filename = ? WHERE id = ?",
                            (target_rel, target_fn, old_aid),
                        )
                        return
                    cols = [k for k in row.keys()]
                    vals = []
                    for k in cols:
                        if k == "id":
                            vals.append(target_aid)
                        elif k == "relative_path":
                            vals.append(target_rel)
                        elif k == "filename":
                            vals.append(target_fn)
                        else:
                            vals.append(row[k])
                    ph = ",".join("?" for _ in cols)
                    conn.execute(
                        f"INSERT INTO smart_media_assets ({','.join(cols)}) VALUES ({ph})",
                        vals,
                    )
                    conn.execute(
                        "UPDATE smart_media_fingerprints SET asset_id = ? WHERE asset_id = ?",
                        (target_aid, old_aid),
                    )
                    conn.execute(
                        "UPDATE smart_duplicate_group_members SET asset_id = ? WHERE asset_id = ?",
                        (target_aid, old_aid),
                    )
                    conn.execute(
                        "UPDATE smart_duplicate_groups SET recommended_asset_id = ? "
                        "WHERE collection_id = ? AND recommended_asset_id = ?",
                        (target_aid, collection_id, old_aid),
                    )
                    conn.execute(
                        "UPDATE smart_collection_items SET asset_id = ? "
                        "WHERE collection_id = ? AND asset_id = ?",
                        (target_aid, collection_id, old_aid),
                    )
                    conn.execute("DELETE FROM smart_media_assets WHERE id = ?", (old_aid,))

                # Pass 1: move collection items and collection-origin assets to unique temp keys
                staged_assets: list[tuple[str, str, str, str]] = []
                for idx, (item_id, old_rel, new_rel, new_fn) in enumerate(renames):
                    tmp_item_id = f"{tmp_tag}it_{idx}"
                    tmp_rel = f"{tmp_tag}rel_{idx}"
                    conn.execute(
                        "UPDATE smart_collection_items "
                        "SET id = ?, collection_relative_path = ? "
                        "WHERE id = ? AND collection_id = ?",
                        (tmp_item_id, tmp_rel, item_id, collection_id),
                    )
                    arow = conn.execute(
                        "SELECT id FROM smart_media_assets "
                        "WHERE collection_id = ? AND origin = 'collection' AND relative_path = ?",
                        (collection_id, old_rel),
                    ).fetchone()
                    if arow is not None:
                        old_aid = str(arow["id"])
                        tmp_aid = f"{tmp_tag}as_{idx}"
                        _remap_collection_asset(old_aid, tmp_aid, tmp_rel, new_fn)
                        final_aid = stable_id("sc_asset", collection_id, new_rel)
                        staged_assets.append((tmp_aid, final_aid, new_rel, new_fn))

                # Pass 2: assign final sequential paths & deterministic IDs
                rel_map: dict[str, str] = {}
                for idx, (_item_id, old_rel, new_rel, new_fn) in enumerate(renames):
                    tmp_item_id = f"{tmp_tag}it_{idx}"
                    new_item_id = stable_id("sc_item", collection_id, new_rel)
                    rel_map[old_rel] = new_rel
                    conn.execute(
                        "UPDATE smart_collection_items "
                        "SET id = ?, collection_relative_path = ?, filename = ?, updated_at = ? "
                        "WHERE id = ? AND collection_id = ?",
                        (new_item_id, new_rel, new_fn, now, tmp_item_id, collection_id),
                    )
                for tmp_aid, final_aid, new_rel, new_fn in staged_assets:
                    _remap_collection_asset(tmp_aid, final_aid, new_rel, new_fn)

                # Keep review decision provenance aligned with renamed collection paths
                dec_rows = conn.execute(
                    "SELECT * FROM smart_review_decisions WHERE collection_id = ?",
                    (collection_id,),
                ).fetchall()
                for dr in dec_rows:
                    ak = str(dr["asset_a_key"])
                    bk = str(dr["asset_b_key"])
                    kept = json.loads(dr["kept_keys_json"] or "[]")
                    excl = json.loads(dr["excluded_keys_json"] or "[]")
                    new_ak = rel_map.get(ak, ak)
                    new_bk = rel_map.get(bk, bk)
                    new_kept = [rel_map.get(k, k) for k in kept]
                    new_excl = [rel_map.get(k, k) for k in excl]
                    if (new_ak, new_bk, new_kept, new_excl) != (ak, bk, kept, excl):
                        pair_key = str(dr["pair_key"])
                        if not pair_key.startswith("manual_exclude|"):
                            a_norm, b_norm = (
                                (new_ak, new_bk) if new_ak <= new_bk else (new_bk, new_ak)
                            )
                            pair_key = f"{a_norm}||{b_norm}"
                        try:
                            conn.execute(
                                """
                                UPDATE smart_review_decisions
                                SET pair_key = ?, asset_a_key = ?, asset_b_key = ?,
                                    kept_keys_json = ?, excluded_keys_json = ?
                                WHERE id = ?
                                """,
                                (
                                    pair_key,
                                    new_ak,
                                    new_bk,
                                    json.dumps(new_kept),
                                    json.dumps(new_excl),
                                    str(dr["id"]),
                                ),
                            )
                        except sqlite3.IntegrityError:
                            pass

            if image_counter is not None and video_counter is not None:
                conn.execute(
                    "UPDATE smart_collections "
                    "SET image_counter = ?, video_counter = ?, updated_at = ? WHERE id = ?",
                    (image_counter, video_counter, now, collection_id),
                )
            elif image_counter is not None:
                conn.execute(
                    "UPDATE smart_collections SET image_counter = ?, updated_at = ? WHERE id = ?",
                    (image_counter, now, collection_id),
                )
            elif video_counter is not None:
                conn.execute(
                    "UPDATE smart_collections SET video_counter = ?, updated_at = ? WHERE id = ?",
                    (video_counter, now, collection_id),
                )

    def save_duplicate_groups_batch(
        self,
        collection_id: str,
        groups: list[SmartDuplicateGroup],
        *,
        clear_pending: bool = True,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            if clear_pending:
                conn.execute(
                    "DELETE FROM smart_duplicate_groups "
                    "WHERE collection_id = ? AND status IN ('pending', 'review_later')",
                    (collection_id,),
                )
            for grp in groups:
                conn.execute(
                    """
                    INSERT INTO smart_duplicate_groups (
                        id, collection_id, scan_id, media_type, match_kind, status,
                        recommended_asset_id, recommendation_reason, confidence,
                        summary_reason, selected_keeper_ids_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        scan_id = excluded.scan_id,
                        media_type = excluded.media_type,
                        match_kind = excluded.match_kind,
                        status = excluded.status,
                        recommended_asset_id = excluded.recommended_asset_id,
                        recommendation_reason = excluded.recommendation_reason,
                        confidence = excluded.confidence,
                        summary_reason = excluded.summary_reason,
                        selected_keeper_ids_json = excluded.selected_keeper_ids_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        grp.id,
                        collection_id,
                        grp.scan_id,
                        grp.media_type,
                        grp.match_kind,
                        grp.status,
                        grp.recommended_asset_id,
                        grp.recommendation_reason,
                        grp.confidence,
                        grp.summary_reason,
                        json.dumps(grp.selected_keeper_ids),
                        grp.created_at or now,
                        grp.updated_at or now,
                    ),
                )
                conn.execute(
                    "DELETE FROM smart_duplicate_group_members WHERE group_id = ?",
                    (grp.id,),
                )
                conn.executemany(
                    """
                    INSERT INTO smart_duplicate_group_members (
                        group_id, asset_id, is_existing_collection, similarity_score,
                        match_kind, match_reason, overlap_seconds, overlap_coverage,
                        quality_score, quality_notes, decision
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            grp.id,
                            m.asset_id,
                            1 if m.is_existing_collection else 0,
                            m.similarity_score,
                            m.match_kind,
                            m.match_reason,
                            m.overlap_seconds,
                            m.overlap_coverage,
                            m.quality_score,
                            m.quality_notes,
                            m.decision,
                        )
                        for m in grp.members
                    ],
                )

    def list_duplicate_groups(
        self,
        collection_id: str,
        *,
        status: str | None = None,
        download_dir: Path | None = None,
    ) -> list[SmartDuplicateGroup]:
        base_dl = Path(download_dir) if download_dir else default_config.download_dir
        with get_db_read_session(self.db_path) as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM smart_duplicate_groups "
                    "WHERE collection_id = ? AND status = ? ORDER BY created_at DESC",
                    (collection_id, status),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM smart_duplicate_groups "
                    "WHERE collection_id = ? ORDER BY created_at DESC",
                    (collection_id,),
                ).fetchall()
            if not rows:
                return []

            gids = [str(r["id"]) for r in rows]
            placeholders = ",".join("?" for _ in gids)
            member_rows = conn.execute(
                f"""
                SELECT m.*, a.platform, a.relative_path, a.filename, a.media_type,
                       a.file_size, a.width, a.height, a.duration_seconds,
                       a.fps, a.bitrate_bps, a.has_audio, a.video_codec, a.sharpness_score
                FROM smart_duplicate_group_members m
                JOIN smart_media_assets a ON a.id = m.asset_id
                WHERE m.group_id IN ({placeholders})
                ORDER BY m.is_existing_collection DESC, m.quality_score DESC, a.file_size DESC
                """,
                gids,
            ).fetchall()

            members_by_group: dict[str, list[SmartDuplicateMember]] = {gid: [] for gid in gids}
            rec_by_group = {str(r["id"]): r["recommended_asset_id"] for r in rows}
            for mr in member_rows:
                gid = str(mr["group_id"])
                aid = str(mr["asset_id"])
                rel = str(mr["relative_path"])
                abs_path: str | None = None
                try:
                    resolved = resolve_safe_relative(rel, base_dl)
                    if resolved.exists():
                        abs_path = str(resolved)
                except Exception:
                    abs_path = None
                members_by_group.setdefault(gid, []).append(
                    SmartDuplicateMember(
                        group_id=gid,
                        asset_id=aid,
                        is_existing_collection=bool(mr["is_existing_collection"]),
                        similarity_score=float(mr["similarity_score"] or 0.0),
                        match_kind=str(mr["match_kind"] or "visual"),  # type: ignore[arg-type]
                        match_reason=str(mr["match_reason"] or ""),
                        overlap_seconds=mr["overlap_seconds"],
                        overlap_coverage=mr["overlap_coverage"],
                        quality_score=float(mr["quality_score"] or 0.0),
                        quality_notes=str(mr["quality_notes"] or ""),
                        decision=str(mr["decision"] or "pending"),
                        platform=str(mr["platform"] or "Others"),
                        relative_path=rel,
                        absolute_path=abs_path,
                        filename=str(mr["filename"]),
                        media_type=str(mr["media_type"] or "image"),  # type: ignore[arg-type]
                        file_size=int(mr["file_size"] or 0),
                        width=mr["width"],
                        height=mr["height"],
                        duration_seconds=mr["duration_seconds"],
                        fps=mr["fps"],
                        bitrate_bps=mr["bitrate_bps"],
                        has_audio=bool(mr["has_audio"]),
                        video_codec=mr["video_codec"],
                        sharpness_score=mr["sharpness_score"],
                        is_recommended=(rec_by_group.get(gid) == aid),
                    )
                )

            return [
                SmartDuplicateGroup(
                    id=str(r["id"]),
                    collection_id=collection_id,
                    scan_id=r["scan_id"],
                    media_type=str(r["media_type"]),  # type: ignore[arg-type]
                    match_kind=str(r["match_kind"] or "visual"),  # type: ignore[arg-type]
                    status=str(r["status"] or "pending"),
                    recommended_asset_id=r["recommended_asset_id"],
                    recommendation_reason=r["recommendation_reason"],
                    confidence=float(r["confidence"] or 0.0),
                    summary_reason=r["summary_reason"],
                    selected_keeper_ids=json.loads(r["selected_keeper_ids_json"] or "[]"),
                    members=members_by_group.get(str(r["id"]), []),
                    created_at=str(r["created_at"]),
                    updated_at=str(r["updated_at"]),
                )
                for r in rows
            ]

    def update_group_selection(
        self, group_id: str, selected_keeper_ids: list[str], *, status: str | None = None
    ) -> None:
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            if status:
                conn.execute(
                    "UPDATE smart_duplicate_groups SET selected_keeper_ids_json = ?, "
                    "status = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(list(dict.fromkeys(selected_keeper_ids))), status, now, group_id),
                )
            else:
                conn.execute(
                    "UPDATE smart_duplicate_groups SET selected_keeper_ids_json = ?, "
                    "updated_at = ? WHERE id = ?",
                    (json.dumps(list(dict.fromkeys(selected_keeper_ids))), now, group_id),
                )

    def mark_group_resolved(
        self,
        group_id: str,
        *,
        status: str = "resolved",
        selected_keeper_ids: list[str] | None = None,
        member_decisions: dict[str, str] | None = None,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            if selected_keeper_ids is not None:
                conn.execute(
                    "UPDATE smart_duplicate_groups SET status = ?, selected_keeper_ids_json = ?, "
                    "updated_at = ? WHERE id = ?",
                    (status, json.dumps(list(dict.fromkeys(selected_keeper_ids))), now, group_id),
                )
            else:
                conn.execute(
                    "UPDATE smart_duplicate_groups SET status = ?, updated_at = ? WHERE id = ?",
                    (status, now, group_id),
                )
            if member_decisions:
                conn.executemany(
                    "UPDATE smart_duplicate_group_members SET decision = ? "
                    "WHERE group_id = ? AND asset_id = ?",
                    [(dec, group_id, aid) for aid, dec in member_decisions.items()],
                )

    def upsert_review_decisions_batch(self, decisions: list[SmartReviewDecision]) -> None:
        if not decisions:
            return
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            conn.executemany(
                """
                INSERT INTO smart_review_decisions (
                    id, collection_id, pair_key, asset_a_key, asset_b_key,
                    decision_type, kept_keys_json, excluded_keys_json, decided_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(collection_id, pair_key) DO UPDATE SET
                    decision_type = excluded.decision_type,
                    kept_keys_json = excluded.kept_keys_json,
                    excluded_keys_json = excluded.excluded_keys_json,
                    decided_at = excluded.decided_at
                """,
                [
                    (
                        d.id,
                        d.collection_id,
                        d.pair_key,
                        d.asset_a_key,
                        d.asset_b_key,
                        d.decision_type,
                        json.dumps(d.kept_keys),
                        json.dumps(d.excluded_keys),
                        d.decided_at or now,
                    )
                    for d in decisions
                ],
            )

    def list_review_decisions(self, collection_id: str) -> list[SmartReviewDecision]:
        with get_db_read_session(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM smart_review_decisions WHERE collection_id = ? "
                "ORDER BY decided_at DESC",
                (collection_id,),
            ).fetchall()
            return [
                SmartReviewDecision(
                    id=str(r["id"]),
                    collection_id=str(r["collection_id"]),
                    pair_key=str(r["pair_key"]),
                    asset_a_key=str(r["asset_a_key"]),
                    asset_b_key=str(r["asset_b_key"]),
                    decision_type=str(r["decision_type"]),  # type: ignore[arg-type]
                    kept_keys=json.loads(r["kept_keys_json"] or "[]"),
                    excluded_keys=json.loads(r["excluded_keys_json"] or "[]"),
                    decided_at=str(r["decided_at"]),
                )
                for r in rows
            ]

    # ------------------------------------------------------------------
    # Scan Sessions & Storage Operations
    # ------------------------------------------------------------------

    def save_scan_session(self, session: SmartScanSession) -> None:
        with get_db_session(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO smart_scan_sessions (
                    id, collection_id, scan_type, status, phase,
                    discovered_files, previously_indexed, reused_fingerprints,
                    newly_analyzed, remaining_files, duplicate_candidates,
                    duplicate_groups, unique_auto_imported, failed_files,
                    error_message, checkpoint_json, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    status = excluded.status,
                    phase = excluded.phase,
                    discovered_files = excluded.discovered_files,
                    previously_indexed = excluded.previously_indexed,
                    reused_fingerprints = excluded.reused_fingerprints,
                    newly_analyzed = excluded.newly_analyzed,
                    remaining_files = excluded.remaining_files,
                    duplicate_candidates = excluded.duplicate_candidates,
                    duplicate_groups = excluded.duplicate_groups,
                    unique_auto_imported = excluded.unique_auto_imported,
                    failed_files = excluded.failed_files,
                    error_message = excluded.error_message,
                    checkpoint_json = excluded.checkpoint_json,
                    finished_at = excluded.finished_at
                """,
                (
                    session.id,
                    session.collection_id,
                    session.scan_type,
                    session.status,
                    session.phase,
                    session.discovered_files,
                    session.previously_indexed,
                    session.reused_fingerprints,
                    session.newly_analyzed,
                    session.remaining_files,
                    session.duplicate_candidates,
                    session.duplicate_groups,
                    session.unique_auto_imported,
                    session.failed_files,
                    session.error_message,
                    json.dumps(session.checkpoint),
                    session.started_at,
                    session.finished_at,
                ),
            )

    def get_latest_scan_session(self, collection_id: str) -> SmartScanSession | None:
        with get_db_read_session(self.db_path) as conn:
            r = conn.execute(
                "SELECT * FROM smart_scan_sessions WHERE collection_id = ? "
                "ORDER BY started_at DESC LIMIT 1",
                (collection_id,),
            ).fetchone()
            if r is None:
                return None
            return SmartScanSession(
                id=str(r["id"]),
                collection_id=str(r["collection_id"]),
                scan_type=str(r["scan_type"] or "incremental"),  # type: ignore[arg-type]
                status=str(r["status"] or "queued"),
                phase=str(r["phase"] or "idle"),
                discovered_files=int(r["discovered_files"] or 0),
                previously_indexed=int(r["previously_indexed"] or 0),
                reused_fingerprints=int(r["reused_fingerprints"] or 0),
                newly_analyzed=int(r["newly_analyzed"] or 0),
                remaining_files=int(r["remaining_files"] or 0),
                duplicate_candidates=int(r["duplicate_candidates"] or 0),
                duplicate_groups=int(r["duplicate_groups"] or 0),
                unique_auto_imported=int(r["unique_auto_imported"] or 0),
                failed_files=int(r["failed_files"] or 0),
                error_message=r["error_message"],
                checkpoint=json.loads(r["checkpoint_json"] or "{}"),
                started_at=str(r["started_at"]),
                finished_at=r["finished_at"],
            )

    def record_storage_operation(self, op: SmartStorageOperation) -> None:
        with get_db_session(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO smart_storage_operations (
                    id, collection_id, operation_type, status,
                    source_path, dest_path, quarantine_path,
                    logical_bytes, physical_bytes_delta, details_json,
                    created_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    status = excluded.status,
                    physical_bytes_delta = excluded.physical_bytes_delta,
                    details_json = excluded.details_json,
                    completed_at = excluded.completed_at
                """,
                (
                    op.id,
                    op.collection_id,
                    op.operation_type,
                    op.status,
                    op.source_path,
                    op.dest_path,
                    op.quarantine_path,
                    op.logical_bytes,
                    op.physical_bytes_delta,
                    json.dumps(op.details),
                    op.created_at,
                    op.completed_at,
                ),
            )

    def get_storage_operation(self, op_id: str) -> SmartStorageOperation | None:
        with get_db_read_session(self.db_path) as conn:
            r = conn.execute(
                "SELECT * FROM smart_storage_operations WHERE id = ?", (op_id,)
            ).fetchone()
            if r is None:
                return None
            return SmartStorageOperation(
                id=str(r["id"]),
                collection_id=str(r["collection_id"]),
                operation_type=str(r["operation_type"]),
                status=str(r["status"]),
                source_path=r["source_path"],
                dest_path=r["dest_path"],
                quarantine_path=r["quarantine_path"],
                logical_bytes=int(r["logical_bytes"] or 0),
                physical_bytes_delta=int(r["physical_bytes_delta"] or 0),
                details=json.loads(r["details_json"] or "{}"),
                created_at=str(r["created_at"]),
                completed_at=r["completed_at"],
            )
