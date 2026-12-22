"""High-level repository layer for SQLite persistence operations."""

import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..core.config import default_config
from ..core.logging import get_logger
from ..exceptions.base import DatabaseError
from ..models.media import MediaFormatInfo, MediaItem, MediaType
from ..models.post import Post, PostType
from ..models.quality import ImageFormat, VideoContainer, VideoResolution
from ..models.queue import DownloadTask, TaskStatus
from ..models.url import ClassifiedUrl
from .connection import (
    ensure_database_initialized,
    get_db_connection,
    get_db_read_session,
    get_db_session,
)

logger = get_logger("db.repository")


class MediaRepository:
    """Repository handling all local SQLite database queries and transactions."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = db_path
        self._auth_cache_lock = threading.Lock()
        self._domain_headers_cache: dict[str, dict[str, str]] | None = None
        self._cookie_profiles_cache: list[Any] | None = None
        ensure_database_initialized(self.db_path)
        self.load_saved_preferences()

    def _row_to_media_item(
        self,
        row: sqlite3.Row,
        id_key: str = "id",
        created_key: str = "created_at",
    ) -> MediaItem:
        """Transform a SQLite media_items row into a typed MediaItem domain model.

        Joined queries alias the media columns (``m_id``, ``m_created_at``)
        because ``t.*`` exposes a task ``id``/``created_at`` under the same
        names, and sqlite3.Row resolves duplicates to the first column.
        """
        formats_raw = json.loads(row["available_formats_json"] or "[]")
        formats = [MediaFormatInfo.model_validate(f) for f in formats_raw]
        metadata_extra = json.loads(row["metadata_extra_json"] or "{}")

        created_at = row[created_key]
        if isinstance(created_at, str):
            try:
                created_at = datetime.fromisoformat(created_at)
            except ValueError:
                created_at = datetime.now(UTC)

        columns = set(row.keys())
        return MediaItem(
            id=row[id_key],
            source_url=row["source_url"],
            media_type=MediaType(row["media_type"]),
            title=row["title"],
            author=row["author"],
            thumbnail_url=row["thumbnail_url"],
            original_url=row["original_url"],
            duration_seconds=row["duration_seconds"],
            width=row["width"],
            height=row["height"],
            filesize_bytes=row["filesize_bytes"],
            available_formats=formats,
            created_at=created_at,
            metadata_extra=metadata_extra,
            provider=row["provider"] if "provider" in columns else None,
            provider_media_id=row["provider_media_id"] if "provider_media_id" in columns else None,
            post_id=row["post_id"] if "post_id" in columns else None,
            post_url=row["post_url"] if "post_url" in columns else None,
            attachment_index=row["attachment_index"] if "attachment_index" in columns else 0,
            mime_type=row["mime_type"] if "mime_type" in columns else None,
            extension=row["extension"] if "extension" in columns else None,
            is_thumbnail=bool(row["is_thumbnail"]) if "is_thumbnail" in columns else False,
        )

    @staticmethod
    def _media_row(
        item: MediaItem, now: str, is_saved: int = 0, media_id: str | None = None
    ) -> tuple[Any, ...]:
        """Serialize a MediaItem into the full media_items column tuple (V5)."""
        return (
            media_id or item.id,
            item.source_url,
            str(item.media_type),
            item.title,
            item.author,
            item.thumbnail_url,
            item.original_url,
            item.duration_seconds,
            item.width,
            item.height,
            item.filesize_bytes,
            json.dumps([f.model_dump() for f in item.available_formats]),
            json.dumps(item.metadata_extra),
            item.provider,
            item.provider_media_id,
            item.post_id,
            item.post_url,
            item.attachment_index,
            item.mime_type,
            item.extension,
            1 if item.is_thumbnail else 0,
            is_saved,
            now,
        )

    _MEDIA_INSERT_SQL = """
        INSERT INTO media_items (
            id, source_url, media_type, title, author,
            thumbnail_url, original_url, duration_seconds,
            width, height, filesize_bytes,
            available_formats_json, metadata_extra_json,
            provider, provider_media_id, post_id, post_url,
            attachment_index, mime_type, extension, is_thumbnail,
            is_saved, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            title = excluded.title,
            author = excluded.author,
            thumbnail_url = excluded.thumbnail_url,
            available_formats_json = excluded.available_formats_json,
            metadata_extra_json = excluded.metadata_extra_json,
            provider = excluded.provider,
            provider_media_id = excluded.provider_media_id,
            post_id = excluded.post_id,
            post_url = excluded.post_url,
            attachment_index = excluded.attachment_index,
            mime_type = excluded.mime_type,
            extension = excluded.extension,
            is_thumbnail = excluded.is_thumbnail,
            is_saved = MAX(media_items.is_saved, excluded.is_saved)
    """

    def _canonical_media_id(self, conn: sqlite3.Connection, item: MediaItem) -> str:
        """Reuse the stored row id when this provider identity already exists.

        The partial unique index on ``(provider, provider_media_id)`` is stricter
        than the primary key, so an identity-aware lookup keeps legacy or
        reseeded rows from colliding on insert.
        """
        if not item.provider_media_id:
            return item.id
        row = conn.execute(
            "SELECT id FROM media_items WHERE provider = ? AND provider_media_id = ?",
            (item.provider, item.provider_media_id),
        ).fetchone()
        return str(row["id"]) if row else item.id

    def _upsert_media(
        self,
        conn: sqlite3.Connection,
        item: MediaItem,
        now: str,
        is_saved: int = 0,
    ) -> bool:
        """Insert or update one media row; returns True when it was new."""
        media_id = self._canonical_media_id(conn, item)
        existed = (
            conn.execute("SELECT 1 FROM media_items WHERE id = ?", (media_id,)).fetchone()
            is not None
        )
        conn.execute(
            self._MEDIA_INSERT_SQL,
            self._media_row(item, now, is_saved, media_id=media_id),
        )
        return not existed

    def create_scan(
        self,
        classified: ClassifiedUrl,
        provider: str | None = None,
        status: str = "running",
    ) -> str:
        """Create a scan history row up front so progress can be persisted incrementally."""
        scan_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO scan_history (
                    id, raw_url, normalized_url, category, platform,
                    domain, title_hint, author_hint, item_count, is_supported,
                    scanned_at, status, provider
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (
                    scan_id,
                    classified.raw_url,
                    classified.normalized_url,
                    str(classified.category),
                    classified.platform,
                    classified.domain,
                    classified.title_hint,
                    classified.author_hint,
                    1 if classified.is_supported else 0,
                    now,
                    status,
                    provider,
                ),
            )
        return scan_id

    def save_scan_post(self, scan_id: str, post: Post, order: int = 0) -> int:
        """Persist one post, its attachments, and the scan junction rows.

        Returns the number of newly inserted media rows (duplicates are skipped
        by stable identity, so rescans do not inflate the library).
        """
        return self.save_scan_posts(scan_id, [(post, order)])

    def _canonical_post_id(self, conn: sqlite3.Connection, post: Post) -> str:
        """Reuse the stored row id when this provider post identity already exists.

        ``posts`` has a partial unique index on ``(provider, provider_post_id)``
        that is stricter than the primary key, so identity-aware lookup keeps a
        changed post key from aborting the whole batch transaction.
        """
        if not post.provider_post_id:
            return post.id
        row = conn.execute(
            "SELECT id FROM posts WHERE provider = ? AND provider_post_id = ?",
            (post.provider, post.provider_post_id),
        ).fetchone()
        return str(row["id"]) if row else post.id

    def save_scan_posts(self, scan_id: str, posts: list[tuple[Post, int]]) -> int:
        """Persist many posts in a single transaction.

        One session per post makes large channel scans thousands of tiny
        transactions; batching keeps discovery fast while remaining incremental.
        """
        if not posts:
            return 0
        now = datetime.now(UTC).isoformat()
        was_new = 0
        with get_db_session(self.db_path) as conn:
            for post, order in posts:
                post_id = self._canonical_post_id(conn, post)
                conn.execute(
                    """
                    INSERT INTO posts (
                        id, provider, provider_post_id, source_url, post_url,
                        author, title, post_type, created_at, metadata_extra_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        provider = excluded.provider,
                        provider_post_id = excluded.provider_post_id,
                        author = excluded.author,
                        title = excluded.title,
                        post_type = excluded.post_type,
                        metadata_extra_json = excluded.metadata_extra_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        post_id,
                        post.provider,
                        post.provider_post_id,
                        post.source_url,
                        post.post_url,
                        post.author,
                        post.title,
                        str(post.post_type),
                        post.created_at.isoformat() if post.created_at else None,
                        json.dumps(post.metadata_extra),
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO scan_history_posts (scan_id, post_id, item_order)
                    VALUES (?, ?, ?)
                    ON CONFLICT(scan_id, post_id) DO UPDATE SET item_order = excluded.item_order
                    """,
                    (scan_id, post_id, order),
                )

                for item in post.media_items:
                    if item.post_id != post_id:
                        item = item.model_copy(update={"post_id": post_id})
                    if self._upsert_media(conn, item, now):
                        was_new += 1
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO scan_history_items (scan_id, media_id, item_order)
                        VALUES (?, ?, ?)
                        """,
                        (
                            scan_id,
                            self._canonical_media_id(conn, item),
                            order * 1000 + item.attachment_index,
                        ),
                    )
        return was_new

    def finalize_scan(
        self,
        scan_id: str,
        status: str,
        *,
        posts_count: int = 0,
        images_count: int = 0,
        videos_count: int = 0,
        pages_fetched: int = 0,
        stop_reason: str | None = None,
        error: str | None = None,
    ) -> None:
        """Mark a scan finished and store its aggregate counts."""
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            conn.execute(
                """
                UPDATE scan_history SET
                    status = ?,
                    item_count = ?,
                    posts_count = ?,
                    images_count = ?,
                    videos_count = ?,
                    pages_fetched = ?,
                    stop_reason = ?,
                    completed_at = ?,
                    platform = COALESCE(platform, NULL)
                WHERE id = ?
                """,
                (
                    status,
                    images_count + videos_count,
                    posts_count,
                    images_count,
                    videos_count,
                    pages_fetched,
                    stop_reason or error,
                    now,
                    scan_id,
                ),
            )

    def get_scan_posts(self, scan_id: str) -> list[Post]:
        """Load the posts discovered by a scan, each with its media items."""
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT p.*
                FROM scan_history_posts shp
                JOIN posts p ON shp.post_id = p.id
                WHERE shp.scan_id = ?
                ORDER BY shp.item_order ASC
                """,
                (scan_id,),
            )
            post_rows = cursor.fetchall()
            posts: list[Post] = []
            for row in post_rows:
                item_rows = cursor.execute(
                    "SELECT * FROM media_items WHERE post_id = ? "
                    "ORDER BY attachment_index ASC",
                    (row["id"],),
                ).fetchall()
                posts.append(
                    Post(
                        id=row["id"],
                        provider=row["provider"],
                        provider_post_id=row["provider_post_id"],
                        source_url=row["source_url"],
                        post_url=row["post_url"],
                        author=row["author"],
                        title=row["title"],
                        post_type=PostType(row["post_type"]),
                        media_items=[self._row_to_media_item(r) for r in item_rows],
                        created_at=datetime.fromisoformat(row["created_at"])
                        if row["created_at"]
                        else None,
                        metadata_extra=json.loads(row["metadata_extra_json"] or "{}"),
                    )
                )
            return posts
        finally:
            conn.close()

    def get_library_stats(self) -> dict[str, Any]:
        """Aggregate real library numbers for the overview dashboard."""
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.cursor()
            media = cursor.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN media_type = 'image' THEN 1 ELSE 0 END) AS images,
                    SUM(CASE WHEN media_type = 'video' THEN 1 ELSE 0 END) AS videos,
                    SUM(CASE WHEN is_saved = 1 THEN 1 ELSE 0 END) AS saved
                FROM media_items
                """
            ).fetchone()
            scans = cursor.execute(
                "SELECT COUNT(*) AS total FROM scan_history WHERE status = 'completed'"
            ).fetchone()
            posts = cursor.execute("SELECT COUNT(*) AS total FROM posts").fetchone()
            downloads = cursor.execute(
                """
                SELECT
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed,
                    SUM(CASE WHEN status IN ('queued','downloading','merging') THEN 1 ELSE 0 END)
                        AS active
                FROM download_tasks
                """
            ).fetchone()
            return {
                "media_total": int(media["total"] or 0),
                "images": int(media["images"] or 0),
                "videos": int(media["videos"] or 0),
                "saved": int(media["saved"] or 0),
                "posts": int(posts["total"] or 0),
                "scans": int(scans["total"] or 0),
                "downloads_completed": int(downloads["completed"] or 0),
                "downloads_active": int(downloads["active"] or 0),
            }
        finally:
            conn.close()


    def save_scan_result(
        self,
        classified: ClassifiedUrl,
        items: list[MediaItem],
    ) -> str:
        """Persist a completed scan event and its discovered media items into the database."""
        provider = next((item.provider for item in items if item.provider), None)
        scan_id = self.create_scan(classified, provider=provider, status="completed")
        now = datetime.now(UTC).isoformat()

        media_rows = [self._media_row(item, now) for item in items]
        junction_rows = [(scan_id, item.id, idx) for idx, item in enumerate(items)]
        images = sum(1 for item in items if item.media_type == MediaType.IMAGE)
        videos = sum(1 for item in items if item.media_type == MediaType.VIDEO)

        with get_db_session(self.db_path) as conn:
            if media_rows:
                conn.executemany(self._MEDIA_INSERT_SQL, media_rows)
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO scan_history_items (scan_id, media_id, item_order)
                    VALUES (?, ?, ?)
                    """,
                    junction_rows,
                )
            conn.execute(
                """
                UPDATE scan_history SET
                    item_count = ?, images_count = ?, videos_count = ?,
                    pages_fetched = 1, completed_at = ?
                WHERE id = ?
                """,
                (len(items), images, videos, now, scan_id),
            )

        logger.info(f"Saved scan result {scan_id} with {len(items)} items.")
        return scan_id

    def get_scan_history(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        """Retrieve recent URL scan history records with preview thumbnail links."""
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT
                    s.id,
                    s.raw_url,
                    s.normalized_url,
                    s.category,
                    s.platform,
                    s.domain,
                    s.title_hint,
                    s.author_hint,
                    s.item_count,
                    s.is_supported,
                    s.scanned_at,
                    s.status,
                    s.provider,
                    s.posts_count,
                    s.images_count,
                    s.videos_count,
                    s.pages_fetched,
                    s.stop_reason,
                    s.completed_at,
                    COALESCE(s.hidden_from_scan_media, 0) AS hidden_from_scan_media,
                    (
                        SELECT m.thumbnail_url
                        FROM scan_history_items shi
                        JOIN media_items m ON shi.media_id = m.id
                        WHERE shi.scan_id = s.id AND m.thumbnail_url IS NOT NULL
                        ORDER BY shi.item_order ASC
                        LIMIT 1
                    ) AS preview_thumbnail
                FROM scan_history s
                ORDER BY s.scanned_at DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            )
            rows = cursor.fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def get_scan_items(self, scan_id: str) -> list[MediaItem]:
        """Retrieve all media items discovered during a specific scan event."""
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT m.*
                FROM scan_history_items shi
                JOIN media_items m ON shi.media_id = m.id
                WHERE shi.scan_id = ?
                ORDER BY shi.item_order ASC
                """,
                (scan_id,),
            )
            rows = cursor.fetchall()
            if rows:
                return [self._row_to_media_item(r) for r in rows]

            # Bulk scans persist posts/attachments instead of scan_history_items,
            # so fall back to the post linkage for V5-era scans.
            cursor.execute(
                """
                SELECT m.*
                FROM scan_history_posts shp
                JOIN media_items m ON m.post_id = shp.post_id
                WHERE shp.scan_id = ?
                ORDER BY shp.item_order ASC, m.attachment_index ASC, m.id ASC
                """,
                (scan_id,),
            )
            return [self._row_to_media_item(r) for r in cursor.fetchall()]
        finally:
            conn.close()

    def _cleanup_orphaned_scan_records(self, conn: sqlite3.Connection) -> None:
        """Delete orphaned posts and unsaved media rows not kept by downloads or remaining scans."""
        conn.execute(
            """
            DELETE FROM posts
            WHERE id NOT IN (SELECT DISTINCT post_id FROM scan_history_posts)
              AND id NOT IN (
                  SELECT DISTINCT post_id FROM media_items
                  WHERE post_id IS NOT NULL
                    AND (
                        is_saved = 1
                        OR id IN (SELECT media_id FROM download_tasks)
                        OR id IN (SELECT media_id FROM scan_history_items)
                    )
              )
            """
        )
        conn.execute(
            """
            DELETE FROM media_items
            WHERE is_saved = 0
              AND id NOT IN (SELECT media_id FROM scan_history_items)
              AND id NOT IN (SELECT media_id FROM download_tasks)
              AND (post_id IS NULL OR post_id NOT IN (SELECT post_id FROM scan_history_posts))
            """
        )

    def delete_workspace_scan(self, scan_id: str) -> bool:
        """Remove scan results from Scan Media while retaining the Scan History row."""
        with get_db_session(self.db_path) as conn:
            conn.execute("DELETE FROM scan_history_posts WHERE scan_id = ?", (scan_id,))
            conn.execute("DELETE FROM scan_history_items WHERE scan_id = ?", (scan_id,))
            self._cleanup_orphaned_scan_records(conn)
            cursor = conn.execute(
                "UPDATE scan_history SET hidden_from_scan_media = 1 WHERE id = ?",
                (scan_id,),
            )
            return cursor.rowcount > 0

    def clear_scan_history(self, scan_id: str | None = None) -> int:
        """Delete specific scan history record or clear all non-saved scan records."""
        with get_db_session(self.db_path) as conn:
            if scan_id:
                conn.execute("DELETE FROM scan_history_posts WHERE scan_id = ?", (scan_id,))
                conn.execute("DELETE FROM scan_history_items WHERE scan_id = ?", (scan_id,))
                cursor = conn.execute("DELETE FROM scan_history WHERE id = ?", (scan_id,))
                deleted = cursor.rowcount
            else:
                conn.execute("DELETE FROM scan_history_posts")
                conn.execute("DELETE FROM scan_history_items")
                cursor = conn.execute("DELETE FROM scan_history")
                deleted = cursor.rowcount
            self._cleanup_orphaned_scan_records(conn)
        return deleted

    def _resolve_canonical_media_ids(
        self, conn: sqlite3.Connection, items: list[MediaItem]
    ) -> dict[int, str]:
        """Batch-resolve canonical media_items IDs for items with provider_media_id."""
        provider_pairs: list[tuple[str, str]] = []
        seen_pairs: set[tuple[str, str]] = set()
        for item in items:
            if item.provider_media_id:
                pair = (item.provider, item.provider_media_id)
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    provider_pairs.append(pair)

        resolved_by_pair: dict[tuple[str, str], str] = {}
        if provider_pairs:
            # Query per unique provider to use the (provider, provider_media_id) index cleanly
            by_provider: dict[str, list[str]] = {}
            for provider, pm_id in provider_pairs:
                by_provider.setdefault(provider, []).append(pm_id)
            for provider, pm_ids in by_provider.items():
                for i in range(0, len(pm_ids), 200):
                    chunk = pm_ids[i : i + 200]
                    placeholders = ",".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"SELECT id, provider_media_id FROM media_items "
                        f"WHERE provider = ? AND provider_media_id IN ({placeholders})",
                        [provider, *chunk],
                    ).fetchall()
                    for row in rows:
                        resolved_by_pair[(provider, str(row["provider_media_id"]))] = str(row["id"])

        mapping: dict[int, str] = {}
        for idx, item in enumerate(items):
            if item.provider_media_id:
                mapping[idx] = resolved_by_pair.get(
                    (item.provider, item.provider_media_id), item.id
                )
            else:
                mapping[idx] = item.id
        return mapping

    def save_media_items(self, items: list[MediaItem], is_saved: bool = True) -> None:
        """Persist or update multiple media items in a single batch transaction."""
        if not items:
            return

        now = datetime.now(UTC).isoformat()
        saved_flag = 1 if is_saved else 0

        with get_db_session(self.db_path) as conn:
            id_map = self._resolve_canonical_media_ids(conn, items)
            rows = [
                self._media_row(item, now, saved_flag, media_id=id_map[idx])
                for idx, item in enumerate(items)
            ]
            conn.executemany(self._MEDIA_INSERT_SQL, rows)

    def save_media_item(self, item: MediaItem, is_saved: bool = True) -> None:
        """Persist or bookmark a single media item in the media library."""
        self.save_media_items([item], is_saved=is_saved)

    def get_saved_media(
        self,
        media_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[MediaItem]:
        """Query bookmarked media items from the media library."""
        return self.query_saved_media(media_type=media_type, limit=limit, offset=offset)

    def query_saved_media(
        self,
        query: str | None = None,
        media_type: str | None = None,
        container: str | None = None,
        sort_by: str = "newest",
        limit: int = 50,
        offset: int = 0,
    ) -> list[MediaItem]:
        """Search, filter, and sort bookmarked media items in the media library."""
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.cursor()
            conditions = ["is_saved = 1"]
            params: list[Any] = []

            if media_type and media_type.lower() != "all":
                conditions.append("media_type = ?")
                params.append(media_type.lower())

            if query and query.strip():
                q = f"%{query.strip()}%"
                conditions.append("(title LIKE ? OR author LIKE ? OR source_url LIKE ?)")
                params.extend([q, q, q])

            if container and container.lower() != "all":
                c = f"%{container.lower().strip()}%"
                conditions.append("LOWER(available_formats_json) LIKE ?")
                params.append(c)

            where_clause = " AND ".join(conditions)

            # Map sort keys to safe SQL ORDER BY clauses
            sort_map = {
                "newest": "created_at DESC",
                "oldest": "created_at ASC",
                "title": "title ASC, created_at DESC",
                "size_desc": "filesize_bytes DESC, created_at DESC",
                "size_asc": "filesize_bytes ASC, created_at DESC",
            }
            order_clause = sort_map.get(sort_by, "created_at DESC")

            sql = (
                f"SELECT * FROM media_items WHERE {where_clause} "
                f"ORDER BY {order_clause} LIMIT ? OFFSET ?"
            )
            params.extend([limit, offset])

            cursor.execute(sql, params)
            rows = cursor.fetchall()
            return [self._row_to_media_item(r) for r in rows]
        finally:
            conn.close()

    def export_media_metadata(self, media_id: str) -> dict[str, Any]:
        """Export comprehensive metadata and download task history for a media item."""
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM media_items WHERE id = ?", (media_id,))
            row = cursor.fetchone()
            if not row:
                raise DatabaseError(f"Media item with ID '{media_id}' does not exist.")
            item = self._row_to_media_item(row)

            # Query download task history if present
            cursor.execute(
                "SELECT * FROM download_tasks WHERE media_id = ? ORDER BY created_at DESC LIMIT 1",
                (media_id,),
            )
            task_row = cursor.fetchone()
            task_data = dict(task_row) if task_row else None

            return {
                "media_item": item.model_dump(mode="json"),
                "download_task": task_data,
                "exported_at": datetime.now(UTC).isoformat(),
            }
        finally:
            conn.close()

    def delete_downloaded_media(
        self,
        task_id: str,
        delete_file_from_disk: bool = True,
    ) -> dict[str, Any]:
        """Remove a download task and optionally delete its associated files from disk."""
        with get_db_session(self.db_path) as conn:
            cursor = conn.execute("SELECT * FROM download_tasks WHERE id = ?", (task_id,))
            task_row = cursor.fetchone()
            if not task_row:
                raise DatabaseError(f"Download task with ID '{task_id}' does not exist.")

            destination_path = task_row["destination_path"]
            temp_path = task_row["temp_path"]
            file_deleted = False

            if delete_file_from_disk:
                for p_str in (destination_path, temp_path):
                    if p_str:
                        p = Path(p_str)
                        if p.exists() and p.is_file():
                            try:
                                p.unlink(missing_ok=True)
                                file_deleted = True
                                logger.info(f"Deleted local file from disk: {p}")
                                from ..downloader.library import remove_file

                                remove_file(p)
                            except Exception as err:
                                logger.warning(f"Failed to delete file {p}: {err}")

            conn.execute("DELETE FROM download_tasks WHERE id = ?", (task_id,))

            return {
                "task_id": task_id,
                "deleted": True,
                "file_deleted": file_deleted,
                "path": destination_path,
            }

    def toggle_save_media(self, media_id: str) -> bool:
        """Toggle the bookmark state of a media item and return the new saved state."""
        with get_db_session(self.db_path) as conn:
            cursor = conn.execute(
                "SELECT is_saved FROM media_items WHERE id = ?",
                (media_id,),
            )
            row = cursor.fetchone()
            if not row:
                raise DatabaseError(f"Media item with ID '{media_id}' does not exist.")

            new_state = 0 if row["is_saved"] == 1 else 1
            conn.execute(
                "UPDATE media_items SET is_saved = ? WHERE id = ?",
                (new_state, media_id),
            )
            return bool(new_state)

    def toggle_save_post(self, post_id: str) -> bool:
        """Bookmark or un-bookmark every media item that belongs to a post.

        A post is considered saved only when all of its media rows are saved, so
        a mixed state resolves by saving the rest rather than clearing them.
        """
        with get_db_session(self.db_path) as conn:
            rows = conn.execute(
                "SELECT is_saved FROM media_items WHERE post_id = ?",
                (post_id,),
            ).fetchall()
            if not rows:
                raise DatabaseError(f"Post with ID '{post_id}' has no media items.")
            new_state = 0 if all(row["is_saved"] == 1 for row in rows) else 1
            conn.execute(
                "UPDATE media_items SET is_saved = ? WHERE post_id = ?",
                (new_state, post_id),
            )
            return bool(new_state)

    def delete_media_item(self, media_id: str) -> bool:
        """Remove a media item from the database."""
        with get_db_session(self.db_path) as conn:
            cursor = conn.execute("DELETE FROM media_items WHERE id = ?", (media_id,))
            return cursor.rowcount > 0

    def save_download_tasks(self, tasks: list[DownloadTask]) -> None:
        """Persist or update multiple task records in a single batch transaction."""
        if not tasks:
            return

        # Ensure all referenced media items are present
        self.save_media_items([t.media_item for t in tasks], is_saved=False)

        now = datetime.now(UTC).isoformat()

        with get_db_session(self.db_path) as conn:
            rows = []
            for task in tasks:
                format_json = (
                    json.dumps(task.selected_format.model_dump())
                    if task.selected_format
                    else None
                )
                created_at_str = task.created_at.isoformat() if task.created_at else now
                completed_at_str = (
                    task.completed_at.isoformat() if task.completed_at else None
                )
                # The provider identity may map to an existing media row with a
                # different id; the FK must point at the row actually stored.
                media_id = self._canonical_media_id(conn, task.media_item)
                rows.append(
                    (
                        task.id,
                        media_id,
                        str(task.status),
                        format_json,
                        str(task.destination_path) if task.destination_path else None,
                        str(task.temp_path) if task.temp_path else None,
                        task.bytes_downloaded,
                        task.total_bytes,
                        task.progress_percent,
                        task.error_message,
                        task.retry_count,
                        created_at_str,
                        now,
                        completed_at_str,
                    )
                )

            conn.executemany(
                """
                INSERT INTO download_tasks (
                    id, media_id, status, selected_format_json,
                    destination_path, temp_path, bytes_downloaded,
                    total_bytes, progress_percent, error_message,
                    retry_count, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    status = excluded.status,
                    selected_format_json = excluded.selected_format_json,
                    destination_path = excluded.destination_path,
                    bytes_downloaded = excluded.bytes_downloaded,
                    total_bytes = excluded.total_bytes,
                    progress_percent = excluded.progress_percent,
                    error_message = excluded.error_message,
                    retry_count = excluded.retry_count,
                    updated_at = excluded.updated_at,
                    completed_at = excluded.completed_at
                """,
                rows,
            )

    def save_download_task(self, task: DownloadTask) -> None:
        """Persist or update a single task record in the download queue table."""
        self.save_download_tasks([task])

    def update_download_progress(self, task: DownloadTask) -> None:
        """Update hot progress and status columns without re-serializing media metadata."""
        now = datetime.now(UTC).isoformat()
        completed_at_str = task.completed_at.isoformat() if task.completed_at else None

        with get_db_session(self.db_path) as conn:
            cursor = conn.execute(
                """
                UPDATE download_tasks
                SET status = ?,
                    bytes_downloaded = ?,
                    total_bytes = ?,
                    progress_percent = ?,
                    error_message = ?,
                    retry_count = ?,
                    updated_at = ?,
                    completed_at = COALESCE(?, completed_at)
                WHERE id = ?
                """,
                (
                    str(task.status),
                    task.bytes_downloaded,
                    task.total_bytes,
                    task.progress_percent,
                    task.error_message,
                    task.retry_count,
                    now,
                    completed_at_str,
                    task.id,
                ),
            )
            missing = cursor.rowcount == 0

        if missing:
            self.save_download_task(task)

    def remap_download_paths(self, mapping: dict[str, str]) -> int:
        """Point download tasks at renamed files after a sequence compaction.

        ``mapping`` maps old absolute paths to new absolute paths. Both the
        destination and the ``.part`` temp path are updated so an interrupted
        resume still targets the same file.
        """
        if not mapping:
            return 0

        updated = 0
        with get_db_session(self.db_path) as conn:
            for old_path, new_path in mapping.items():
                cursor = conn.execute(
                    """
                    UPDATE download_tasks
                    SET destination_path = ?,
                        temp_path = CASE
                            WHEN temp_path = ? THEN ?
                            ELSE temp_path
                        END
                    WHERE destination_path = ?
                    """,
                    (new_path, f"{old_path}.part", f"{new_path}.part", old_path),
                )
                updated += max(cursor.rowcount, 0)
        return updated

    def _row_to_download_task(self, row: Any) -> DownloadTask:
        """Helper to deserialize a sqlite3.Row into a typed DownloadTask model."""
        media_item = self._row_to_media_item(row, id_key="m_id", created_key="m_created_at")
        fmt = (
            MediaFormatInfo.model_validate(json.loads(row["selected_format_json"]))
            if row["selected_format_json"]
            else None
        )
        return DownloadTask(
            id=row["task_id"],
            media_item=media_item,
            status=TaskStatus(row["status"]),
            selected_format=fmt,
            destination_path=Path(row["destination_path"]) if row["destination_path"] else None,
            temp_path=Path(row["temp_path"]) if row["temp_path"] else None,
            bytes_downloaded=row["bytes_downloaded"],
            total_bytes=row["total_bytes"],
            progress_percent=row["progress_percent"],
            error_message=row["error_message"],
            retry_count=row["retry_count"],
            created_at=datetime.fromisoformat(row["created_at"])
            if row["created_at"]
            else datetime.now(UTC),
            completed_at=datetime.fromisoformat(row["completed_at"])
            if row["completed_at"]
            else None,
            updated_at=datetime.fromisoformat(row["updated_at"])
            if row["updated_at"]
            else datetime.now(UTC),
        )

    def get_download_tasks(
        self,
        status: TaskStatus | None = None,
        limit: int = 50,
    ) -> list[DownloadTask]:
        """Query tasks from the download queue joined with their media items."""
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.cursor()
            query = """
                SELECT t.*, m.*, t.id AS task_id, m.id AS m_id, m.created_at AS m_created_at
                FROM download_tasks t
                JOIN media_items m ON t.media_id = m.id
            """
            params: list[Any] = []
            if status:
                query += " WHERE t.status = ?"
                params.append(str(status))
            query += " ORDER BY t.created_at DESC LIMIT ?"
            params.append(limit)

            cursor.execute(query, tuple(params))
            rows = cursor.fetchall()
            return [self._row_to_download_task(row) for row in rows]
        finally:
            conn.close()

    def get_uncompleted_tasks(self) -> list[DownloadTask]:
        """Query tasks with active/pending status (downloading, merging, scanning, queued).

        Ordered by created_at ASC to allow FIFO recovery resumption.
        """
        with get_db_read_session(self.db_path) as conn:
            query = """
                SELECT t.*, m.*, t.id AS task_id, m.id AS m_id, m.created_at AS m_created_at
                FROM download_tasks t
                JOIN media_items m ON t.media_id = m.id
                WHERE t.status IN (
                    'connecting', 'waiting_for_response', 'downloading',
                    'retry_scheduled', 'stalled', 'verifying', 'finalizing',
                    'merging', 'scanning', 'queued'
                )
                ORDER BY t.created_at ASC
            """
            rows = conn.execute(query).fetchall()
            return [self._row_to_download_task(row) for row in rows]

    def get_download_task(self, task_id: str) -> DownloadTask | None:
        """Query a single download task by ID joined with its media item."""
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.cursor()
            query = """
                SELECT t.*, m.*, t.id AS task_id, m.id AS m_id, m.created_at AS m_created_at
                FROM download_tasks t
                JOIN media_items m ON t.media_id = m.id
                WHERE t.id = ?
            """
            cursor.execute(query, (task_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return self._row_to_download_task(row)
        finally:
            conn.close()

    def clear_completed_tasks(self) -> int:
        """Remove all completed, failed, and cancelled download tasks from the database."""
        with get_db_session(self.db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM download_tasks WHERE status IN ('completed', 'failed', 'cancelled')"
            )
            return cursor.rowcount

    def get_queue_counts(self) -> dict[str, int]:
        """Get aggregate counts of tasks grouped by status."""
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT status, COUNT(*) AS cnt FROM download_tasks GROUP BY status")
            rows = cursor.fetchall()
            counts = {
                "queued": 0,
                "downloading": 0,
                "merging": 0,
                "completed": 0,
                "failed": 0,
                "cancelled": 0,
                "paused": 0,
            }
            active_substates = {
                "connecting",
                "waiting_for_response",
                "retry_scheduled",
                "stalled",
                "verifying",
                "finalizing",
            }
            for r in rows:
                status = str(r["status"])
                cnt = int(r["cnt"])
                counts[status] = cnt
                if status in active_substates:
                    counts["downloading"] += cnt
            return counts
        finally:
            conn.close()

    # =========================================================================
    # Application Preferences Management (SQLite app_preferences table)
    # =========================================================================

    def get_preference(self, key: str, default: Any = None) -> Any:
        """Fetch a single preference value by key, decoding JSON if applicable."""
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT value FROM app_preferences WHERE key = ?", (key,))
            row = cursor.fetchone()
            if not row:
                return default
            val = row["value"]
            try:
                return json.loads(val)
            except (json.JSONDecodeError, TypeError):
                return val
        finally:
            conn.close()

    def set_preference(self, key: str, value: Any) -> None:
        """Persist a single preference value into SQLite."""
        val_json = json.dumps(value) if not isinstance(value, str) else json.dumps(value)
        with get_db_session(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO app_preferences (key, value, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (key, val_json),
            )
        self._apply_to_runtime_config({key: value})

    def get_all_stored_preferences(self) -> dict[str, Any]:
        """Fetch all raw key-value preferences stored in SQLite."""
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT key, value FROM app_preferences")
            rows = cursor.fetchall()
            result: dict[str, Any] = {}
            for row in rows:
                k = row["key"]
                raw_val = row["value"]
                try:
                    result[k] = json.loads(raw_val)
                except (json.JSONDecodeError, TypeError):
                    result[k] = raw_val
            return result
        finally:
            conn.close()

    def get_all_preferences(self) -> dict[str, Any]:
        """Return all application preferences, merging saved overrides with system defaults."""
        defaults = {
            "download_dir": str(default_config.download_dir),
            "image_download_dir": str(default_config.image_download_dir),
            "video_download_dir": str(default_config.video_download_dir),
            "max_concurrent_downloads": default_config.max_concurrent_downloads,
            "max_downloads_per_host": default_config.max_downloads_per_host,
            "max_download_speed_kbps": default_config.max_download_speed_kbps,
            "max_retries": default_config.max_retries,
            "request_timeout_seconds": default_config.request_timeout_seconds,
            "default_video_resolution": default_config.default_video_resolution.value
            if hasattr(default_config.default_video_resolution, "value")
            else str(default_config.default_video_resolution),
            "default_video_container": default_config.default_video_container.value
            if hasattr(default_config.default_video_container, "value")
            else str(default_config.default_video_container),
            "default_image_format": default_config.default_image_format.value
            if hasattr(default_config.default_image_format, "value")
            else str(default_config.default_image_format),
            "chronological_date_naming": default_config.chronological_date_naming,
            "theme": default_config.theme,
            "log_level": default_config.log_level,
            "cookie_browser": "chrome",
        }
        stored = self.get_all_stored_preferences()
        defaults.update(stored)
        return defaults

    def update_preferences(self, preferences: dict[str, Any]) -> dict[str, Any]:
        """Validate, persist, and apply updated preferences."""
        validated: dict[str, Any] = {}
        for k, v in preferences.items():
            if k == "download_dir":
                p = Path(str(v)).expanduser().resolve()
                validated[k] = str(p)
            elif k == "max_concurrent_downloads":
                val = max(1, min(16, int(v)))
                validated[k] = val
            elif k == "max_downloads_per_host":
                val = max(1, min(16, int(v)))
                validated[k] = val
            elif k == "max_download_speed_kbps":
                val = max(0, min(1_000_000, int(v)))
                validated[k] = val
            elif k == "max_retries":
                val = max(0, min(10, int(v)))
                validated[k] = val
            elif k == "request_timeout_seconds":
                val = max(5.0, min(300.0, float(v)))
                validated[k] = val
            elif k == "default_video_resolution":
                validated[k] = VideoResolution(str(v)).value
            elif k == "default_video_container":
                validated[k] = VideoContainer(str(v)).value
            elif k == "default_image_format":
                validated[k] = ImageFormat(str(v)).value
            elif k == "chronological_date_naming":
                validated[k] = bool(v)
            elif k == "theme":
                if str(v) not in ("dark", "light", "system"):
                    raise ValueError(f"Invalid theme: {v}")
                validated[k] = str(v)
            elif k == "log_level":
                if str(v) not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
                    raise ValueError(f"Invalid log level: {v}")
                validated[k] = str(v)
            else:
                validated[k] = v

        with get_db_session(self.db_path) as conn:
            for k, val in validated.items():
                val_json = json.dumps(val)
                conn.execute(
                    """
                    INSERT INTO app_preferences (key, value, updated_at)
                    VALUES (?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (k, val_json),
                )

        self._apply_to_runtime_config(validated)
        return self.get_all_preferences()

    def reset_preferences(self) -> dict[str, Any]:
        """Clear all stored preferences and restore system defaults."""
        with get_db_session(self.db_path) as conn:
            conn.execute("DELETE FROM app_preferences")

        from platformdirs import user_downloads_dir

        default_config.download_dir = Path(user_downloads_dir()) / "XakuMedia"
        default_config.max_concurrent_downloads = 4
        default_config.max_downloads_per_host = 2
        default_config.max_download_speed_kbps = 0
        default_config.max_retries = 3
        default_config.request_timeout_seconds = 30.0
        default_config.default_video_resolution = VideoResolution.RES_1080P
        default_config.default_video_container = VideoContainer.MP4
        default_config.default_image_format = ImageFormat.ORIGINAL
        default_config.chronological_date_naming = False
        default_config.theme = "dark"
        default_config.log_level = "INFO"

        try:
            from ..core.logging import set_log_level
            from ..downloader import default_download_manager, default_throttler

            default_download_manager.set_concurrency(default_config.max_concurrent_downloads)
            default_download_manager.set_per_host_concurrency(default_config.max_downloads_per_host)
            default_throttler.set_speed_limit(0)
            set_log_level(default_config.log_level)
        except Exception:
            pass

        return self.get_all_preferences()

    def load_saved_preferences(self) -> dict[str, Any]:
        """Load stored preferences from SQLite and apply them to runtime default_config."""
        try:
            saved = self.get_all_stored_preferences()
            self._apply_to_runtime_config(saved)
            return self.get_all_preferences()
        except Exception as exc:
            logger.warning(f"Could not load saved preferences from database: {exc}")
            return self.get_all_preferences()

    def _apply_to_runtime_config(self, preferences: dict[str, Any]) -> None:
        """Apply preference values to the runtime default_config and download manager."""
        if "download_dir" in preferences:
            default_config.download_dir = Path(str(preferences["download_dir"]))
        if "max_concurrent_downloads" in preferences:
            concurrency = int(preferences["max_concurrent_downloads"])
            default_config.max_concurrent_downloads = concurrency
            try:
                from ..downloader import default_download_manager

                default_download_manager.set_concurrency(concurrency)
            except Exception:
                pass
        if "max_downloads_per_host" in preferences:
            per_host = int(preferences["max_downloads_per_host"])
            default_config.max_downloads_per_host = per_host
            try:
                from ..downloader import default_download_manager

                default_download_manager.set_per_host_concurrency(per_host)
            except Exception:
                pass
        if "max_download_speed_kbps" in preferences:
            speed_limit = int(preferences["max_download_speed_kbps"])
            default_config.max_download_speed_kbps = speed_limit
            try:
                from ..downloader import default_throttler

                default_throttler.set_speed_limit(speed_limit)
            except Exception:
                pass
        if "max_retries" in preferences:
            default_config.max_retries = int(preferences["max_retries"])
        if "request_timeout_seconds" in preferences:
            default_config.request_timeout_seconds = float(preferences["request_timeout_seconds"])
        if "chronological_date_naming" in preferences:
            default_config.chronological_date_naming = bool(
                preferences["chronological_date_naming"]
            )
            default_config.request_timeout_seconds = float(preferences["request_timeout_seconds"])
        if "default_video_resolution" in preferences:
            try:
                default_config.default_video_resolution = VideoResolution(
                    str(preferences["default_video_resolution"])
                )
            except ValueError:
                pass
        if "default_video_container" in preferences:
            try:
                default_config.default_video_container = VideoContainer(
                    str(preferences["default_video_container"])
                )
            except ValueError:
                pass
        if "default_image_format" in preferences:
            try:
                default_config.default_image_format = ImageFormat(
                    str(preferences["default_image_format"])
                )
            except ValueError:
                pass
        if "theme" in preferences:
            default_config.theme = str(preferences["theme"])
        if "log_level" in preferences:
            default_config.log_level = str(preferences["log_level"])
            try:
                from ..core.logging import set_log_level

                set_log_level(default_config.log_level)
            except Exception:
                pass

    # =========================================================================
    # Cookie Profiles & Authentication
    # =========================================================================

    def save_cookie_profile(self, profile: Any) -> None:
        """Persist or update a session cookie profile."""
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO cookie_profiles (
                    id, domain, browser_source, cookie_file_path,
                    cookie_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    domain = excluded.domain,
                    browser_source = excluded.browser_source,
                    cookie_file_path = excluded.cookie_file_path,
                    cookie_count = excluded.cookie_count,
                    updated_at = excluded.updated_at
                """,
                (
                    profile.id,
                    profile.domain.lower().lstrip("."),
                    profile.browser_source,
                    profile.cookie_file_path,
                    profile.cookie_count,
                    profile.created_at or now,
                    now,
                ),
            )
        with self._auth_cache_lock:
            self._cookie_profiles_cache = None

    def get_cookie_profile(self, profile_id: str) -> Any | None:
        """Retrieve a cookie profile by ID."""
        from ..auth.models import CookieProfileRecord

        with get_db_read_session(self.db_path) as conn:
            cursor = conn.execute("SELECT * FROM cookie_profiles WHERE id = ?", (profile_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return CookieProfileRecord(
                id=row["id"],
                domain=row["domain"],
                browser_source=row["browser_source"],
                cookie_file_path=row["cookie_file_path"],
                cookie_count=row["cookie_count"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )

    def get_cookie_profiles_for_domain(self, domain: str) -> list[Any]:
        """Return all active cookie profiles matching a domain or parent domain."""
        from ..auth.headers import extract_domain_from_url

        clean_dom = extract_domain_from_url(domain)
        parts = clean_dom.split(".")
        candidates: list[str] = []
        while parts:
            candidates.append(".".join(parts))
            parts.pop(0)

        profiles = self.list_cookie_profiles()
        matched: list[Any] = []
        seen_keys: set[str] = set()
        for cand in candidates:
            for profile in profiles:
                if profile.domain != cand or not profile.cookie_file_path:
                    continue
                dedupe_key = str(profile.cookie_file_path)
                if dedupe_key in seen_keys:
                    continue
                seen_keys.add(dedupe_key)
                matched.append(profile)
        return matched

    def get_cookie_profile_for_domain(self, domain: str) -> Any | None:
        """Find the active cookie profile matching a domain or parent domain."""
        profiles = self.get_cookie_profiles_for_domain(domain)
        return profiles[0] if profiles else None

    def list_cookie_profiles(self) -> list[Any]:
        """Return all saved cookie profiles ordered by updated timestamp."""
        from ..auth.models import CookieProfileRecord

        with self._auth_cache_lock:
            if self._cookie_profiles_cache is not None:
                return list(self._cookie_profiles_cache)

        with get_db_read_session(self.db_path) as conn:
            cursor = conn.execute(
                "SELECT * FROM cookie_profiles ORDER BY updated_at DESC, rowid DESC"
            )
            records: list[CookieProfileRecord] = []
            for row in cursor.fetchall():
                records.append(
                    CookieProfileRecord(
                        id=row["id"],
                        domain=row["domain"],
                        browser_source=row["browser_source"],
                        cookie_file_path=row["cookie_file_path"],
                        cookie_count=row["cookie_count"],
                        created_at=row["created_at"],
                        updated_at=row["updated_at"],
                    )
                )
        with self._auth_cache_lock:
            self._cookie_profiles_cache = list(records)
        return records

    def delete_cookie_profile(self, profile_id: str, delete_file: bool = True) -> bool:
        """Delete a cookie profile and optionally delete its backing file on disk."""
        with get_db_session(self.db_path) as conn:
            cursor = conn.execute(
                "SELECT cookie_file_path FROM cookie_profiles WHERE id = ?",
                (profile_id,),
            )
            row = cursor.fetchone()
            if not row:
                return False

            file_path = row["cookie_file_path"]
            if delete_file and file_path:
                try:
                    p = Path(file_path)
                    if p.exists() and p.is_file():
                        p.unlink(missing_ok=True)
                except Exception as exc:
                    logger.warning(f"Could not delete cookie file {file_path}: {exc}")

            conn.execute("DELETE FROM cookie_profiles WHERE id = ?", (profile_id,))
        with self._auth_cache_lock:
            self._cookie_profiles_cache = None
        return True

    # =========================================================================
    # Domain Request Headers
    # =========================================================================

    def save_domain_headers(self, domain: str, headers: dict[str, str]) -> None:
        """Persist custom HTTP request headers for a specific domain."""
        from ..auth.headers import extract_domain_from_url

        clean_dom = extract_domain_from_url(domain)
        headers_json = json.dumps(headers)
        with get_db_session(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO domain_headers (domain, headers_json, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(domain) DO UPDATE SET
                    headers_json = excluded.headers_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (clean_dom, headers_json),
            )
        with self._auth_cache_lock:
            self._domain_headers_cache = None

    def get_domain_headers(self, domain: str) -> dict[str, str]:
        """Retrieve custom headers for a domain, checking subdomains hierarchically."""
        from ..auth.headers import extract_domain_from_url

        clean_dom = extract_domain_from_url(domain)
        parts = clean_dom.split(".")
        candidates: list[str] = []
        while parts:
            candidates.append(".".join(parts))
            parts.pop(0)

        headers_map = self.list_all_domain_headers()
        for cand in candidates:
            if cand in headers_map:
                return dict(headers_map[cand])
        return {}

    def list_all_domain_headers(self) -> dict[str, dict[str, str]]:
        """Return all configured domain headers as a dictionary of {domain: headers}."""
        with self._auth_cache_lock:
            if self._domain_headers_cache is not None:
                return {k: dict(v) for k, v in self._domain_headers_cache.items()}

        with get_db_read_session(self.db_path) as conn:
            cursor = conn.execute(
                "SELECT domain, headers_json FROM domain_headers ORDER BY domain ASC"
            )
            res: dict[str, dict[str, str]] = {}
            for row in cursor.fetchall():
                try:
                    res[row["domain"]] = json.loads(row["headers_json"] or "{}")
                except Exception:
                    pass
        with self._auth_cache_lock:
            self._domain_headers_cache = {k: dict(v) for k, v in res.items()}
        return res

    def delete_domain_headers(self, domain: str) -> bool:
        """Remove custom headers configured for a domain."""
        from ..auth.headers import extract_domain_from_url

        clean_dom = extract_domain_from_url(domain)
        with get_db_session(self.db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM domain_headers WHERE domain = ?",
                (clean_dom,),
            )
            deleted = cursor.rowcount > 0
        if deleted:
            with self._auth_cache_lock:
                self._domain_headers_cache = None
        return deleted

    # =========================================================================
    # Saved Sources & Incremental Discovery
    # =========================================================================

    def save_source(self, source: Any) -> Any:
        """Persist or update a bookmarked media source in the saved_sources table."""
        now = datetime.now(UTC).isoformat()
        tags_json = json.dumps(source.tags if hasattr(source, "tags") else [])
        is_fav = 1 if getattr(source, "is_favorite", False) else 0
        with get_db_session(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO saved_sources (
                    id, url, title, platform, category, author, thumbnail_url,
                    tags_json, is_favorite, last_scanned_at, last_item_count,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    url = excluded.url,
                    title = excluded.title,
                    platform = excluded.platform,
                    category = excluded.category,
                    author = excluded.author,
                    thumbnail_url = excluded.thumbnail_url,
                    tags_json = excluded.tags_json,
                    is_favorite = excluded.is_favorite,
                    last_scanned_at = excluded.last_scanned_at,
                    last_item_count = excluded.last_item_count,
                    updated_at = excluded.updated_at
                ON CONFLICT(url) DO UPDATE SET
                    title = excluded.title,
                    platform = excluded.platform,
                    category = excluded.category,
                    author = excluded.author,
                    thumbnail_url = excluded.thumbnail_url,
                    tags_json = excluded.tags_json,
                    is_favorite = CASE
                        WHEN excluded.is_favorite = 1 THEN 1
                        ELSE saved_sources.is_favorite
                    END,
                    last_scanned_at = excluded.last_scanned_at,
                    last_item_count = excluded.last_item_count,
                    updated_at = excluded.updated_at
                """,
                (
                    source.id,
                    source.url,
                    source.title,
                    source.platform,
                    source.category,
                    source.author,
                    source.thumbnail_url,
                    tags_json,
                    is_fav,
                    source.last_scanned_at,
                    source.last_item_count,
                    source.created_at or now,
                    now,
                ),
            )
        return self.get_source(source.id) or self.get_source_by_url(source.url) or source

    def set_source_favorite(self, source_id: str, is_favorite: bool) -> Any | None:
        """Toggle favorite status for a saved source."""
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            cursor = conn.execute(
                """
                UPDATE saved_sources
                SET is_favorite = ?, updated_at = ?
                WHERE id = ?
                """,
                (1 if is_favorite else 0, now, source_id),
            )
            if cursor.rowcount == 0:
                return None
        return self.get_source(source_id)

    def _row_to_saved_source(
        self,
        row: Any,
        cache_counts: dict[str, int] | None = None,
        collection_map: dict[str, list[str]] | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> Any:
        """Helper to deserialize a sqlite3.Row into a SavedSource model."""
        from ..models.source import SavedSource
        from ..scanning.favorite_cache import canonical_source_cache_key

        tags = []
        if row["tags_json"]:
            try:
                tags = json.loads(row["tags_json"])
            except Exception:
                tags = []

        is_fav = False
        try:
            is_fav = bool(row["is_favorite"])
        except (KeyError, IndexError):
            is_fav = False

        last_fav_scan: str | None = None
        try:
            last_fav_scan = row["last_favorite_scan_at"]
        except (KeyError, IndexError):
            last_fav_scan = None

        source_id = str(row["id"])
        source_key = canonical_source_cache_key(row["url"])
        fav_cache_count = 0
        if cache_counts is not None:
            fav_cache_count = cache_counts.get(source_key, 0)
        elif conn is not None and source_key:
            cnt_row = conn.execute(
                "SELECT COUNT(*) FROM favorite_scan_cache WHERE source_key = ?",
                (source_key,),
            ).fetchone()
            fav_cache_count = int(cnt_row[0]) if cnt_row else 0

        collection_ids: list[str] = []
        if collection_map is not None:
            collection_ids = list(collection_map.get(source_id, []))
        elif conn is not None:
            col_rows = conn.execute(
                "SELECT collection_id FROM source_collection_items "
                "WHERE source_id = ? ORDER BY added_at ASC",
                (source_id,),
            ).fetchall()
            collection_ids = [str(r["collection_id"]) for r in col_rows]

        return SavedSource(
            id=source_id,
            url=row["url"],
            title=row["title"],
            platform=row["platform"],
            category=row["category"],
            author=row["author"],
            thumbnail_url=row["thumbnail_url"],
            tags=tags,
            collection_ids=collection_ids,
            is_favorite=is_fav,
            last_scanned_at=row["last_scanned_at"],
            last_favorite_scan_at=last_fav_scan,
            favorite_cache_count=fav_cache_count,
            last_item_count=row["last_item_count"] or 0,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get_source(self, source_id: str) -> Any | None:
        """Retrieve a saved source by its ID."""
        with get_db_read_session(self.db_path) as conn:
            cursor = conn.execute("SELECT * FROM saved_sources WHERE id = ?", (source_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return self._row_to_saved_source(row, conn=conn)

    def get_source_by_url(self, url: str) -> Any | None:
        """Retrieve a saved source by its URL."""
        with get_db_read_session(self.db_path) as conn:
            cursor = conn.execute("SELECT * FROM saved_sources WHERE url = ?", (url,))
            row = cursor.fetchone()
            if not row:
                return None
            return self._row_to_saved_source(row, conn=conn)

    def list_saved_sources(self, tag: str | None = None) -> list[Any]:
        """List all saved sources, optionally filtered by tag."""
        with get_db_read_session(self.db_path) as conn:
            counts_cursor = conn.execute(
                "SELECT source_key, COUNT(*) AS cnt FROM favorite_scan_cache GROUP BY source_key"
            )
            cache_counts = {
                str(r["source_key"]): int(r["cnt"]) for r in counts_cursor.fetchall()
            }
            col_cursor = conn.execute(
                "SELECT source_id, collection_id FROM source_collection_items "
                "ORDER BY added_at ASC"
            )
            collection_map: dict[str, list[str]] = {}
            for r in col_cursor.fetchall():
                collection_map.setdefault(str(r["source_id"]), []).append(str(r["collection_id"]))
            cursor = conn.execute("SELECT * FROM saved_sources ORDER BY updated_at DESC")
            sources = [
                self._row_to_saved_source(
                    row,
                    cache_counts=cache_counts,
                    collection_map=collection_map,
                )
                for row in cursor.fetchall()
            ]
            if tag:
                tag_lower = tag.lower().strip()
                return [s for s in sources if any(t.lower() == tag_lower for t in s.tags)]
            return sources

    def delete_saved_source(self, source_id: str) -> bool:
        """Delete a saved source by ID."""
        with get_db_session(self.db_path) as conn:
            cursor = conn.execute("DELETE FROM saved_sources WHERE id = ?", (source_id,))
            return cursor.rowcount > 0

    def update_source_scan_stats(
        self, source_id: str, item_count: int, scanned_at: str | None = None
    ) -> None:
        """Update last scanned timestamp and item count for a saved source."""
        now = scanned_at or datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            conn.execute(
                """
                UPDATE saved_sources
                SET last_scanned_at = ?, last_item_count = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, item_count, now, source_id),
            )

    @staticmethod
    def _normalize_collection_name(name: str) -> str:
        return " ".join((name or "").strip().split()).lower()

    def _hydrate_collections(
        self, conn: sqlite3.Connection, collection_rows: list[Any]
    ) -> list[Any]:
        from ..models.source import SourceCollection

        if not collection_rows:
            return []
        col_ids = [str(r["id"]) for r in collection_rows]
        placeholders = ",".join("?" for _ in col_ids)
        member_rows = conn.execute(
            f"""
            SELECT sci.collection_id, sci.source_id, ss.is_favorite
            FROM source_collection_items sci
            JOIN saved_sources ss ON ss.id = sci.source_id
            WHERE sci.collection_id IN ({placeholders})
            ORDER BY sci.position ASC, sci.added_at ASC
            """,
            col_ids,
        ).fetchall()
        members_by_col: dict[str, list[str]] = {cid: [] for cid in col_ids}
        favs_by_col: dict[str, int] = {cid: 0 for cid in col_ids}
        for mr in member_rows:
            cid = str(mr["collection_id"])
            sid = str(mr["source_id"])
            members_by_col.setdefault(cid, []).append(sid)
            if mr["is_favorite"]:
                favs_by_col[cid] = favs_by_col.get(cid, 0) + 1

        result: list[SourceCollection] = []
        for r in collection_rows:
            cid = str(r["id"])
            sids = members_by_col.get(cid, [])
            try:
                parent_id = r["parent_id"]
            except (KeyError, IndexError):
                parent_id = None
            result.append(
                SourceCollection(
                    id=cid,
                    name=str(r["name"]),
                    color=r["color"],
                    parent_id=str(parent_id) if parent_id else None,
                    source_ids=sids,
                    member_count=len(sids),
                    favorite_count=favs_by_col.get(cid, 0),
                    created_at=str(r["created_at"]),
                    updated_at=str(r["updated_at"]),
                )
            )
        return result

    def list_source_collections(self) -> list[Any]:
        """List all saved source collections with ordered member IDs and counts."""
        with get_db_read_session(self.db_path) as conn:
            rows = conn.execute(
                "SELECT * FROM source_collections ORDER BY updated_at DESC, name COLLATE NOCASE ASC"
            ).fetchall()
            return self._hydrate_collections(conn, rows)

    def get_source_collection(self, collection_id: str) -> Any | None:
        """Retrieve a single source collection by ID."""
        with get_db_read_session(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM source_collections WHERE id = ?", (collection_id,)
            ).fetchone()
            if not row:
                return None
            hydrated = self._hydrate_collections(conn, [row])
            return hydrated[0] if hydrated else None

    def _filter_existing_source_ids(
        self, conn: sqlite3.Connection, source_ids: list[str]
    ) -> list[str]:
        unique_ids = [str(sid).strip() for sid in dict.fromkeys(source_ids) if str(sid).strip()]
        if not unique_ids:
            return []
        placeholders = ",".join("?" for _ in unique_ids)
        rows = conn.execute(
            f"SELECT id FROM saved_sources WHERE id IN ({placeholders})",
            unique_ids,
        ).fetchall()
        valid = {str(r["id"]) for r in rows}
        return [sid for sid in unique_ids if sid in valid]

    def _resolve_valid_parent_id(
        self,
        conn: sqlite3.Connection,
        parent_id: str | None,
        *,
        child_id: str | None = None,
    ) -> str | None:
        cleaned = str(parent_id).strip() if isinstance(parent_id, str) else ""
        if not cleaned:
            return None
        if child_id and cleaned == child_id:
            raise ValueError("A collection folder cannot be placed inside itself.")

        cursor_id: str | None = cleaned
        visited: set[str] = set()
        depth = 0
        while cursor_id and depth < 64:
            if cursor_id in visited:
                raise ValueError("Circular folder hierarchy detected.")
            visited.add(cursor_id)
            row = conn.execute(
                "SELECT id, parent_id FROM source_collections WHERE id = ?",
                (cursor_id,),
            ).fetchone()
            if row is None:
                if depth == 0:
                    raise ValueError("Parent collection folder not found.")
                break
            next_parent = str(row["parent_id"]) if row["parent_id"] else None
            if child_id and next_parent == child_id:
                raise ValueError(
                    "Cannot move a collection folder inside one of its own subfolders."
                )
            cursor_id = next_parent
            depth += 1
        return cleaned

    def _assign_child_collections(
        self,
        conn: sqlite3.Connection,
        parent_id: str,
        child_ids: list[str],
        *,
        sync_exact: bool,
        now: str,
    ) -> None:
        unique_children = [
            str(cid).strip() for cid in dict.fromkeys(child_ids) if str(cid).strip()
        ]
        valid_children: list[str] = []
        for cid in unique_children:
            row = conn.execute(
                "SELECT id FROM source_collections WHERE id = ?", (cid,)
            ).fetchone()
            if row is None:
                continue
            self._resolve_valid_parent_id(conn, parent_id, child_id=cid)
            valid_children.append(cid)

        if sync_exact:
            if valid_children:
                placeholders = ",".join("?" for _ in valid_children)
                conn.execute(
                    f"UPDATE source_collections SET parent_id = NULL, updated_at = ? "
                    f"WHERE parent_id = ? AND id NOT IN ({placeholders})",
                    [now, parent_id, *valid_children],
                )
            else:
                conn.execute(
                    "UPDATE source_collections SET parent_id = NULL, updated_at = ? "
                    "WHERE parent_id = ?",
                    (now, parent_id),
                )

        if valid_children:
            placeholders = ",".join("?" for _ in valid_children)
            conn.execute(
                f"UPDATE source_collections SET parent_id = ?, updated_at = ? "
                f"WHERE id IN ({placeholders})",
                [parent_id, now, *valid_children],
            )

    def create_source_collection(
        self,
        name: str,
        source_ids: list[str] | None = None,
        color: str | None = None,
        *,
        parent_id: str | None = None,
        child_ids: list[str] | None = None,
        merge_if_exists: bool = False,
    ) -> Any:
        """Create a named collection folder and attach optional creators & subfolders."""
        from ..utils.stable_ids import stable_id

        display_name = " ".join((name or "").strip().split())
        if not display_name:
            raise ValueError("Collection name is required.")
        norm_name = self._normalize_collection_name(display_name)
        now = datetime.now(UTC).isoformat()

        with get_db_session(self.db_path) as conn:
            resolved_parent = self._resolve_valid_parent_id(conn, parent_id)
            existing = conn.execute(
                "SELECT id, name FROM source_collections WHERE normalized_name = ?",
                (norm_name,),
            ).fetchone()
            if existing is not None:
                if not merge_if_exists:
                    raise ValueError(f"Collection '{existing['name']}' already exists.")
                target_id = str(existing["id"])
                if color is not None:
                    conn.execute(
                        "UPDATE source_collections SET color = ?, updated_at = ? WHERE id = ?",
                        (color.strip() or None, now, target_id),
                    )
                if parent_id is not None:
                    checked_parent = self._resolve_valid_parent_id(
                        conn, parent_id, child_id=target_id
                    )
                    conn.execute(
                        "UPDATE source_collections SET parent_id = ?, updated_at = ? WHERE id = ?",
                        (checked_parent, now, target_id),
                    )
                valid_ids = self._filter_existing_source_ids(conn, list(source_ids or []))
                if valid_ids:
                    max_pos_row = conn.execute(
                        "SELECT COALESCE(MAX(position), -1) FROM source_collection_items "
                        "WHERE collection_id = ?",
                        (target_id,),
                    ).fetchone()
                    next_pos = int(max_pos_row[0]) + 1 if max_pos_row else 0
                    for offset, sid in enumerate(valid_ids):
                        conn.execute(
                            "INSERT OR IGNORE INTO source_collection_items "
                            "(collection_id, source_id, position, added_at) VALUES (?, ?, ?, ?)",
                            (target_id, sid, next_pos + offset, now),
                        )
                    conn.execute(
                        "UPDATE source_collections SET updated_at = ? WHERE id = ?",
                        (now, target_id),
                    )
                if child_ids:
                    self._assign_child_collections(
                        conn, target_id, list(child_ids), sync_exact=False, now=now
                    )
            else:
                target_id = stable_id("collection", norm_name)
                if conn.execute(
                    "SELECT 1 FROM source_collections WHERE id = ?", (target_id,)
                ).fetchone():
                    target_id = stable_id("collection", f"{norm_name}:{uuid.uuid4().hex[:8]}")
                clean_color = color.strip() or None if isinstance(color, str) else None
                conn.execute(
                    """
                    INSERT INTO source_collections (
                        id, name, normalized_name, color, parent_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        target_id,
                        display_name,
                        norm_name,
                        clean_color,
                        resolved_parent,
                        now,
                        now,
                    ),
                )
                valid_ids = self._filter_existing_source_ids(conn, list(source_ids or []))
                for pos, sid in enumerate(valid_ids):
                    conn.execute(
                        "INSERT OR IGNORE INTO source_collection_items "
                        "(collection_id, source_id, position, added_at) VALUES (?, ?, ?, ?)",
                        (target_id, sid, pos, now),
                    )
                if child_ids:
                    self._assign_child_collections(
                        conn, target_id, list(child_ids), sync_exact=False, now=now
                    )
        created = self.get_source_collection(target_id)
        if created is None:
            raise DatabaseError("Failed to read created source collection.")
        return created

    def update_source_collection(
        self,
        collection_id: str,
        *,
        name: str | None = None,
        color: str | None = None,
        update_color: bool = False,
        parent_id: str | None = None,
        update_parent: bool = False,
        source_ids: list[str] | None = None,
        child_ids: list[str] | None = None,
    ) -> Any | None:
        """Rename, recolor, move, or update creator members & nested subfolders."""
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            existing = conn.execute(
                "SELECT * FROM source_collections WHERE id = ?", (collection_id,)
            ).fetchone()
            if existing is None:
                return None

            next_name = str(existing["name"])
            next_norm = str(existing["normalized_name"])
            if name is not None:
                cleaned = " ".join(name.strip().split())
                if not cleaned:
                    raise ValueError("Collection name cannot be empty.")
                cand_norm = self._normalize_collection_name(cleaned)
                conflict = conn.execute(
                    "SELECT name FROM source_collections WHERE normalized_name = ? AND id != ?",
                    (cand_norm, collection_id),
                ).fetchone()
                if conflict is not None:
                    raise ValueError(f"Collection '{conflict['name']}' already exists.")
                next_name = cleaned
                next_norm = cand_norm

            next_color = (
                (color.strip() or None if isinstance(color, str) else None)
                if update_color
                else existing["color"]
            )
            try:
                current_parent = existing["parent_id"]
            except (KeyError, IndexError):
                current_parent = None
            next_parent = (
                self._resolve_valid_parent_id(conn, parent_id, child_id=collection_id)
                if update_parent
                else current_parent
            )
            conn.execute(
                """
                UPDATE source_collections
                SET name = ?, normalized_name = ?, color = ?, parent_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (next_name, next_norm, next_color, next_parent, now, collection_id),
            )
            if source_ids is not None:
                conn.execute(
                    "DELETE FROM source_collection_items WHERE collection_id = ?",
                    (collection_id,),
                )
                valid_ids = self._filter_existing_source_ids(conn, list(source_ids))
                for pos, sid in enumerate(valid_ids):
                    conn.execute(
                        "INSERT OR IGNORE INTO source_collection_items "
                        "(collection_id, source_id, position, added_at) VALUES (?, ?, ?, ?)",
                        (collection_id, sid, pos, now),
                    )
            if child_ids is not None:
                self._assign_child_collections(
                    conn, collection_id, list(child_ids), sync_exact=True, now=now
                )
        return self.get_source_collection(collection_id)

    def add_sources_to_collection(
        self, collection_id: str, source_ids: list[str]
    ) -> Any | None:
        """Add saved sources into an existing collection without removing existing ones."""
        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            existing = conn.execute(
                "SELECT id FROM source_collections WHERE id = ?", (collection_id,)
            ).fetchone()
            if existing is None:
                return None
            valid_ids = self._filter_existing_source_ids(conn, list(source_ids))
            if valid_ids:
                max_pos_row = conn.execute(
                    "SELECT COALESCE(MAX(position), -1) FROM source_collection_items "
                    "WHERE collection_id = ?",
                    (collection_id,),
                ).fetchone()
                next_pos = int(max_pos_row[0]) + 1 if max_pos_row else 0
                for offset, sid in enumerate(valid_ids):
                    conn.execute(
                        "INSERT OR IGNORE INTO source_collection_items "
                        "(collection_id, source_id, position, added_at) VALUES (?, ?, ?, ?)",
                        (collection_id, sid, next_pos + offset, now),
                    )
                conn.execute(
                    "UPDATE source_collections SET updated_at = ? WHERE id = ?",
                    (now, collection_id),
                )
        return self.get_source_collection(collection_id)

    def remove_sources_from_collection(
        self, collection_id: str, source_ids: list[str]
    ) -> Any | None:
        """Remove specific saved sources from a collection without deleting the sources."""
        now = datetime.now(UTC).isoformat()
        cleaned_ids = [str(sid).strip() for sid in dict.fromkeys(source_ids) if str(sid).strip()]
        with get_db_session(self.db_path) as conn:
            existing = conn.execute(
                "SELECT id FROM source_collections WHERE id = ?", (collection_id,)
            ).fetchone()
            if existing is None:
                return None
            if cleaned_ids:
                placeholders = ",".join("?" for _ in cleaned_ids)
                conn.execute(
                    f"DELETE FROM source_collection_items "
                    f"WHERE collection_id = ? AND source_id IN ({placeholders})",
                    [collection_id, *cleaned_ids],
                )
                conn.execute(
                    "UPDATE source_collections SET updated_at = ? WHERE id = ?",
                    (now, collection_id),
                )
        return self.get_source_collection(collection_id)

    def delete_source_collection(self, collection_id: str) -> bool:
        """Delete a collection folder while preserving creators and promoting subfolders."""
        with get_db_session(self.db_path) as conn:
            row = conn.execute(
                "SELECT parent_id FROM source_collections WHERE id = ?",
                (collection_id,),
            ).fetchone()
            if row is None:
                return False
            parent_id = row["parent_id"]
            conn.execute(
                "UPDATE source_collections SET parent_id = ? WHERE parent_id = ?",
                (parent_id, collection_id),
            )
            cursor = conn.execute(
                "DELETE FROM source_collections WHERE id = ?", (collection_id,)
            )
            return cursor.rowcount > 0

    def get_known_item_urls_for_source(self, source_url: str) -> set[str]:
        """Retrieve set of known per-item URLs previously recorded for a source."""
        root_normalized = source_url.rstrip("/")
        with get_db_read_session(self.db_path) as conn:
            cursor = conn.execute(
                """
                SELECT mi.original_url, mi.source_url, mi.post_url
                FROM media_items mi
                JOIN scan_history_items shi ON mi.id = shi.media_id
                JOIN scan_history sh ON shi.scan_id = sh.id
                WHERE sh.raw_url = ? OR sh.normalized_url = ?
                """,
                (source_url, source_url),
            )
            urls: set[str] = set()
            for row in cursor.fetchall():
                if row["original_url"]:
                    urls.add(row["original_url"])
                if row["post_url"] and row["post_url"].rstrip("/") != root_normalized:
                    urls.add(row["post_url"])
                if row["source_url"] and row["source_url"].rstrip("/") != root_normalized:
                    urls.add(row["source_url"])
            return urls

    # =========================================================================
    # Favorites Scan Cache (Incremental Rescan State)
    # =========================================================================

    def _matching_saved_source_ids(
        self, conn: sqlite3.Connection, source_key: str
    ) -> tuple[list[str], bool]:
        """Return matching ``saved_sources.id`` rows and baseline status."""
        from ..scanning.favorite_cache import canonical_source_cache_key

        rows = conn.execute(
            "SELECT id, url, last_favorite_scan_at FROM saved_sources"
        ).fetchall()
        matched_ids: list[str] = []
        initialized = False
        for row in rows:
            if canonical_source_cache_key(row["url"]) == source_key:
                matched_ids.append(str(row["id"]))
                if row["last_favorite_scan_at"]:
                    initialized = True
        return matched_ids, initialized

    def get_favorite_cache_state(
        self,
        source_url: str,
        *,
        manifest_identities: set[str] | None = None,
        manifest_post_keys: set[str] | None = None,
    ) -> Any:
        """Load cached settled keys and pending post snapshots for a Favorite source.

        Also seeds ``settled_keys`` from completed ``download_tasks`` in SQLite
        and optional disk manifest settled entries so warm Favorite scans skip
        known downloaded/skipped items immediately before provider hydration.
        """
        from ..downloader.library import canonical_single_post_key
        from ..models.post import Post
        from ..scanning.favorite_cache import (
            FavoriteEarlyStopContext,
            _expand_key_variants,
            canonical_source_cache_key,
        )

        source_key = canonical_source_cache_key(source_url)
        ctx = FavoriteEarlyStopContext(source_key=source_key)
        if not source_key:
            return ctx

        with get_db_read_session(self.db_path) as conn:
            _, has_baseline = self._matching_saved_source_ids(conn, source_key)
            rows = conn.execute(
                """
                SELECT post_key, state, post_json, first_seen_at
                FROM favorite_scan_cache
                WHERE source_key = ?
                """,
                (source_key,),
            ).fetchall()

            for row in rows:
                post_key = str(row["post_key"])
                state = str(row["state"] or "settled")
                raw_json = row["post_json"]
                if state == "pending" and raw_json:
                    try:
                        post = Post.model_validate_json(raw_json)
                        ctx.pending_entries[post_key] = (post, row["first_seen_at"])
                    except Exception:
                        continue
                elif state == "settled":
                    ctx.settled_keys.add(post_key)
                    if raw_json:
                        try:
                            payload = json.loads(raw_json)
                            for alias in payload.get("aliases") or []:
                                if isinstance(alias, str) and alias:
                                    ctx.settled_keys.add(alias)
                        except Exception:
                            pass

            self._seed_settled_keys_from_db_and_manifests(
                conn,
                source_key,
                ctx,
                manifest_identities=manifest_identities,
                manifest_post_keys=manifest_post_keys,
                canonical_source_cache_key=canonical_source_cache_key,
                canonical_single_post_key=canonical_single_post_key,
                expand_variants=_expand_key_variants,
            )

            ctx.initialized = bool(
                has_baseline or len(rows) > 0 or len(ctx.settled_keys) > 0
            )
        return ctx

    def _seed_settled_keys_from_db_and_manifests(
        self,
        conn: sqlite3.Connection,
        source_key: str,
        ctx: Any,
        *,
        manifest_identities: set[str] | None,
        manifest_post_keys: set[str] | None,
        canonical_source_cache_key: Any,
        canonical_single_post_key: Any,
        expand_variants: Any,
    ) -> None:
        """Seed ``ctx.settled_keys`` from SQLite completed downloads and manifests."""
        completed_rows = conn.execute(
            """
            SELECT
                m.id AS media_id,
                m.source_url AS media_source_url,
                m.provider_media_id,
                m.post_id,
                m.post_url AS media_post_url,
                p.source_url AS post_source_url,
                p.provider_post_id,
                p.post_url AS post_url
            FROM download_tasks dt
            JOIN media_items m ON m.id = dt.media_id
            LEFT JOIN posts p ON p.id = m.post_id
            WHERE dt.status = 'completed'
            """
        ).fetchall()

        completed_media_ids: set[str] = set()
        post_candidates: dict[str, tuple[str | None, str | None]] = {}
        standalone_keys: list[str] = []

        for row in completed_rows:
            matched_source = False
            for src_col in ("media_source_url", "post_source_url"):
                src_val = row[src_col]
                if src_val and canonical_source_cache_key(str(src_val)) == source_key:
                    matched_source = True
                    break
            if not matched_source:
                continue

            mid = str(row["media_id"])
            completed_media_ids.add(mid)
            if row["provider_media_id"]:
                completed_media_ids.add(str(row["provider_media_id"]))

            pid = row["post_id"]
            if pid:
                post_candidates[str(pid)] = (
                    row["provider_post_id"],
                    row["post_url"] or row["media_post_url"],
                )
            else:
                standalone_keys.append(mid)
                if row["provider_media_id"]:
                    standalone_keys.append(str(row["provider_media_id"]))
                if row["media_post_url"]:
                    canon = canonical_single_post_key(str(row["media_post_url"]))
                    if canon:
                        standalone_keys.append(canon)

        # Also inspect known DB posts for this source so partial multi-item posts
        # (e.g. 1 of 4 carousel images settled) never skip remaining unsettled items,
        # while fully-settled posts (from DB downloads + disk manifests) are seeded.
        manifest_ids = manifest_identities or set()
        partial_post_guards: set[str] = set()

        db_post_rows = conn.execute(
            """
            SELECT p.id AS post_id, p.provider_post_id, p.post_url, p.source_url
            FROM posts p
            """
        ).fetchall()
        matched_post_ids: dict[str, tuple[str | None, str | None]] = {}
        for prow in db_post_rows:
            p_src = prow["source_url"]
            if p_src and canonical_source_cache_key(str(p_src)) == source_key:
                matched_post_ids[str(prow["post_id"])] = (
                    prow["provider_post_id"],
                    prow["post_url"],
                )
        for pid, meta in post_candidates.items():
            matched_post_ids.setdefault(pid, meta)

        if matched_post_ids:
            placeholders = ",".join("?" for _ in matched_post_ids)
            item_rows = conn.execute(
                f"""
                SELECT id, post_id, provider_media_id, post_url, original_url
                FROM media_items
                WHERE post_id IN ({placeholders})
                """,
                tuple(matched_post_ids.keys()),
            ).fetchall()
            items_by_post: dict[str, list[sqlite3.Row]] = {}
            for irow in item_rows:
                items_by_post.setdefault(str(irow["post_id"]), []).append(irow)

            for pid, (prov_post_id, p_url) in matched_post_ids.items():
                p_items = items_by_post.get(pid) or []
                if not p_items:
                    if pid in post_candidates:
                        for raw_k in (
                            pid,
                            prov_post_id,
                            canonical_single_post_key(p_url) if p_url else None,
                        ):
                            for var in expand_variants(raw_k):
                                ctx.settled_keys.add(var)
                    continue

                all_settled = True
                for irow in p_items:
                    mid = str(irow["id"])
                    pmid = str(irow["provider_media_id"] or "")
                    ipurl = str(irow["post_url"] or "")
                    iorig = str(irow["original_url"] or "")
                    canon_item_post = canonical_single_post_key(ipurl) if ipurl else ""
                    item_settled = (
                        mid in completed_media_ids
                        or (bool(pmid) and pmid in completed_media_ids)
                        or mid in manifest_ids
                        or (bool(pmid) and pmid in manifest_ids)
                        or (bool(iorig) and iorig in manifest_ids)
                        or (
                            bool(canon_item_post)
                            and canon_item_post in manifest_ids
                            and len(p_items) == 1
                        )
                    )
                    if not item_settled:
                        all_settled = False
                        break

                if all_settled:
                    for raw_k in (
                        pid,
                        prov_post_id,
                        canonical_single_post_key(p_url) if p_url else None,
                    ):
                        for var in expand_variants(raw_k):
                            ctx.settled_keys.add(var)
                    for irow in p_items:
                        for raw_k in (
                            irow["id"],
                            irow["provider_media_id"],
                            canonical_single_post_key(irow["post_url"])
                            if irow["post_url"]
                            else None,
                        ):
                            for var in expand_variants(raw_k):
                                ctx.settled_keys.add(var)
                else:
                    for raw_k in (
                        pid,
                        prov_post_id,
                        canonical_single_post_key(p_url) if p_url else None,
                    ):
                        for var in expand_variants(raw_k):
                            partial_post_guards.add(var)

        for raw_k in standalone_keys:
            for var in expand_variants(raw_k):
                ctx.settled_keys.add(var)

        if manifest_post_keys:
            for mkey in manifest_post_keys:
                variants = expand_variants(mkey)
                if any(v in partial_post_guards for v in variants):
                    continue
                ctx.settled_keys.update(variants)

    def save_favorite_cache_results(
        self,
        source_url: str,
        provider: str,
        *,
        settled_entries: list[tuple[str, str, list[str]]],
        pending_entries: list[tuple[str, str, Any]],
        remove_pending_keys: list[str] | None = None,
        mark_initialized: bool = True,
    ) -> None:
        """Persist Favorite rescan settled/pending entries in SQLite."""
        from ..scanning.favorite_cache import canonical_source_cache_key

        source_key = canonical_source_cache_key(source_url)
        if not source_key:
            return

        now = datetime.now(UTC).isoformat()
        with get_db_session(self.db_path) as conn:
            if remove_pending_keys:
                for pkey in remove_pending_keys:
                    conn.execute(
                        "DELETE FROM favorite_scan_cache "
                        "WHERE source_key = ? AND post_key = ? AND state = 'pending'",
                        (source_key, pkey),
                    )

            for post_key, section, aliases in settled_entries:
                meta_json = json.dumps({"aliases": aliases[:24]}) if aliases else None
                conn.execute(
                    """
                    INSERT INTO favorite_scan_cache (
                        source_key, provider, post_key, section, state,
                        post_json, first_seen_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'settled', ?, ?, ?)
                    ON CONFLICT(source_key, post_key) DO UPDATE SET
                        provider = excluded.provider,
                        section = CASE
                            WHEN excluded.section != '' THEN excluded.section
                            ELSE favorite_scan_cache.section
                        END,
                        state = 'settled',
                        post_json = COALESCE(excluded.post_json, favorite_scan_cache.post_json),
                        updated_at = excluded.updated_at
                    """,
                    (source_key, provider, post_key, section, meta_json, now, now),
                )

            for post_key, section, post in pending_entries:
                post_json = post.model_dump_json()
                conn.execute(
                    """
                    INSERT INTO favorite_scan_cache (
                        source_key, provider, post_key, section, state,
                        post_json, first_seen_at, updated_at
                    ) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)
                    ON CONFLICT(source_key, post_key) DO UPDATE SET
                        provider = excluded.provider,
                        section = CASE
                            WHEN excluded.section != '' THEN excluded.section
                            ELSE favorite_scan_cache.section
                        END,
                        state = 'pending',
                        post_json = excluded.post_json,
                        updated_at = excluded.updated_at
                    """,
                    (source_key, provider, post_key, section, post_json, now, now),
                )

            if mark_initialized:
                matched_ids, _ = self._matching_saved_source_ids(conn, source_key)
                for sid in matched_ids:
                    conn.execute(
                        "UPDATE saved_sources SET last_favorite_scan_at = ? WHERE id = ?",
                        (now, sid),
                    )

    def clear_favorite_cache(self, source_url: str) -> int:
        """Delete cached Favorite rescan entries for ``source_url``."""
        from ..scanning.favorite_cache import canonical_source_cache_key

        source_key = canonical_source_cache_key(source_url)
        if not source_key:
            return 0
        with get_db_session(self.db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM favorite_scan_cache WHERE source_key = ?",
                (source_key,),
            )
            deleted = int(cursor.rowcount or 0)
            matched_ids, _ = self._matching_saved_source_ids(conn, source_key)
            for sid in matched_ids:
                conn.execute(
                    "UPDATE saved_sources SET last_favorite_scan_at = NULL WHERE id = ?",
                    (sid,),
                )
        return deleted

    # =========================================================================
    # Album Destination Rules (persisted per canonical source URL)
    # =========================================================================

    def get_source_album_rules(self) -> dict[str, dict[str, str]]:
        """Return mapping of canonical source URL -> {'mode': 'direct'|'album', 'name': str}."""
        raw = self.get_preference("source_album_rules", {})
        if not isinstance(raw, dict):
            return {}
        out: dict[str, dict[str, str]] = {}
        for k, v in raw.items():
            if not isinstance(k, str) or not isinstance(v, dict):
                continue
            mode = str(v.get("mode") or "").lower()
            if mode not in ("direct", "album"):
                continue
            name = str(v.get("name") or "").strip() if mode == "album" else ""
            out[k] = {"mode": mode, "name": name}
        return out

    def get_source_album_rule(self, source_url: str) -> dict[str, str] | None:
        """Look up saved album destination rule for ``source_url``."""
        from ..downloader.layout import album_rule_key

        key = album_rule_key(source_url)
        if not key:
            return None
        return self.get_source_album_rules().get(key)

    def set_source_album_rule(
        self,
        source_url: str,
        mode: str,
        album_name: str | None = None,
    ) -> tuple[str, dict[str, str] | None]:
        """Persist or clear the album destination rule for ``source_url``."""
        from ..downloader.layout import album_rule_key
        from ..utils.naming import sanitize_username

        key = album_rule_key(source_url)
        if not key:
            raise ValueError("A valid source URL is required.")
        norm_mode = (mode or "").strip().lower()
        rules = self.get_source_album_rules()

        if norm_mode == "clear":
            rules.pop(key, None)
            self.set_preference("source_album_rules", rules)
            return key, None
        if norm_mode not in ("direct", "album"):
            raise ValueError("Mode must be 'direct', 'album', or 'clear'.")

        if norm_mode == "album":
            safe_name = sanitize_username((album_name or "").strip(), fallback="")
            if not safe_name or safe_name.lower() in ("images", "videos", "audio", "collections"):
                raise ValueError("Please enter a valid album folder name.")
            entry = {"mode": "album", "name": safe_name}
        else:
            entry = {"mode": "direct", "name": ""}

        rules[key] = entry
        self.set_preference("source_album_rules", rules)
        return key, entry

    def apply_source_album_rules(self, items: list[Any]) -> None:
        """Attach saved ``album_folder`` metadata onto MediaItems when not already set."""
        if not items:
            return
        rules = self.get_source_album_rules()
        if not rules:
            return
        from ..downloader.layout import album_rule_key

        for item in items:
            extra = getattr(item, "metadata_extra", None)
            if isinstance(extra, dict) and (
                extra.get("album_folder") or extra.get("album_mode") == "direct"
            ):
                continue
            src = getattr(item, "source_url", None) or ""
            key = album_rule_key(src)
            rule = rules.get(key) if key else None
            if rule and rule.get("mode") == "album" and rule.get("name"):
                if not isinstance(extra, dict):
                    extra = {}
                    item.metadata_extra = extra
                extra["album_folder"] = rule["name"]


# Default singleton instance bound to default_config.database_path
default_repository = MediaRepository()
