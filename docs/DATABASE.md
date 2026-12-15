# XakuMedia — Local SQLite Database Architecture

This document provides a comprehensive technical reference for the local-first SQLite persistence layer in XakuMedia.

---

## 1. Overview & Principles

XakuMedia stores all application metadata, scan histories, media library items, download task states, user preferences, session credentials, and saved sources locally using **SQLite 3**.

### Core Storage Principles
1. **Local-First & Offline:** No external database servers or cloud sync required.
2. **ACID Transactions:** Thread-safe operations with atomic multi-row batch mutations.
3. **WAL (Write-Ahead Logging) Mode:** Maximizes concurrent read/write throughput without table locking.
4. **Referential Integrity:** Foreign keys are explicitly enabled (`PRAGMA foreign_keys = ON;`) on every connection.
5. **Schema Versioning & Migrations:** Forward-migrating schema engine tracked via the `schema_version` user pragma (`PRAGMA user_version`).

---

## 2. Entity-Relationship Diagram (ERD)

```mermaid
erDiagram
    media_items ||--o{ scan_history_items : "contained in"
    scan_history ||--|{ scan_history_items : "has"
    media_items ||--o{ download_tasks : "downloaded via"
    saved_sources ||--o{ scan_history : "generates"
    cookie_profiles ||--o{ domain_headers : "associated with domain"

    media_items {
        TEXT id PK
        TEXT url
        TEXT title
        TEXT author
        TEXT source_url
        TEXT category
        TEXT format_type
        TEXT formats_json
        TEXT thumbnail_url
        REAL duration_seconds
        TEXT description
        INTEGER is_saved
        TEXT created_at
        TEXT updated_at
    }

    scan_history {
        TEXT id PK
        TEXT url
        TEXT normalized_url
        TEXT category
        INTEGER item_count
        TEXT scanned_at
    }

    scan_history_items {
        TEXT scan_id PK, FK
        TEXT media_id PK, FK
        INTEGER position
    }

    download_tasks {
        TEXT id PK
        TEXT media_id FK
        TEXT destination_path
        TEXT temp_path
        TEXT status
        INTEGER bytes_downloaded
        INTEGER total_bytes
        REAL progress_percent
        TEXT error_message
        TEXT selected_format_json
        TEXT media_item_json
        TEXT created_at
        TEXT updated_at
    }

    app_preferences {
        TEXT key PK
        TEXT value_json
        TEXT updated_at
    }

    cookie_profiles {
        TEXT id PK
        TEXT domain
        TEXT browser_source
        TEXT cookie_file_path
        INTEGER cookie_count
        TEXT created_at
        TEXT updated_at
    }

    domain_headers {
        TEXT domain PK
        TEXT headers_json
        TEXT updated_at
    }

    saved_sources {
        TEXT id PK
        TEXT url
        TEXT title
        TEXT platform
        TEXT category
        INTEGER total_discovered
        TEXT last_scanned_at
        TEXT created_at
        TEXT custom_tag
    }
```

---

## 3. Schema Migrations History

| Version | Migration Script | Key Additions | Milestone |
| :--- | :--- | :--- | :--- |
| **V1** | `INIT_SCHEMA_V1` | `media_items`, `scan_history`, `scan_history_items`, `download_tasks`, `app_preferences` | Milestone 9 |
| **V2** | `MIGRATION_V2` | `cookie_profiles`, `domain_headers`, domain index | Milestone 17 |
| **V3** | `MIGRATION_V3` | `saved_sources`, multi-column indexes (`url`, `platform`, `last_scanned_at`) | Milestone 18 |
| **V4** | `MIGRATION_V4` | High-performance covering indexes (`idx_scan_history_items_media_id`, `idx_download_tasks_media_id`, `idx_media_items_author`, `idx_download_tasks_updated_at`) | Milestone 21 |
| **V5** | `MIGRATION_V5_TABLES` + column helper | `posts`, `scan_history_posts`, scan status/count/stop-reason columns, media provider/post/attachment columns, partial unique index on `(provider, provider_media_id)` | Milestone 29 |

### Active Schema Version
`CURRENT_SCHEMA_VERSION = 5`

---

## 4. Table Definitions & Indexes

### 4.1 `media_items`
Stores normalized metadata for all discovered images, videos, and gallery assets.
```sql
CREATE TABLE IF NOT EXISTS media_items (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    title TEXT,
    author TEXT,
    source_url TEXT,
    category TEXT NOT NULL,
    format_type TEXT NOT NULL,
    formats_json TEXT,
    thumbnail_url TEXT,
    duration_seconds REAL,
    description TEXT,
    is_saved INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_media_items_category ON media_items(category);
CREATE INDEX IF NOT EXISTS idx_media_items_is_saved ON media_items(is_saved);
CREATE INDEX IF NOT EXISTS idx_media_items_created_at ON media_items(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_media_items_author ON media_items(author);
```

