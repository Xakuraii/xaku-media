"""SQLite schema definitions, table creation, and migration runner for XakuMedia."""

import sqlite3

from ..core.logging import get_logger
from ..exceptions.base import DatabaseError

logger = get_logger("db.schema")

CURRENT_SCHEMA_VERSION = 12

MIGRATION_V1 = """
-- Schema version tracking
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Persistent Scan History records
CREATE TABLE IF NOT EXISTS scan_history (
    id TEXT PRIMARY KEY,
    raw_url TEXT NOT NULL,
    normalized_url TEXT NOT NULL,
    category TEXT NOT NULL,
    platform TEXT,
    domain TEXT,
    title_hint TEXT,
    author_hint TEXT,
    item_count INTEGER NOT NULL DEFAULT 1,
    is_supported INTEGER NOT NULL DEFAULT 1,
    scanned_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_scan_history_scanned_at ON scan_history(scanned_at DESC);
CREATE INDEX IF NOT EXISTS idx_scan_history_domain ON scan_history(domain);

-- Discovered and Saved Media Items
CREATE TABLE IF NOT EXISTS media_items (
    id TEXT PRIMARY KEY,
    source_url TEXT NOT NULL,
    media_type TEXT NOT NULL,
    title TEXT,
    author TEXT NOT NULL DEFAULT 'media',
    thumbnail_url TEXT,
    original_url TEXT NOT NULL,
    duration_seconds REAL,
    width INTEGER,
    height INTEGER,
    filesize_bytes INTEGER,
    available_formats_json TEXT NOT NULL DEFAULT '[]',
    metadata_extra_json TEXT NOT NULL DEFAULT '{}',
    is_saved INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_media_items_source_url ON media_items(source_url);
CREATE INDEX IF NOT EXISTS idx_media_items_created_at ON media_items(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_media_items_media_type ON media_items(media_type);
CREATE INDEX IF NOT EXISTS idx_media_items_is_saved ON media_items(is_saved);

-- Relational junction between scan events and discovered items
CREATE TABLE IF NOT EXISTS scan_history_items (
    scan_id TEXT NOT NULL,
    media_id TEXT NOT NULL,
    item_order INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (scan_id, media_id),
    FOREIGN KEY (scan_id) REFERENCES scan_history(id) ON DELETE CASCADE,
    FOREIGN KEY (media_id) REFERENCES media_items(id) ON DELETE CASCADE
);

-- Persistent Download Tasks Queue
CREATE TABLE IF NOT EXISTS download_tasks (
    id TEXT PRIMARY KEY,
    media_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    selected_format_json TEXT,
    destination_path TEXT,
    temp_path TEXT,
    bytes_downloaded INTEGER NOT NULL DEFAULT 0,
    total_bytes INTEGER,
    progress_percent REAL NOT NULL DEFAULT 0.0,
    error_message TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    FOREIGN KEY (media_id) REFERENCES media_items(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_download_tasks_status ON download_tasks(status);
CREATE INDEX IF NOT EXISTS idx_download_tasks_created_at ON download_tasks(created_at DESC);

-- Key-Value Application Preferences
CREATE TABLE IF NOT EXISTS app_preferences (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

MIGRATION_V2 = """
-- Session Cookie Profiles
CREATE TABLE IF NOT EXISTS cookie_profiles (
    id TEXT PRIMARY KEY,
    domain TEXT NOT NULL,
    browser_source TEXT,
    cookie_file_path TEXT NOT NULL,
    cookie_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_cookie_profiles_domain ON cookie_profiles(domain);

-- Domain Custom Request Headers
CREATE TABLE IF NOT EXISTS domain_headers (
    domain TEXT PRIMARY KEY,
    headers_json TEXT NOT NULL DEFAULT '{}',
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

MIGRATION_V3 = """
-- Saved Media Sources (Channels, Galleries, Artist Profiles)
CREATE TABLE IF NOT EXISTS saved_sources (
    id TEXT PRIMARY KEY,
    url TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    platform TEXT,
    category TEXT,
    author TEXT,
    thumbnail_url TEXT,
    tags_json TEXT NOT NULL DEFAULT '[]',
    last_scanned_at TIMESTAMP,
    last_item_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_saved_sources_url ON saved_sources(url);
CREATE INDEX IF NOT EXISTS idx_saved_sources_platform ON saved_sources(platform);
CREATE INDEX IF NOT EXISTS idx_saved_sources_last_scanned ON saved_sources(last_scanned_at DESC);
"""

MIGRATION_V4 = """
-- Performance & Reliability Indexes for Large Media Batches (Milestone 21)
CREATE INDEX IF NOT EXISTS idx_scan_history_items_media_id ON scan_history_items(media_id);
CREATE INDEX IF NOT EXISTS idx_download_tasks_media_id ON download_tasks(media_id);
CREATE INDEX IF NOT EXISTS idx_media_items_author ON media_items(author);
CREATE INDEX IF NOT EXISTS idx_download_tasks_updated_at ON download_tasks(updated_at DESC);
"""

# V5 makes scans first-class jobs with posts/albums and stable provider identity.
MIGRATION_V5_TABLES = """
-- A post (or album) groups the attachments discovered under one source entry.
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

CREATE INDEX IF NOT EXISTS idx_posts_provider ON posts(provider);
CREATE INDEX IF NOT EXISTS idx_posts_source_url ON posts(source_url);
CREATE INDEX IF NOT EXISTS idx_posts_updated_at ON posts(updated_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_posts_provider_post_id
    ON posts(provider, provider_post_id)
    WHERE provider_post_id IS NOT NULL;

-- Junction between a scan event and the posts it discovered.
CREATE TABLE IF NOT EXISTS scan_history_posts (
    scan_id TEXT NOT NULL,
    post_id TEXT NOT NULL,
    item_order INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (scan_id, post_id),
    FOREIGN KEY (scan_id) REFERENCES scan_history(id) ON DELETE CASCADE,
    FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_scan_history_posts_post_id
    ON scan_history_posts(post_id);

-- One provider asset maps to one media row, so rescans stay idempotent.
CREATE UNIQUE INDEX IF NOT EXISTS idx_media_items_provider_media
    ON media_items(provider, provider_media_id)
    WHERE provider_media_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_media_items_post_id ON media_items(post_id);
"""

# (table, column, declaration) triples applied only when the column is missing.
MIGRATION_V5_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("scan_history", "status", "TEXT NOT NULL DEFAULT 'completed'"),
    ("scan_history", "provider", "TEXT"),
    ("scan_history", "posts_count", "INTEGER NOT NULL DEFAULT 0"),
    ("scan_history", "images_count", "INTEGER NOT NULL DEFAULT 0"),
    ("scan_history", "videos_count", "INTEGER NOT NULL DEFAULT 0"),
    ("scan_history", "pages_fetched", "INTEGER NOT NULL DEFAULT 0"),
    ("scan_history", "stop_reason", "TEXT"),
    ("scan_history", "completed_at", "TIMESTAMP"),
    ("media_items", "provider", "TEXT"),
    ("media_items", "provider_media_id", "TEXT"),
    ("media_items", "post_id", "TEXT"),
    ("media_items", "post_url", "TEXT"),
    ("media_items", "attachment_index", "INTEGER NOT NULL DEFAULT 0"),
    ("media_items", "mime_type", "TEXT"),
    ("media_items", "extension", "TEXT"),
    ("media_items", "is_thumbnail", "INTEGER NOT NULL DEFAULT 0"),
)

MIGRATION_V11 = """
-- Smart Collections (SC-02): Unified cross-platform deduplicated archives
CREATE TABLE IF NOT EXISTS smart_collections (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    normalized_name TEXT UNIQUE NOT NULL,
    folder_name TEXT UNIQUE NOT NULL,
    category TEXT,
    storage_mode TEXT NOT NULL DEFAULT 'hardlink',
    image_counter INTEGER NOT NULL DEFAULT 0,
    video_counter INTEGER NOT NULL DEFAULT 0,
    manifest_revision INTEGER NOT NULL DEFAULT 1,
    last_scan_at TIMESTAMP,
    last_scan_status TEXT,
    recovered_bytes_actual INTEGER NOT NULL DEFAULT 0,
    excluded_duplicate_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS smart_collection_categories (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    normalized_name TEXT UNIQUE NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS smart_collection_sources (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT 'Others',
    source_name TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    added_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(collection_id, relative_path),
    FOREIGN KEY (collection_id) REFERENCES smart_collections(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sc_sources_collection
    ON smart_collection_sources(collection_id);

CREATE TABLE IF NOT EXISTS smart_media_assets (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL,
    source_id TEXT,
    origin TEXT NOT NULL DEFAULT 'source',
    platform TEXT NOT NULL DEFAULT 'Others',
    relative_path TEXT NOT NULL,
    filename TEXT NOT NULL,
    media_type TEXT NOT NULL,
    extension TEXT NOT NULL DEFAULT '',
    file_size INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    file_inode INTEGER NOT NULL DEFAULT 0,
    width INTEGER,
    height INTEGER,
    duration_seconds REAL,
    fps REAL,
    bitrate_bps INTEGER,
    has_audio INTEGER NOT NULL DEFAULT 0,
    video_codec TEXT,
    audio_codec TEXT,
    sharpness_score REAL,
    analysis_status TEXT NOT NULL DEFAULT 'pending',
    analysis_error TEXT,
    last_analyzed_at TIMESTAMP,
    is_missing INTEGER NOT NULL DEFAULT 0,
    UNIQUE(collection_id, origin, relative_path),
    FOREIGN KEY (collection_id) REFERENCES smart_collections(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sc_assets_col_status
    ON smart_media_assets(collection_id, analysis_status);
CREATE INDEX IF NOT EXISTS idx_sc_assets_col_origin
    ON smart_media_assets(collection_id, origin);
CREATE INDEX IF NOT EXISTS idx_sc_assets_size
    ON smart_media_assets(collection_id, file_size);

CREATE TABLE IF NOT EXISTS smart_media_fingerprints (
    asset_id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL,
    algo_version INTEGER NOT NULL DEFAULT 1,
    schema_version INTEGER NOT NULL DEFAULT 1,
    exact_blake3 TEXT NOT NULL DEFAULT '',
    decoded_pixel_blake3 TEXT,
    phash_64 TEXT,
    dhash_64 TEXT,
    pdq_256 TEXT,
    region_hashes_json TEXT NOT NULL DEFAULT '[]',
    color_hist_json TEXT NOT NULL DEFAULT '[]',
    video_frames_json TEXT NOT NULL DEFAULT '[]',
    audio_fp TEXT,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (asset_id) REFERENCES smart_media_assets(id) ON DELETE CASCADE,
    FOREIGN KEY (collection_id) REFERENCES smart_collections(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sc_fp_col_blake3
    ON smart_media_fingerprints(collection_id, exact_blake3);
CREATE INDEX IF NOT EXISTS idx_sc_fp_col_phash
    ON smart_media_fingerprints(collection_id, phash_64);
CREATE INDEX IF NOT EXISTS idx_sc_fp_col_pdq
    ON smart_media_fingerprints(collection_id, pdq_256);

CREATE TABLE IF NOT EXISTS smart_collection_items (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    source_relative_path TEXT NOT NULL,
    source_platform TEXT NOT NULL DEFAULT 'Others',
    collection_relative_path TEXT NOT NULL,
    media_type TEXT NOT NULL,
    filename TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    storage_mode_used TEXT NOT NULL DEFAULT 'hardlink',
    exact_blake3 TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'approved',
    imported_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(collection_id, collection_relative_path),
    FOREIGN KEY (collection_id) REFERENCES smart_collections(id) ON DELETE CASCADE,
    FOREIGN KEY (asset_id) REFERENCES smart_media_assets(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sc_items_col_status
    ON smart_collection_items(collection_id, status);
CREATE INDEX IF NOT EXISTS idx_sc_items_col_type
    ON smart_collection_items(collection_id, media_type);

CREATE TABLE IF NOT EXISTS smart_duplicate_groups (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL,
    scan_id TEXT,
    media_type TEXT NOT NULL,
    match_kind TEXT NOT NULL DEFAULT 'visual',
    status TEXT NOT NULL DEFAULT 'pending',
    recommended_asset_id TEXT,
    recommendation_reason TEXT,
    confidence REAL NOT NULL DEFAULT 0.0,
    summary_reason TEXT,
    selected_keeper_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (collection_id) REFERENCES smart_collections(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sc_groups_col_status
    ON smart_duplicate_groups(collection_id, status);

CREATE TABLE IF NOT EXISTS smart_duplicate_group_members (
    group_id TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    is_existing_collection INTEGER NOT NULL DEFAULT 0,
    similarity_score REAL NOT NULL DEFAULT 0.0,
    match_kind TEXT NOT NULL DEFAULT 'visual',
    match_reason TEXT,
    overlap_seconds REAL,
    overlap_coverage REAL,
    quality_score REAL NOT NULL DEFAULT 0.0,
    quality_notes TEXT,
    decision TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY (group_id, asset_id),
    FOREIGN KEY (group_id) REFERENCES smart_duplicate_groups(id) ON DELETE CASCADE,
    FOREIGN KEY (asset_id) REFERENCES smart_media_assets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS smart_review_decisions (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL,
    pair_key TEXT NOT NULL,
    asset_a_key TEXT NOT NULL,
    asset_b_key TEXT NOT NULL,
    decision_type TEXT NOT NULL,
    kept_keys_json TEXT NOT NULL DEFAULT '[]',
    excluded_keys_json TEXT NOT NULL DEFAULT '[]',
    decided_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(collection_id, pair_key),
    FOREIGN KEY (collection_id) REFERENCES smart_collections(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sc_decisions_col
    ON smart_review_decisions(collection_id, decision_type);

CREATE TABLE IF NOT EXISTS smart_scan_sessions (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL,
    scan_type TEXT NOT NULL DEFAULT 'incremental',
    status TEXT NOT NULL DEFAULT 'queued',
    phase TEXT NOT NULL DEFAULT 'idle',
    discovered_files INTEGER NOT NULL DEFAULT 0,
    previously_indexed INTEGER NOT NULL DEFAULT 0,
    reused_fingerprints INTEGER NOT NULL DEFAULT 0,
    newly_analyzed INTEGER NOT NULL DEFAULT 0,
    remaining_files INTEGER NOT NULL DEFAULT 0,
    duplicate_candidates INTEGER NOT NULL DEFAULT 0,
    duplicate_groups INTEGER NOT NULL DEFAULT 0,
    unique_auto_imported INTEGER NOT NULL DEFAULT 0,
    failed_files INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    checkpoint_json TEXT NOT NULL DEFAULT '{}',
    started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMP,
    FOREIGN KEY (collection_id) REFERENCES smart_collections(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sc_scans_col_started
    ON smart_scan_sessions(collection_id, started_at DESC);

CREATE TABLE IF NOT EXISTS smart_storage_operations (
    id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL,
    operation_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'completed',
    source_path TEXT,
    dest_path TEXT,
    quarantine_path TEXT,
    logical_bytes INTEGER NOT NULL DEFAULT 0,
    physical_bytes_delta INTEGER NOT NULL DEFAULT 0,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    FOREIGN KEY (collection_id) REFERENCES smart_collections(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sc_storage_ops_col
    ON smart_storage_operations(collection_id, created_at DESC);
"""


def _add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    """Add a column only when the table exists and the column is absent."""
    cursor = conn.cursor()
    cursor.execute(f"PRAGMA table_info({table})")
    existing = {row[1] for row in cursor.fetchall()}
    if existing and column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")



def get_current_version(conn: sqlite3.Connection) -> int:
    """Retrieve the current schema version from the database."""
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
        )
        if not cursor.fetchone():
            return 0
        cursor.execute("SELECT MAX(version) FROM schema_version")
        row = cursor.fetchone()
        return row[0] if (row and row[0] is not None) else 0
    except sqlite3.Error as exc:
        raise DatabaseError(f"Failed to query schema version: {exc}") from exc


