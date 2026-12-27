"""backend/db/repos/last_readings.py — the newest reading of every host.

One row per host, overwritten in place, so a restarted hub has something to
show until its collectors have ticked again (#322). History lives in samples /
host_samples; this table never grows past one row per host.
"""
from backend.db import connection


def save_local(conn, at: int, payload: str):
    """Keep the hub's own reading. conn is required — the caller holds app.LOCK."""
    conn.execute(
        "INSERT OR REPLACE INTO last_readings(host,at,json) VALUES('local',?,?)",
        (at, payload)
    )


def save_remote(conn, host: str, ssh_target: str, at: int, payload: str):
    """Keep a remote's reading, but only while `host` is still registered with
    the target that was polled: a poll can land after its host was removed,
    renamed or pointed at another machine. The caller holds app.LOCK."""
    conn.execute(
        "INSERT OR REPLACE INTO last_readings(host,at,json) "
        "SELECT name,?,? FROM hosts WHERE name=? AND ssh_target=? AND name<>'local'",
        (at, payload, host, ssh_target)
    )


def load_all(conn=None) -> list:
    """(host, at, json) for the hub and every host that is still registered."""
    c = conn or connection()
    return c.execute(
        "SELECT host, at, json FROM last_readings "
        "WHERE host='local' OR host IN (SELECT name FROM hosts)"
    ).fetchall()


def rename_host(old: str, new: str, conn):
    """Re-key a reading after a host rename (no commit — caller batches)."""
    conn.execute("UPDATE OR REPLACE last_readings SET host=? WHERE host=?", (new, old))


def delete(host: str, conn):
    """Forget a remote's reading (no commit — caller batches). The hub's own
    row stays: the hub can't be removed."""
    conn.execute("DELETE FROM last_readings WHERE host=? AND host<>'local'", (host,))
