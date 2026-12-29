"""Thread-local SQLite connection factory + versioned migration runner.

Each calling thread gets its own connection (WAL mode, busy_timeout=5000).
`connection()` is the public API for new code.
`run_migrations()` applies registered migrations in version order (idempotent).
`app.py` re-exports `DB` and `LOCK` for backward compatibility with tests.

Concurrency model (conn-per-thread vs. the legacy global DB + LOCK):
- WAL mode allows concurrent readers alongside one writer.
- `busy_timeout=5000` retries automatically on SQLITE_BUSY (up to 5 s).
- The legacy `app.LOCK` + `app.DB` pair is preserved until Phase 4.
"""
from contextlib import closing, contextmanager
import os
import threading
import time as _time

from backend.db.repos.schema import open_db_connection as _open_db_connection

# Module-level name so tests can patch it: patch.object(backend.db, 'DB_PATH', ...)
# Mirrors app.py's own DB_PATH default — read directly from the env instead of
# `import app`, which deadlocks: when app.py runs as __main__ (the container's
# actual entrypoint, `python /app/app.py`), 'app' isn't yet in sys.modules under
# that name, so `import app` here re-executes app.py from scratch mid-import,
# looping back into this same module before it has finished defining `bp`.
DB_PATH = os.environ.get("DB_PATH", "/data/gpu.db")

# Upper bound for a repo query whose window is still open ("until now").
NO_END = 1 << 62

_local = threading.local()


def connection():
    """Return this thread's SQLite connection, creating it on first call."""
    if not getattr(_local, 'conn', None):
        _local.conn = _open_db_connection(DB_PATH)
    return _local.conn


# Restore replaces the database file and removes WAL sidecars. Drain readers
# before that operation, without serializing readers with one another.
_readers = threading.Condition()
_active = 0
_restoring = False


@contextmanager
def pause_readers():
    global _restoring
    with _readers:
        _restoring = True
        try:
            _readers.wait_for(lambda: _active == 0)
            yield
        finally:
            _restoring = False
            _readers.notify_all()


@contextmanager
def read_snapshot(app):
    """Read one consistent set of aggregates without holding the writer lock."""
    global _active
    if app.DB_EPHEMERAL or app.DB_PATH in ("", ":memory:"):
        # A second connection would see an entirely different database.
        with app.LOCK:
            yield app.DB
        return

    with _readers:
        _readers.wait_for(lambda: not _restoring)
        _active += 1
    # Keep any existing caller transaction separate. Close our handle before
    # allowing restore to replace the file, even on a reused worker thread.
    previous = getattr(_local, 'conn', None)
    _local.conn = None
    try:
        with closing(connection()) as conn:
            conn.execute("BEGIN")
            yield conn
    finally:
        _local.conn = previous
        with _readers:
            _active -= 1
            if not _active:
                _readers.notify_all()


# ── Migration runner ──────────────────────────────────────────────────────────

_MIGRATIONS: dict[str, str] = {}  # version -> SQL string


def register_migration(version: str, sql: str) -> None:
    """Register a migration by version string (e.g. '0002')."""
    _MIGRATIONS[version] = sql


def run_migrations(conn) -> None:
    """Apply any pending migrations in version order. Idempotent."""
    conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
        version TEXT PRIMARY KEY,
        applied_at INTEGER NOT NULL
    )""")
    conn.commit()
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
    for version in sorted(_MIGRATIONS):
        if version in applied:
            continue
        conn.executescript(_MIGRATIONS[version])
        conn.execute(
            "INSERT INTO schema_migrations(version,applied_at) VALUES(?,?)",
            (version, int(_time.time()))
        )
        conn.commit()