def init_schema(conn: sqlite3.Connection) -> None:
    """Initialize or upgrade database tables to the latest schema version."""
    try:
        current_v = get_current_version(conn)
        if current_v < 1:
            logger.info("Applying database migration V1...")
            conn.executescript(MIGRATION_V1)
            conn.execute("INSERT INTO schema_version (version) VALUES (1)")
            conn.commit()
            logger.info("Database migration V1 applied successfully.")

        if current_v < 2:
            logger.info("Applying database migration V2...")
            conn.executescript(MIGRATION_V2)
            conn.execute("INSERT INTO schema_version (version) VALUES (2)")
            conn.commit()
            logger.info("Database migration V2 applied successfully.")

        if current_v < 3:
            logger.info("Applying database migration V3...")
            conn.executescript(MIGRATION_V3)
            conn.execute("INSERT INTO schema_version (version) VALUES (3)")
            conn.commit()
            logger.info("Database migration V3 applied successfully.")

        if current_v < 4:
            logger.info("Applying database migration V4...")
            conn.executescript(MIGRATION_V4)
            conn.execute("INSERT INTO schema_version (version) VALUES (4)")
            conn.commit()
            logger.info("Database migration V4 applied successfully.")

        if current_v < 5:
            logger.info("Applying database migration V5...")
            for table, column, decl in MIGRATION_V5_COLUMNS:
                _add_column_if_missing(conn, table, column, decl)
            conn.executescript(MIGRATION_V5_TABLES)
            conn.execute("INSERT INTO schema_version (version) VALUES (5)")
            conn.commit()
            logger.info("Database migration V5 applied successfully.")

        if current_v < 6:
            logger.info("Applying database migration V6...")
            _add_column_if_missing(
                conn,
                "scan_history",
                "hidden_from_scan_media",
                "INTEGER NOT NULL DEFAULT 0",
            )
            conn.execute("INSERT INTO schema_version (version) VALUES (6)")
            conn.commit()
            logger.info("Database migration V6 applied successfully.")

        if current_v < 7:
            logger.info("Applying database migration V7...")
            _add_column_if_missing(
                conn,
                "saved_sources",
                "is_favorite",
                "INTEGER NOT NULL DEFAULT 0",
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_saved_sources_favorite "
                "ON saved_sources(is_favorite)"
            )
            conn.execute("INSERT INTO schema_version (version) VALUES (7)")
            conn.commit()
            logger.info("Database migration V7 applied successfully.")

        if current_v < 8:
            logger.info("Applying database migration V8...")
            _add_column_if_missing(
                conn,
                "saved_sources",
                "last_favorite_scan_at",
                "TIMESTAMP",
            )
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS favorite_scan_cache (
                    source_key TEXT NOT NULL,
                    provider TEXT NOT NULL DEFAULT '',
                    post_key TEXT NOT NULL,
                    section TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'settled',
                    post_json TEXT,
                    first_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (source_key, post_key)
                );
                CREATE INDEX IF NOT EXISTS idx_fav_cache_source_state
                    ON favorite_scan_cache(source_key, state, updated_at DESC);
                """
            )
            conn.execute("INSERT INTO schema_version (version) VALUES (8)")
            conn.commit()
            logger.info("Database migration V8 applied successfully.")

        if current_v < 9:
            logger.info("Applying database migration V9...")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS source_collections (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    normalized_name TEXT UNIQUE NOT NULL,
                    color TEXT,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS source_collection_items (
                    collection_id TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    position INTEGER NOT NULL DEFAULT 0,
                    added_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (collection_id, source_id),
                    FOREIGN KEY (collection_id) REFERENCES source_collections(id) ON DELETE CASCADE,
                    FOREIGN KEY (source_id) REFERENCES saved_sources(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_source_collection_items_source_id
                    ON source_collection_items(source_id);
                CREATE INDEX IF NOT EXISTS idx_source_collections_updated_at
                    ON source_collections(updated_at DESC);
                """
            )
            conn.execute("INSERT INTO schema_version (version) VALUES (9)")
            conn.commit()
            logger.info("Database migration V9 applied successfully.")

        if current_v < 10:
            logger.info("Applying database migration V10...")
            _add_column_if_missing(
                conn,
                "source_collections",
                "parent_id",
                "TEXT REFERENCES source_collections(id) ON DELETE SET NULL",
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_source_collections_parent_id "
                "ON source_collections(parent_id)"
            )
            conn.execute("INSERT INTO schema_version (version) VALUES (10)")
            conn.commit()
            logger.info("Database migration V10 applied successfully.")

        if current_v < 11:
            logger.info("Applying database migration V11 (Smart Collections)...")
            conn.executescript(MIGRATION_V11)
            conn.execute("INSERT INTO schema_version (version) VALUES (11)")
            conn.commit()
            logger.info("Database migration V11 applied successfully.")

        if current_v < 12:
            logger.info("Applying database migration V12 (Smart Collections Categories)...")
            _add_column_if_missing(conn, "smart_collections", "category", "TEXT")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS smart_collection_categories (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    normalized_name TEXT UNIQUE NOT NULL,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
            conn.execute("INSERT INTO schema_version (version) VALUES (12)")
            conn.commit()
            logger.info("Database migration V12 applied successfully.")

        # Self-healing column checks for pre-existing local databases
        _add_column_if_missing(
            conn,
            "smart_collections",
            "category",
            "TEXT",
        )
        _add_column_if_missing(
            conn,
            "saved_sources",
            "is_favorite",
            "INTEGER NOT NULL DEFAULT 0",
        )
        _add_column_if_missing(
            conn,
            "saved_sources",
            "last_favorite_scan_at",
            "TIMESTAMP",
        )
        _add_column_if_missing(
            conn,
            "source_collections",
            "parent_id",
            "TEXT REFERENCES source_collections(id) ON DELETE SET NULL",
        )
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS favorite_scan_cache (
                source_key TEXT NOT NULL,
                provider TEXT NOT NULL DEFAULT '',
                post_key TEXT NOT NULL,
                section TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL DEFAULT 'settled',
                post_json TEXT,
                first_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (source_key, post_key)
            );
            CREATE INDEX IF NOT EXISTS idx_fav_cache_source_state
                ON favorite_scan_cache(source_key, state, updated_at DESC);
            CREATE TABLE IF NOT EXISTS source_collections (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                normalized_name TEXT UNIQUE NOT NULL,
                color TEXT,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS source_collection_items (
                collection_id TEXT NOT NULL,
                source_id TEXT NOT NULL,
                position INTEGER NOT NULL DEFAULT 0,
                added_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (collection_id, source_id),
                FOREIGN KEY (collection_id) REFERENCES source_collections(id) ON DELETE CASCADE,
                FOREIGN KEY (source_id) REFERENCES saved_sources(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_source_collection_items_source_id
                ON source_collection_items(source_id);
            CREATE INDEX IF NOT EXISTS idx_source_collections_updated_at
                ON source_collections(updated_at DESC);
            """
            + MIGRATION_V11
        )
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(scan_history_items)")
        cols = {row[1] for row in cursor.fetchall()}
        if cols and "item_order" not in cols:
            logger.info("Upgrading scan_history_items: adding item_order column...")
            conn.execute(
                "ALTER TABLE scan_history_items ADD COLUMN item_order INTEGER NOT NULL DEFAULT 0"
            )
            conn.commit()

        cursor.execute("PRAGMA table_info(download_tasks)")
        dt_cols = {row[1] for row in cursor.fetchall()}
        if dt_cols and "retry_count" not in dt_cols:
            logger.info("Upgrading download_tasks: adding retry_count column...")
            conn.execute(
                "ALTER TABLE download_tasks ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0"
            )
            conn.commit()
    except sqlite3.Error as exc:
        conn.rollback()
        logger.error(f"Failed to initialize database schema: {exc}", exc_info=True)
        raise DatabaseError(f"Database schema initialization failed: {exc}") from exc