### 4.2 `scan_history` & `scan_history_items`
Tracks past URL scans and associates discovered items preserving their source position.
```sql
CREATE TABLE IF NOT EXISTS scan_history (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    normalized_url TEXT NOT NULL,
    category TEXT NOT NULL,
    item_count INTEGER NOT NULL DEFAULT 0,
    scanned_at TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scan_history_url ON scan_history(url);
CREATE INDEX IF NOT EXISTS idx_scan_history_scanned_at ON scan_history(scanned_at DESC);

CREATE TABLE IF NOT EXISTS scan_history_items (
    scan_id TEXT NOT NULL,
    media_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    PRIMARY KEY (scan_id, media_id),
    FOREIGN KEY (scan_id) REFERENCES scan_history(id) ON DELETE CASCADE,
    FOREIGN KEY (media_id) REFERENCES media_items(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_scan_history_items_scan ON scan_history_items(scan_id, position);
CREATE INDEX IF NOT EXISTS idx_scan_history_items_media_id ON scan_history_items(media_id);
```

### 4.2.1 `posts` & `scan_history_posts` (V5)
Groups the attachments discovered under one provider post/album. Post IDs are deterministic UUIDs, so rescans update the same row instead of duplicating it.
```sql
CREATE TABLE IF NOT EXISTS posts (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    provider_post_id TEXT,
    source_url TEXT NOT NULL,
    post_url TEXT,
    author TEXT NOT NULL DEFAULT 'media',
    title TEXT,
    post_type TEXT NOT NULL DEFAULT 'unknown',
    created_at TIMESTAMP,
    metadata_extra_json TEXT NOT NULL DEFAULT '{}',
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_posts_provider_post_id
    ON posts(provider, provider_post_id) WHERE provider_post_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS scan_history_posts (
    scan_id TEXT NOT NULL,
    post_id TEXT NOT NULL,
    item_order INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (scan_id, post_id),
    FOREIGN KEY (scan_id) REFERENCES scan_history(id) ON DELETE CASCADE,
    FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE
);
```
Existing `media_items` rows gain `provider`, `provider_media_id`, `post_id`, `post_url`, `attachment_index`, `mime_type`, `extension`, and `is_thumbnail`. The partial unique index `idx_media_items_provider_media` enforces one row per provider asset without affecting legacy rows whose provider is `NULL`.

Because providers may generate fresh row ids for the same asset on every scan, writes are **identity-aware**:
`MediaRepository._canonical_media_id()` resolves `(provider, provider_media_id)` to the stored row id before
inserting, and `save_media_items`, `save_scan_post`, and `save_download_tasks` all reuse that id. This keeps
rescans and repeat downloads on a single row instead of colliding with the unique index or the
`download_tasks.media_id` foreign key.


### 4.3 `download_tasks`
Tracks individual download jobs, progression, file destinations, and formats.
```sql
CREATE TABLE IF NOT EXISTS download_tasks (
    id TEXT PRIMARY KEY,
    media_id TEXT NOT NULL,
    destination_path TEXT,
    temp_path TEXT,
    status TEXT NOT NULL,
    bytes_downloaded INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER,
    progress_percent REAL NOT NULL DEFAULT 0.0,
    error_message TEXT,
    selected_format_json TEXT,
    media_item_json TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL,
    FOREIGN KEY (media_id) REFERENCES media_items(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_download_tasks_status ON download_tasks(status);
CREATE INDEX IF NOT EXISTS idx_download_tasks_media_id ON download_tasks(media_id);
CREATE INDEX IF NOT EXISTS idx_download_tasks_updated_at ON download_tasks(updated_at DESC);
```

### 4.4 `app_preferences`
Key-value store for application configuration and user options.
```sql
CREATE TABLE IF NOT EXISTS app_preferences (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TIMESTAMP NOT NULL
);
```

### 4.5 `cookie_profiles` & `domain_headers`
Stores imported Netscape cookies and custom HTTP request headers per domain.
```sql
CREATE TABLE IF NOT EXISTS cookie_profiles (
    id TEXT PRIMARY KEY,
    domain TEXT NOT NULL,
    browser_source TEXT,
    cookie_file_path TEXT NOT NULL,
    cookie_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cookie_profiles_domain ON cookie_profiles(domain);

CREATE TABLE IF NOT EXISTS domain_headers (
    domain TEXT PRIMARY KEY,
    headers_json TEXT NOT NULL,
    updated_at TIMESTAMP NOT NULL
);
```

