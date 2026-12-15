"""Thread-safe SQLite connection management and session handling for XakuMedia."""

import atexit
import sqlite3
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from ..core.config import default_config
from ..core.logging import get_logger
from ..exceptions.base import DatabaseError
from .schema import init_schema

logger = get_logger("db.connection")


_wal_initialized_paths: set[str] = set()
_wal_lock = threading.Lock()
_thread_local = threading.local()
_pooled_registry_lock = threading.Lock()
_pooled_connections: list[sqlite3.Connection] = []


def _open_configured_connection(target_path: Path, target_str: str) -> sqlite3.Connection:
    if target_str != ":memory:":
        target_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(
        target_str,
        timeout=15.0,
        check_same_thread=False,
        isolation_level=None,  # Autocommit mode; explicit transactions handled via context
    )
    conn.row_factory = sqlite3.Row

    if target_str != ":memory:":
        resolved_key = str(target_path.resolve())
        needs_wal = False
        with _wal_lock:
            if resolved_key not in _wal_initialized_paths:
                needs_wal = True
        if needs_wal:
            conn.execute("PRAGMA journal_mode = WAL;")
            with _wal_lock:
                _wal_initialized_paths.add(resolved_key)

    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 15000;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


def get_db_connection(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Create a configured SQLite connection with WAL mode and foreign keys enabled."""
    target_path = Path(db_path) if db_path else default_config.database_path
    target_str = str(target_path)
    try:
        return _open_configured_connection(target_path, target_str)
    except sqlite3.Error as exc:
        logger.error(f"Failed to connect to SQLite database at {target_path}: {exc}")
        raise DatabaseError(f"Database connection error: {exc}") from exc


def _thread_pool_map() -> dict[str, sqlite3.Connection]:
    pool: dict[str, sqlite3.Connection] | None = getattr(_thread_local, "connections", None)
    if pool is None:
        pool = {}
        _thread_local.connections = pool
    return pool


def _thread_tx_set() -> set[str]:
    active: set[str] | None = getattr(_thread_local, "in_tx", None)
    if active is None:
        active = set()
        _thread_local.in_tx = active
    return active


def _acquire_pooled_connection(
    db_path: Path | str | None = None,
) -> tuple[sqlite3.Connection, bool, str]:
    """Return ``(conn, should_close_on_exit, cache_key)`` reusing per-thread WAL connections."""
    target_path = Path(db_path) if db_path else default_config.database_path
    target_str = str(target_path)
    if target_str == ":memory:":
        return get_db_connection(db_path), True, ":memory:"

    resolved_key = str(target_path.resolve())
    pool = _thread_pool_map()
    conn = pool.get(resolved_key)
    if conn is not None:
        return conn, False, resolved_key

    conn = get_db_connection(target_path)
    pool[resolved_key] = conn
    with _pooled_registry_lock:
        _pooled_connections.append(conn)
    return conn, False, resolved_key


def _evict_pooled_connection(resolved_key: str) -> None:
    pool = _thread_pool_map()
    conn = pool.pop(resolved_key, None)
    if conn is not None:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def close_cached_connections() -> None:
    """Close all thread-pooled SQLite connections held by this process."""
    with _pooled_registry_lock:
        conns = list(_pooled_connections)
        _pooled_connections.clear()
    for conn in conns:
        try:
            conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
        except sqlite3.Error:
            pass
        try:
            conn.close()
        except sqlite3.Error:
            pass
    pool: dict[str, sqlite3.Connection] | None = getattr(_thread_local, "connections", None)
    if pool is not None:
        pool.clear()


atexit.register(close_cached_connections)


@contextmanager
def get_db_read_session(
    db_path: Path | str | None = None,
) -> Generator[sqlite3.Connection, None, None]:
    """Context manager providing a read-only SQLite connection without acquiring a write lock."""
    conn, should_close, key = _acquire_pooled_connection(db_path)
    try:
        yield conn
    except sqlite3.ProgrammingError:
        if not should_close:
            _evict_pooled_connection(key)
        raise
    finally:
        if should_close:
            conn.close()


@contextmanager
def get_db_session(
    db_path: Path | str | None = None,
) -> Generator[sqlite3.Connection, None, None]:
    """Context manager providing an active connection with transaction control."""
    conn, should_close, key = _acquire_pooled_connection(db_path)
    tx_set = _thread_tx_set()
    nested = not should_close and key in tx_set
    savepoint_name = f"xaku_sp_{id(conn)}_{len(tx_set)}"

    if nested:
        try:
            conn.execute(f"SAVEPOINT {savepoint_name};")
            yield conn
            conn.execute(f"RELEASE SAVEPOINT {savepoint_name};")
            return
        except Exception as exc:
            try:
                conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint_name};")
                conn.execute(f"RELEASE SAVEPOINT {savepoint_name};")
            except sqlite3.Error:
                pass
            logger.error(f"Nested transaction failed, rolled back savepoint: {exc}")
            raise

    if not should_close:
        tx_set.add(key)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        yield conn
        conn.execute("COMMIT;")
    except Exception as exc:
        try:
            conn.execute("ROLLBACK;")
        except sqlite3.Error:
            if not should_close:
                _evict_pooled_connection(key)
        logger.error(f"Transaction failed, rolled back: {exc}")
        raise
    finally:
        if not should_close:
            tx_set.discard(key)
        else:
            conn.close()


def ensure_database_initialized(db_path: Path | str | None = None) -> None:
    """Ensure the database exists and has all current schema migrations applied."""
    conn = get_db_connection(db_path)
    try:
        init_schema(conn)
        try:
            conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
        except sqlite3.Error:
            pass
    finally:
        conn.close()
