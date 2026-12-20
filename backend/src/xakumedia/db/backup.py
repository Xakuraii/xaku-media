"""Portable cross-device SQLite backup & restore (metadata, sources, and scan cache)."""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import __version__
from ..core.config import default_config
from ..core.logging import get_logger
from ..db import default_repository
from ..db.connection import get_db_read_session, get_db_session
from ..db.repository import MediaRepository
from ..db.schema import get_current_version
from ..downloader.library import LibraryLookupContext, collect_manifest_settled_for_source
from ..scanning.favorite_cache import canonical_source_cache_key
from ..sources.avatars import (
    _ALLOWED_AVATAR_EXTS,
    _avatar_dir,
    avatar_cache_key,
    get_cached_avatar_path,
    prefetch_missing_avatars_async,
)
from ..utils.stable_ids import stable_id

logger = get_logger("db.backup")

BACKUP_FORMAT = "xakumedia-portable-backup"
BACKUP_VERSION = 1

PORTABLE_PREFERENCE_KEYS: frozenset[str] = frozenset(
    {
        "max_concurrent_downloads",
        "max_downloads_per_host",
        "max_download_speed_kbps",
        "max_retries",
        "request_timeout_seconds",
        "default_video_resolution",
        "default_video_container",
        "default_image_format",
        "chronological_date_naming",
        "theme",
        "log_level",
        "filename_template",
        "subfolder_by_author",
        "subfolder_by_platform",
        "auto_skip_downloaded",
        "only_new_default",
        "language",
        "source_album_rules",
    }
)

_FORBIDDEN_PREF_TOKENS = ("dir", "path", "folder", "cookie", "token", "secret", "password")
_SENSITIVE_HEADER_TOKENS = (
    "authorization",
    "cookie",
    "token",
    "secret",
    "auth",
    "api-key",
    "apikey",
    "session",
)

_MAX_SCAN_HISTORY_EXPORT = 500
_MAX_BACKUP_AVATAR_BYTES = 512 * 1024


def _read_avatar_backup_blob(source_url: str) -> tuple[str | None, str | None]:
    cached = get_cached_avatar_path(source_url)
    if not cached:
        return None, None
    p = Path(cached)
    ext = p.suffix.lower()
    if ext not in _ALLOWED_AVATAR_EXTS:
        return None, None
    try:
        raw = p.read_bytes()
    except OSError:
        return None, None
    if not raw or len(raw) > _MAX_BACKUP_AVATAR_BYTES:
        return None, None
    return ext, base64.b64encode(raw).decode("ascii")


def _restore_avatar_backup_blob(
    target_url: str,
    ext_val: Any,
    b64_val: Any,
    remote_url: str | None = None,
) -> bool:
    if not isinstance(ext_val, str) or not isinstance(b64_val, str) or not b64_val.strip():
        return False
    ext = ext_val.strip().lower()
    if ext not in _ALLOWED_AVATAR_EXTS:
        return False
    try:
        raw = base64.b64decode(b64_val.encode("ascii"), validate=True)
    except Exception:
        return False
    if not raw or len(raw) > _MAX_BACKUP_AVATAR_BYTES:
        return False

    folder = _avatar_dir()
    folder.mkdir(parents=True, exist_ok=True)
    key = avatar_cache_key(target_url)
    target = folder / f"{key}{ext}"
    temp = folder / f"{key}.{threading.get_ident()}.bak.tmp"
    try:
        temp.write_bytes(raw)
        os.replace(temp, target)
        for other_ext in _ALLOWED_AVATAR_EXTS:
            if other_ext != ext:
                (folder / f"{key}{other_ext}").unlink(missing_ok=True)
        if remote_url:
            meta_temp = folder / f"{key}.json.{threading.get_ident()}.tmp"
            meta_temp.write_text(json.dumps({"remote_url": remote_url}), encoding="utf-8")
            os.replace(meta_temp, folder / f"{key}.json")
        return True
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def canonical_source_id(url: str) -> str:
    """Return a deterministic cross-device ID for a saved source URL."""
    cleaned = (url or "").strip()
    canonical_key = canonical_source_cache_key(cleaned) or cleaned.lower()
    return stable_id("source", canonical_key)


def _is_portable_pref_key(key: str) -> bool:
    if not key or key not in PORTABLE_PREFERENCE_KEYS:
        return False
    lowered = key.lower()
    return not any(tok in lowered for tok in _FORBIDDEN_PREF_TOKENS)


def sanitize_domain_headers(headers: dict[str, Any] | None) -> dict[str, str]:
    """Strip secret/session headers while preserving safe portability headers (User-Agent, etc.)."""
    if not isinstance(headers, dict):
        return {}
    cleaned: dict[str, str] = {}
    for raw_k, raw_v in headers.items():
        if not isinstance(raw_k, str):
            continue
        key = raw_k.strip()
        if not key:
            continue
        lowered = key.lower()
        if any(tok in lowered for tok in _SENSITIVE_HEADER_TOKENS):
            continue
        val = str(raw_v) if raw_v is not None else ""
        if val:
            cleaned[key] = val
    return cleaned