### 4.6 `saved_sources` & `favorite_scan_cache` (Migrations V3–V8)
Stores bookmarked creators/feeds (with deterministic cross-device IDs `stable_id("source", ...)`, `is_favorite`, and `last_favorite_scan_at`) plus `favorite_scan_cache` keyed by `(source_key, post_key)` tracking `'settled'` (downloaded/skipped) and `'pending'` items across scans for fast `Only New` and Favorite rescans.

### 4.7 Smart Collections Tables (Migration V11 — Schema Version `11`)
Added 10 normalized tables with cascade foreign keys and covering indexes:
- `smart_collections`: ID, display name, sanitized folder name under `Collections/`, `storage_mode` (`hardlink` / `copy` / `move`), independent `image_counter` / `video_counter`, `manifest_revision`, `recovered_bytes_actual`, `excluded_duplicate_bytes`.
- `smart_collection_sources`: linked Download Library relative paths (`active` / `missing`), preventing recursive linking of `Collections/`.
- `smart_media_assets`: indexed files with relative paths, size, `mtime_ns`, dimensions, video stream telemetry, `sharpness_score`, and `analysis_status` (`pending` / `ok` / `failed`).
- `smart_media_fingerprints`: persistent `algo_version`, `exact_blake3`, `decoded_pixel_blake3`, `phash_64`, `dhash_64`, `pdq_256`, `region_hashes_json`, `color_hist_json`, `video_frames_json`.
- `smart_collection_items`: approved collection destinations, provenance, and `storage_mode_used`.
- `smart_duplicate_groups` & `smart_duplicate_group_members`: unified review albums, `match_kind` (`exact` / `visual` / `partial_overlap`), overlap duration/coverage, advisory quality score, and persisted `selected_keeper_ids_json`.
- `smart_review_decisions`: pair-keyed (`asset_a_key::asset_b_key`) durable resolution decisions (`keep_selected`, `keep_all`, `not_duplicate`, `replace_existing`) so unchanged resolved pairs never re-nag while new candidates matching kept items still surface.
- `smart_scan_sessions` & `smart_storage_operations`: checkpointed scan telemetry and Recycle Bin / Quarantine audit trail (`physical_bytes_delta`, `quarantine_path` for Undo).

Each collection also atomically maintains three portable manifests strictly inside `Collections/<Name>/` (`collection.json`, `fingerprints.json`, `review_history.json`) for cross-device reconstruction without touching `images/`, `videos/`, or existing `xakumedia-library.json` files.

---

## 5. Performance Optimizations & Cross-Device Backup

1. **Atomic Multi-Row `executemany`:**
   - In [repository.py](../backend/src/xakumedia/db/repository.py), methods `save_media_items`, `save_scan_posts`, and `save_download_tasks` batch items in a single disk transaction.
   - Persistence latency for 1,000 records is **under 20ms**.
2. **Covering Indexes for Queries:**
   - Joining `scan_history_items` with `media_items` executes an index seek on `idx_scan_history_items_scan` and resolves item rows via Primary Key in $O(1)$ time.
   - Status filtering on `download_tasks` utilizes `idx_download_tasks_status` and `idx_download_tasks_updated_at` to avoid sequential table scans.
3. **Portable Cross-Device Backup & Restore (`backend/src/xakumedia/db/backup.py` & `smart_collections/backup_sync.py`):**
   - Exports Saved Sources, Favorites, Source Collections, `favorite_scan_cache` (including settled keys from `xakumedia-library.json`), Smart Collections (collections, sources, assets, fingerprints, items, groups, decisions, counters, scan history), portable preferences, non-secret domain headers, and lightweight scan history summaries to JSON (`xakumedia-backup-*.json`).
   - Sets `"includes_media_files": false`, uses relative paths, strictly excludes actual photos/videos, local machine paths (`download_dir`), and browser cookie profiles (`cookie_profiles`), and reconciles on-disk Smart Collection manifests after restore.

---

## 6. Database Maintenance & CLI Tooling

The application provides a dedicated Node.js database utility at `scripts/db-tool.mjs`:

```powershell
# Display table row counts and database file statistics
node scripts/db-tool.mjs stats

# Compact database (VACUUM & PRAGMA optimize)
node scripts/db-tool.mjs compact

# Clear scan history or completed download tasks
node scripts/db-tool.mjs clear-scans
node scripts/db-tool.mjs clear-tasks
```