def _resolve_db_file(repository: MediaRepository) -> Path | None:
    db_path = repository.db_path
    if db_path is None:
        return default_config.database_path
    p = Path(db_path)
    return p


def get_backup_info(repository: MediaRepository | None = None) -> dict[str, Any]:
    """Return live counts of portable data stored in the local database."""
    repo = repository or default_repository
    db_file = _resolve_db_file(repo)
    db_size_bytes = 0
    if db_file is not None and db_file.is_file():
        try:
            db_size_bytes = int(db_file.stat().st_size)
        except OSError:
            db_size_bytes = 0

    with get_db_read_session(repo.db_path) as conn:
        schema_version = get_current_version(conn)
        sources_row = conn.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN is_favorite = 1 THEN 1 ELSE 0 END) AS favs "
            "FROM saved_sources"
        ).fetchone()
        source_url_rows = conn.execute("SELECT url FROM saved_sources").fetchall()
        collections_row = conn.execute(
            "SELECT COUNT(*) AS total FROM source_collections"
        ).fetchone()
        cache_row = conn.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN state = 'settled' THEN 1 ELSE 0 END) AS settled, "
            "SUM(CASE WHEN state != 'settled' THEN 1 ELSE 0 END) AS pending "
            "FROM favorite_scan_cache"
        ).fetchone()
        history_row = conn.execute("SELECT COUNT(*) AS total FROM scan_history").fetchone()
        pref_rows = conn.execute("SELECT key FROM app_preferences").fetchall()
        header_rows = conn.execute("SELECT domain, headers_json FROM domain_headers").fetchall()

        from ..smart_collections.backup_sync import collect_smart_collections_backup_counts

        sc_counts = collect_smart_collections_backup_counts(conn)

    portable_prefs = sum(1 for r in pref_rows if _is_portable_pref_key(str(r["key"])))
    portable_headers = 0
    for row in header_rows:
        try:
            parsed = json.loads(row["headers_json"] or "{}")
        except (json.JSONDecodeError, TypeError):
            parsed = {}
        if sanitize_domain_headers(parsed):
            portable_headers += 1

    cached_avatars = sum(
        1 for r in source_url_rows if r["url"] and get_cached_avatar_path(str(r["url"]))
    )
    return {
        "backup_version": BACKUP_VERSION,
        "schema_version": int(schema_version),
        "db_size_bytes": db_size_bytes,
        "saved_sources": int(sources_row["total"] or 0),
        "favorites": int(sources_row["favs"] or 0),
        "cached_avatars": cached_avatars,
        "source_collections": int(collections_row["total"] or 0),
        "scan_cache_entries": int(cache_row["total"] or 0),
        "settled_entries": int(cache_row["settled"] or 0),
        "pending_entries": int(cache_row["pending"] or 0),
        "scan_history": int(history_row["total"] or 0),
        "portable_preferences": portable_prefs,
        "domain_headers": portable_headers,
        "includes_media_files": False,
        **sc_counts,
    }


def _collect_table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(r[1]) for r in rows}


def build_portable_backup(
    repository: MediaRepository | None = None,
    *,
    include_manifest_cache: bool = True,
    include_scan_history: bool = True,
) -> dict[str, Any]:
    """Assemble a clean, cross-device portable JSON payload from SQLite."""
    repo = repository or default_repository
    now_iso = datetime.now(UTC).isoformat()

    with get_db_read_session(repo.db_path) as conn:
        ss_cols = _collect_table_columns(conn, "saved_sources")
        source_rows = conn.execute(
            "SELECT * FROM saved_sources ORDER BY updated_at DESC, created_at DESC"
        ).fetchall()

        saved_sources: list[dict[str, Any]] = []
        for row in source_rows:
            url = str(row["url"] or "").strip()
            if not url:
                continue
            try:
                tags = json.loads(row["tags_json"] or "[]")
            except (json.JSONDecodeError, TypeError):
                tags = []
            if not isinstance(tags, list):
                tags = []
            avatar_ext, avatar_b64 = _read_avatar_backup_blob(url)
            src_record: dict[str, Any] = {
                "id": canonical_source_id(url),
                "url": url,
                "title": str(row["title"] or url),
                "platform": row["platform"],
                "category": row["category"],
                "author": row["author"],
                "thumbnail_url": row["thumbnail_url"],
                "tags": [str(t) for t in tags if str(t).strip()],
                "is_favorite": bool(row["is_favorite"]) if "is_favorite" in ss_cols else False,
                "last_scanned_at": row["last_scanned_at"],
                "last_favorite_scan_at": (
                    row["last_favorite_scan_at"]
                    if "last_favorite_scan_at" in ss_cols
                    else None
                ),
                "last_item_count": int(row["last_item_count"] or 0),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            if avatar_ext and avatar_b64:
                src_record["avatar_ext"] = avatar_ext
                src_record["avatar_data_b64"] = avatar_b64
            saved_sources.append(src_record)

        col_rows = conn.execute(
            "SELECT id, name, normalized_name, color, parent_id, created_at, updated_at "
            "FROM source_collections "
            "ORDER BY updated_at DESC, name COLLATE NOCASE ASC"
        ).fetchall()
        col_name_by_id = {
            str(crow["id"]): " ".join(str(crow["name"] or "").strip().split())
            for crow in col_rows
        }
        col_member_rows = conn.execute(
            "SELECT sci.collection_id, ss.url "
            "FROM source_collection_items sci "
            "JOIN saved_sources ss ON ss.id = sci.source_id "
            "ORDER BY sci.position ASC, sci.added_at ASC"
        ).fetchall()
        member_urls_by_col: dict[str, list[str]] = {}
        for mrow in col_member_rows:
            cid = str(mrow["collection_id"] or "").strip()
            murl = str(mrow["url"] or "").strip()
            if cid and murl:
                member_urls_by_col.setdefault(cid, []).append(murl)

        source_collections: list[dict[str, Any]] = []
        for crow in col_rows:
            cname = " ".join(str(crow["name"] or "").strip().split())
            if not cname:
                continue
            raw_cid = str(crow["id"])
            raw_pid = str(crow["parent_id"]) if crow["parent_id"] else None
            parent_name = col_name_by_id.get(raw_pid) if raw_pid else None
            source_collections.append(
                {
                    "id": stable_id("collection", cname.lower()),
                    "name": cname,
                    "color": crow["color"],
                    "parent_id": stable_id("collection", parent_name.lower())
                    if parent_name
                    else None,
                    "parent_name": parent_name,
                    "member_urls": list(dict.fromkeys(member_urls_by_col.get(raw_cid, []))),
                    "created_at": crow["created_at"],
                    "updated_at": crow["updated_at"],
                }
            )

        cache_rows = conn.execute(
            "SELECT source_key, provider, post_key, section, state, post_json, "
            "first_seen_at, updated_at "
            "FROM favorite_scan_cache "
            "ORDER BY updated_at DESC"
        ).fetchall()

        cache_entries: list[dict[str, Any]] = []
        seen_cache_pairs: set[tuple[str, str]] = set()
        for row in cache_rows:
            skey = str(row["source_key"] or "").strip()
            pkey = str(row["post_key"] or "").strip()
            if not skey or not pkey or (skey, pkey) in seen_cache_pairs:
                continue
            seen_cache_pairs.add((skey, pkey))
            state = str(row["state"] or "settled")
            # Preserve pending snapshots and lightweight alias metadata on settled entries.
            post_json = row["post_json"]
            cache_entries.append(
                {
                    "source_key": skey,
                    "provider": str(row["provider"] or ""),
                    "post_key": pkey,
                    "section": str(row["section"] or ""),
                    "state": state,
                    "post_json": post_json,
                    "first_seen_at": row["first_seen_at"],
                    "updated_at": row["updated_at"],
                }
            )

        pref_rows = conn.execute("SELECT key, value FROM app_preferences").fetchall()
        from ..smart_collections.backup_sync import export_smart_collections_payload

        sc_payload = export_smart_collections_payload(conn)
        portable_prefs: dict[str, Any] = {}
        for row in pref_rows:
            k = str(row["key"] or "")
            if not _is_portable_pref_key(k):
                continue
            raw_val = row["value"]
            try:
                portable_prefs[k] = json.loads(raw_val)
            except (json.JSONDecodeError, TypeError):
                portable_prefs[k] = raw_val

        header_rows = conn.execute("SELECT domain, headers_json FROM domain_headers").fetchall()
        sanitized_headers: dict[str, dict[str, str]] = {}
        for row in header_rows:
            dom = str(row["domain"] or "").strip().lower()
            if not dom:
                continue
            try:
                parsed = json.loads(row["headers_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                continue
            clean_map = sanitize_domain_headers(parsed)
            if clean_map:
                sanitized_headers[dom] = clean_map

        scan_history: list[dict[str, Any]] = []
        if include_scan_history:
            sh_cols = _collect_table_columns(conn, "scan_history")
            sh_rows = conn.execute(
                "SELECT * FROM scan_history ORDER BY scanned_at DESC LIMIT ?",
                (_MAX_SCAN_HISTORY_EXPORT,),
            ).fetchall()
            for row in sh_rows:
                scan_history.append(
                    {
                        "id": str(row["id"]),
                        "raw_url": str(row["raw_url"]),
                        "normalized_url": str(row["normalized_url"]),
                        "category": str(row["category"]),
                        "platform": row["platform"],
                        "domain": row["domain"],
                        "title_hint": row["title_hint"],
                        "author_hint": row["author_hint"],
                        "item_count": int(row["item_count"] or 0),
                        "is_supported": int(row["is_supported"] or 0),
                        "status": row["status"] if "status" in sh_cols else "completed",
                        "provider": row["provider"] if "provider" in sh_cols else None,
                        "posts_count": (
                            int(row["posts_count"] or 0) if "posts_count" in sh_cols else 0
                        ),
                        "images_count": (
                            int(row["images_count"] or 0) if "images_count" in sh_cols else 0
                        ),
                        "videos_count": (
                            int(row["videos_count"] or 0) if "videos_count" in sh_cols else 0
                        ),
                        "pages_fetched": (
                            int(row["pages_fetched"] or 0) if "pages_fetched" in sh_cols else 0
                        ),
                        "stop_reason": row["stop_reason"] if "stop_reason" in sh_cols else None,
                        "hidden_from_scan_media": (
                            int(row["hidden_from_scan_media"] or 0)
                            if "hidden_from_scan_media" in sh_cols
                            else 0
                        ),
                        "scanned_at": row["scanned_at"],
                        "completed_at": row["completed_at"] if "completed_at" in sh_cols else None,
                    }
                )

    if include_manifest_cache and saved_sources:
        try:
            ctx = LibraryLookupContext()
            for src in saved_sources:
                src_url = src["url"]
                skey = canonical_source_cache_key(src_url)
                if not skey:
                    continue
                _, settled_post_keys = collect_manifest_settled_for_source(src_url, context=ctx)
                provider = str(src.get("platform") or "").lower()
                for pkey in sorted(settled_post_keys):
                    if (skey, pkey) in seen_cache_pairs:
                        continue
                    seen_cache_pairs.add((skey, pkey))
                    cache_entries.append(
                        {
                            "source_key": skey,
                            "provider": provider,
                            "post_key": pkey,
                            "section": "",
                            "state": "settled",
                            "post_json": None,
                            "first_seen_at": now_iso,
                            "updated_at": now_iso,
                        }
                    )
        except Exception as exc:
            logger.debug(f"Manifest cache folding skipped during backup export: {exc}")

    sc_col_cnt = len(sc_payload.get("collections") or []) if sc_payload else 0
    sc_item_cnt = len(sc_payload.get("items") or []) if sc_payload else 0
    sc_fp_cnt = len(sc_payload.get("fingerprints") or []) if sc_payload else 0
    sc_dec_cnt = len(sc_payload.get("review_decisions") or []) if sc_payload else 0
    cached_avatar_cnt = sum(1 for s in saved_sources if s.get("avatar_data_b64"))
    counts = {
        "saved_sources": len(saved_sources),
        "favorites": sum(1 for s in saved_sources if s.get("is_favorite")),
        "cached_avatars": cached_avatar_cnt,
        "source_collections": len(source_collections),
        "scan_cache_entries": len(cache_entries),
        "preferences": len(portable_prefs),
        "domain_headers": len(sanitized_headers),
        "scan_history": len(scan_history),
        "smart_collections": sc_col_cnt,
        "smart_collection_items": sc_item_cnt,
        "smart_fingerprints": sc_fp_cnt,
        "smart_review_decisions": sc_dec_cnt,
    }
    return {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "app_version": __version__,
        "exported_at": now_iso,
        "includes_media_files": False,
        "counts": counts,
        "data": {
            "saved_sources": saved_sources,
            "source_collections": source_collections,
            "favorite_scan_cache": cache_entries,
            "preferences": portable_prefs,
            "domain_headers": sanitized_headers,
            "scan_history": scan_history,
            "smart_collections": sc_payload,
        },
    }


def export_portable_backup(
    destination_path: str | Path,
    repository: MediaRepository | None = None,
    *,
    include_manifest_cache: bool = True,
    include_scan_history: bool = True,
) -> dict[str, Any]:
    """Write a portable JSON backup atomically to ``destination_path``."""
    repo = repository or default_repository
    dest = Path(str(destination_path)).expanduser()
    if not str(dest).strip():
        raise ValueError("Backup destination path is required.")

    payload = build_portable_backup(
        repository=repo,
        include_manifest_cache=include_manifest_cache,
        include_scan_history=include_scan_history,
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_name(f".{dest.name}.{threading.get_ident()}.tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp_path.write_text(text, encoding="utf-8")
    os.replace(tmp_path, dest)

    return {
        "file_path": str(dest),
        "size_bytes": int(dest.stat().st_size),
        "exported_at": payload["exported_at"],
        "counts": payload["counts"],
    }


def _max_iso(a: str | None, b: str | None) -> str | None:
    if a and b:
        return a if str(a) >= str(b) else b
    return a or b


def import_portable_backup(
    source_path: str | Path,
    repository: MediaRepository | None = None,
    *,
    mode: str = "merge",
) -> dict[str, Any]:
    """Restore a portable backup file into the local SQLite database.

    ``mode='merge'`` preserves existing sources, cache, and settings while adding/updating
    imported items. ``mode='replace'`` clears saved sources, scan cache, scan history, and
    non-secret headers before importing. Local machine directory settings and local browser
    cookie profiles are NEVER deleted or overwritten.
    """
    normalized_mode = (mode or "merge").strip().lower()
    if normalized_mode not in ("merge", "replace"):
        raise ValueError(f"Invalid restore mode '{mode}'. Expected 'merge' or 'replace'.")

    src = Path(str(source_path)).expanduser()
    if not src.is_file():
        raise ValueError(f"Backup file not found: {src}")

    try:
        raw_text = src.read_text(encoding="utf-8")
        payload = json.loads(raw_text)
    except Exception as exc:
        raise ValueError(f"Invalid or corrupted backup JSON file: {exc}") from exc

    if not isinstance(payload, dict) or payload.get("format") != BACKUP_FORMAT:
        raise ValueError("Selected file is not a valid XakuMedia portable backup.")

    version = payload.get("version")
    if not isinstance(version, int) or version < 1 or version > BACKUP_VERSION:
        raise ValueError(
            f"Unsupported backup version '{version}'. Please update XakuMedia before restoring."
        )

    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("Backup file is missing the 'data' payload section.")

    repo = repository or default_repository
    now_iso = datetime.now(UTC).isoformat()

    incoming_sources = data.get("saved_sources") or []
    incoming_collections = data.get("source_collections") or []
    incoming_cache = data.get("favorite_scan_cache") or []
    incoming_prefs = data.get("preferences") or {}
    incoming_headers = data.get("domain_headers") or {}
    incoming_history = data.get("scan_history") or []
    incoming_sc = data.get("smart_collections") or {}

    if (
        not isinstance(incoming_sources, list)
        or not isinstance(incoming_collections, list)
        or not isinstance(incoming_cache, list)
    ):
        raise ValueError("Backup contains malformed sources, collections, or scan cache entries.")

    restored_sources = 0
    restored_favorites = 0
    restored_avatars = 0
    restored_collections = 0
    restored_cache = 0
    restored_prefs = 0
    restored_headers = 0
    restored_history = 0

    with get_db_session(repo.db_path) as conn:
        if normalized_mode == "replace":
            conn.execute("DELETE FROM favorite_scan_cache")
            conn.execute("DELETE FROM source_collection_items")
            conn.execute("DELETE FROM source_collections")
            conn.execute("DELETE FROM saved_sources")
            conn.execute("DELETE FROM scan_history")
            # Remove only non-secret headers; keep domains that hold auth/cookies intact.
            existing_hdr_rows = conn.execute(
                "SELECT domain, headers_json FROM domain_headers"
            ).fetchall()
            for hdr_row in existing_hdr_rows:
                try:
                    parsed_hdr = json.loads(hdr_row["headers_json"] or "{}")
                except (json.JSONDecodeError, TypeError):
                    parsed_hdr = {}
                secret_only = {
                    k: v
                    for k, v in (parsed_hdr.items() if isinstance(parsed_hdr, dict) else [])
                    if k not in sanitize_domain_headers(parsed_hdr)
                }
                if secret_only:
                    conn.execute(
                        "UPDATE domain_headers SET headers_json = ?, updated_at = ? "
                        "WHERE domain = ?",
                        (json.dumps(secret_only), now_iso, hdr_row["domain"]),
                    )
                else:
                    conn.execute(
                        "DELETE FROM domain_headers WHERE domain = ?",
                        (hdr_row["domain"],),
                    )

        # Index existing sources by canonical key & exact URL for duplicate-free merging
        existing_by_canonical: dict[str, sqlite3.Row] = {}
        existing_by_url: dict[str, sqlite3.Row] = {}
        for row in conn.execute("SELECT * FROM saved_sources").fetchall():
            u = str(row["url"] or "")
            existing_by_url[u] = row
            ck = canonical_source_cache_key(u)
            if ck and ck not in existing_by_canonical:
                existing_by_canonical[ck] = row

        for entry in incoming_sources:
            if not isinstance(entry, dict):
                continue
            url = str(entry.get("url") or "").strip()
            if not url:
                continue
            ckey = canonical_source_cache_key(url) or url.lower()
            det_id = canonical_source_id(url)
            existing = existing_by_url.get(url) or existing_by_canonical.get(ckey)

            raw_tags = entry.get("tags") or []
            in_tags = (
                [str(t).strip() for t in raw_tags if str(t).strip()]
                if isinstance(raw_tags, list)
                else []
            )
            in_fav = bool(entry.get("is_favorite", False))

            if existing is not None:
                target_id = str(existing["id"])
                target_url = str(existing["url"])
                try:
                    ex_tags = json.loads(existing["tags_json"] or "[]")
                except (json.JSONDecodeError, TypeError):
                    ex_tags = []
                merged_tags = list(
                    dict.fromkeys([*(ex_tags if isinstance(ex_tags, list) else []), *in_tags])
                )
                merged_fav = 1 if (bool(existing["is_favorite"]) or in_fav) else 0
                merged_scanned = _max_iso(existing["last_scanned_at"], entry.get("last_scanned_at"))
                merged_fav_scan = _max_iso(
                    existing["last_favorite_scan_at"],
                    entry.get("last_favorite_scan_at"),
                )
                merged_count = max(
                    int(existing["last_item_count"] or 0),
                    int(entry.get("last_item_count") or 0),
                )
                title = str(existing["title"] or "").strip() or str(entry.get("title") or url)
                platform = existing["platform"] or entry.get("platform")
                category = existing["category"] or entry.get("category")
                author = existing["author"] or entry.get("author")
                thumbnail_url = existing["thumbnail_url"] or entry.get("thumbnail_url")
                updated_at = _max_iso(existing["updated_at"], entry.get("updated_at")) or now_iso
                conn.execute(
                    """
                    UPDATE saved_sources
                    SET title = ?, platform = ?, category = ?, author = ?,
                        thumbnail_url = ?, tags_json = ?, is_favorite = ?,
                        last_scanned_at = ?, last_favorite_scan_at = ?,
                        last_item_count = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        title,
                        platform,
                        category,
                        author,
                        thumbnail_url,
                        json.dumps(merged_tags),
                        merged_fav,
                        merged_scanned,
                        merged_fav_scan,
                        merged_count,
                        updated_at,
                        target_id,
                    ),
                )
                if merged_fav:
                    restored_favorites += 1
            else:
                target_id = det_id
                target_url = url
                fav_int = 1 if in_fav else 0
                conn.execute(
                    """
                    INSERT INTO saved_sources (
                        id, url, title, platform, category, author, thumbnail_url,
                        tags_json, is_favorite, last_favorite_scan_at,
                        last_scanned_at, last_item_count, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(url) DO UPDATE SET
                        title = excluded.title,
                        platform = COALESCE(saved_sources.platform, excluded.platform),
                        category = COALESCE(saved_sources.category, excluded.category),
                        author = COALESCE(saved_sources.author, excluded.author),
                        thumbnail_url = COALESCE(
                            saved_sources.thumbnail_url, excluded.thumbnail_url
                        ),
                        tags_json = excluded.tags_json,
                        is_favorite = MAX(saved_sources.is_favorite, excluded.is_favorite),
                        last_favorite_scan_at = COALESCE(
                            excluded.last_favorite_scan_at, saved_sources.last_favorite_scan_at
                        ),
                        last_scanned_at = COALESCE(
                            excluded.last_scanned_at, saved_sources.last_scanned_at
                        ),
                        last_item_count = MAX(
                            saved_sources.last_item_count, excluded.last_item_count
                        ),
                        updated_at = excluded.updated_at
                    """,
                    (
                        target_id,
                        target_url,
                        str(entry.get("title") or target_url),
                        entry.get("platform"),
                        entry.get("category"),
                        entry.get("author"),
                        entry.get("thumbnail_url"),
                        json.dumps(list(dict.fromkeys(in_tags))),
                        fav_int,
                        entry.get("last_favorite_scan_at"),
                        entry.get("last_scanned_at"),
                        int(entry.get("last_item_count") or 0),
                        entry.get("created_at") or now_iso,
                        entry.get("updated_at") or now_iso,
                    ),
                )
                # Refresh cache map in case later entries alias the same source
                refreshed_row = conn.execute(
                    "SELECT * FROM saved_sources WHERE url = ?", (target_url,)
                ).fetchone()
                if refreshed_row is not None:
                    existing_by_url[target_url] = refreshed_row
                    existing_by_canonical[ckey] = refreshed_row
                if fav_int:
                    restored_favorites += 1
            if _restore_avatar_backup_blob(
                target_url,
                entry.get("avatar_ext"),
                entry.get("avatar_data_b64"),
                entry.get("thumbnail_url"),
            ):
                restored_avatars += 1
            restored_sources += 1

        # Restore saved source collection folders and attach resolved local member sources
        restored_col_ids_by_norm: dict[str, str] = {}
        restored_col_ids_by_legacy: dict[str, str] = {}
        pending_parent_links: list[tuple[str, str | None, str | None]] = []

        for col_entry in incoming_collections:
            if not isinstance(col_entry, dict):
                continue
            cname = " ".join(str(col_entry.get("name") or "").strip().split())
            if not cname:
                continue
            cnorm = cname.lower()
            raw_color = col_entry.get("color")
            clean_color = (
                raw_color.strip() or None if isinstance(raw_color, str) else None
            )
            existing_col = conn.execute(
                "SELECT * FROM source_collections WHERE normalized_name = ?",
                (cnorm,),
            ).fetchone()
            if existing_col is not None:
                col_id = str(existing_col["id"])
                merged_color = existing_col["color"] or clean_color
                merged_updated = (
                    _max_iso(existing_col["updated_at"], col_entry.get("updated_at"))
                    or now_iso
                )
                conn.execute(
                    "UPDATE source_collections SET color = ?, updated_at = ? WHERE id = ?",
                    (merged_color, merged_updated, col_id),
                )
            else:
                col_id = stable_id("collection", cnorm)
                if conn.execute(
                    "SELECT 1 FROM source_collections WHERE id = ?", (col_id,)
                ).fetchone():
                    col_id = stable_id("collection", f"{cnorm}:{restored_collections}")
                conn.execute(
                    """
                    INSERT INTO source_collections (
                        id, name, normalized_name, color, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        col_id,
                        cname,
                        cnorm,
                        clean_color,
                        col_entry.get("created_at") or now_iso,
                        col_entry.get("updated_at") or now_iso,
                    ),
                )

            restored_col_ids_by_norm[cnorm] = col_id
            if col_entry.get("id"):
                restored_col_ids_by_legacy[str(col_entry["id"])] = col_id
            raw_pname = col_entry.get("parent_name")
            raw_pid = col_entry.get("parent_id")
            if raw_pname or raw_pid:
                pending_parent_links.append(
                    (
                        col_id,
                        " ".join(str(raw_pname).strip().split()).lower() if raw_pname else None,
                        str(raw_pid).strip() if raw_pid else None,
                    )
                )

            member_urls = col_entry.get("member_urls") or []
            if isinstance(member_urls, list):
                max_pos_row = conn.execute(
                    "SELECT COALESCE(MAX(position), -1) FROM source_collection_items "
                    "WHERE collection_id = ?",
                    (col_id,),
                ).fetchone()
                next_pos = int(max_pos_row[0]) + 1 if max_pos_row else 0
                for raw_murl in member_urls:
                    murl = str(raw_murl or "").strip()
                    if not murl:
                        continue
                    mkey = canonical_source_cache_key(murl) or murl.lower()
                    matched_src = existing_by_url.get(murl) or existing_by_canonical.get(mkey)
                    if matched_src is None:
                        continue
                    conn.execute(
                        "INSERT OR IGNORE INTO source_collection_items "
                        "(collection_id, source_id, position, added_at) VALUES (?, ?, ?, ?)",
                        (col_id, str(matched_src["id"]), next_pos, now_iso),
                    )
                    next_pos += 1
            restored_collections += 1

        # Second pass: link nested parent folders once all collections exist
        for child_col_id, pnorm, legacy_pid in pending_parent_links:
            resolved_pid = None
            if pnorm:
                resolved_pid = restored_col_ids_by_norm.get(pnorm)
            if not resolved_pid and legacy_pid:
                resolved_pid = restored_col_ids_by_legacy.get(legacy_pid)
            if not resolved_pid or resolved_pid == child_col_id:
                continue
            try:
                repo._resolve_valid_parent_id(conn, resolved_pid, child_id=child_col_id)
                conn.execute(
                    "UPDATE source_collections SET parent_id = ? WHERE id = ? "
                    "AND (parent_id IS NULL OR ? = 'replace')",
                    (resolved_pid, child_col_id, normalized_mode),
                )
            except ValueError:
                continue

        # Restore favorite_scan_cache entries (prefer 'settled' over 'pending')
        for item in incoming_cache:
            if not isinstance(item, dict):
                continue
            skey = canonical_source_cache_key(str(item.get("source_key") or ""))
            pkey = str(item.get("post_key") or "").strip()
            if not skey or not pkey:
                continue
            state = "settled" if item.get("state") == "settled" else "pending"
            post_json = item.get("post_json")
            conn.execute(
                """
                INSERT INTO favorite_scan_cache (
                    source_key, provider, post_key, section, state, post_json,
                    first_seen_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_key, post_key) DO UPDATE SET
                    provider = COALESCE(
                        NULLIF(excluded.provider, ''), favorite_scan_cache.provider
                    ),
                    section = COALESCE(NULLIF(excluded.section, ''), favorite_scan_cache.section),
                    state = CASE
                        WHEN favorite_scan_cache.state = 'settled' OR excluded.state = 'settled'
                        THEN 'settled'
                        ELSE 'pending'
                    END,
                    post_json = CASE
                        WHEN favorite_scan_cache.state = 'settled'
                        THEN COALESCE(favorite_scan_cache.post_json, excluded.post_json)
                        ELSE COALESCE(excluded.post_json, favorite_scan_cache.post_json)
                    END,
                    updated_at = COALESCE(excluded.updated_at, favorite_scan_cache.updated_at)
                """,
                (
                    skey,
                    str(item.get("provider") or ""),
                    pkey,
                    str(item.get("section") or ""),
                    state,
                    post_json if isinstance(post_json, str) else None,
                    str(item.get("first_seen_at") or now_iso),
                    str(item.get("updated_at") or now_iso),
                ),
            )
            restored_cache += 1

        # Restore portable preferences only (never local filesystem paths or cookies)
        if isinstance(incoming_prefs, dict):
            for k, v in incoming_prefs.items():
                key = str(k)
                if not _is_portable_pref_key(key):
                    continue
                conn.execute(
                    """
                    INSERT INTO app_preferences (key, value, updated_at)
                    VALUES (?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (key, json.dumps(v)),
                )
                restored_prefs += 1

        # Restore sanitized non-secret domain headers without touching local auth headers
        if isinstance(incoming_headers, dict):
            for raw_dom, hdrs in incoming_headers.items():
                dom = str(raw_dom or "").strip().lower()
                if not dom or not isinstance(hdrs, dict):
                    continue
                clean_incoming = sanitize_domain_headers(hdrs)
                if not clean_incoming:
                    continue
                row = conn.execute(
                    "SELECT headers_json FROM domain_headers WHERE domain = ?", (dom,)
                ).fetchone()
                merged_headers: dict[str, str] = {}
                if row is not None:
                    try:
                        existing_parsed = json.loads(row["headers_json"] or "{}")
                        if isinstance(existing_parsed, dict):
                            merged_headers.update(
                                {str(hk): str(hv) for hk, hv in existing_parsed.items()}
                            )
                    except (json.JSONDecodeError, TypeError):
                        pass
                # Add missing non-secret headers (existing local overrides win in merge)
                for hk, hv in clean_incoming.items():
                    if hk not in merged_headers or normalized_mode == "replace":
                        merged_headers[hk] = hv
                conn.execute(
                    """
                    INSERT INTO domain_headers (domain, headers_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(domain) DO UPDATE SET
                        headers_json = excluded.headers_json,
                        updated_at = excluded.updated_at
                    """,
                    (dom, json.dumps(merged_headers), now_iso),
                )
                restored_headers += 1

        # Restore lightweight scan_history summaries (INSERT OR IGNORE keeps existing IDs safe)
        if isinstance(incoming_history, list):
            for item in incoming_history:
                if not isinstance(item, dict):
                    continue
                hist_id = str(item.get("id") or "").strip()
                raw_url = str(item.get("raw_url") or "").strip()
                if not hist_id or not raw_url:
                    continue
                conn.execute(
                    """
                    INSERT OR IGNORE INTO scan_history (
                        id, raw_url, normalized_url, category, platform, domain,
                        title_hint, author_hint, item_count, is_supported,
                        status, provider, posts_count, images_count, videos_count,
                        pages_fetched, stop_reason, hidden_from_scan_media,
                        scanned_at, completed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        hist_id,
                        raw_url,
                        str(item.get("normalized_url") or raw_url),
                        str(item.get("category") or "unknown"),
                        item.get("platform"),
                        item.get("domain"),
                        item.get("title_hint"),
                        item.get("author_hint"),
                        int(item.get("item_count") or 0),
                        (
                            int(item["is_supported"])
                            if item.get("is_supported") is not None
                            else 1
                        ),
                        str(item.get("status") or "completed"),
                        item.get("provider"),
                        int(item.get("posts_count") or 0),
                        int(item.get("images_count") or 0),
                        int(item.get("videos_count") or 0),
                        int(item.get("pages_fetched") or 0),
                        item.get("stop_reason"),
                        int(item.get("hidden_from_scan_media") or 0),
                        str(item.get("scanned_at") or now_iso),
                        item.get("completed_at"),
                    ),
                )
                restored_history += 1

        from ..smart_collections.backup_sync import import_smart_collections_payload

        sc_restored = import_smart_collections_payload(conn, incoming_sc, mode=normalized_mode)

    # Reload runtime configuration & clear cached domain headers after commit
    with repo._auth_cache_lock:
        repo._domain_headers_cache = None
    repo.load_saved_preferences()

    from ..smart_collections.backup_sync import reconcile_smart_collections_after_restore

    reconcile_smart_collections_after_restore(repo.db_path)

    try:
        prefetch_missing_avatars_async(repo.list_saved_sources(), max_count=80, repository=repo)
    except Exception as exc:
        logger.debug(f"Avatar prefetch after restore skipped: {exc}")

    return {
        "mode": normalized_mode,
        "backup_exported_at": payload.get("exported_at"),
        "backup_app_version": payload.get("app_version"),
        "restored": {
            "saved_sources": restored_sources,
            "favorites": restored_favorites,
            "cached_avatars": restored_avatars,
            "source_collections": restored_collections,
            "scan_cache_entries": restored_cache,
            "preferences": restored_prefs,
            "domain_headers": restored_headers,
            "scan_history": restored_history,
            **sc_restored,
        },
    }
