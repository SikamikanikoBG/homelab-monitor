"""Last known readings: what the dashboard shows right after a restart (#322).

The newest reading of the hub and of every remote is kept in the database, at
most once a minute per host. At startup those rows are loaded into `_restored`,
and the display endpoints fall back to them, marked `stale`, until the first
live reading of that host lands.

`_restored` is deliberately separate from LATEST, HEALTH and HOST_DATA. Alerts,
the daily brief, the agent's action checks, /metrics and the public status page
read those three directly, so an old value can never fire, clear or report
anything.
"""
import json
import threading
import time

from backend.db.repos import last_readings as _repo

SAVE_EVERY = 60          # seconds between two saves of the same host
# Not worth keeping: the fast lane's own bookkeeping, which the next start sets.
_LATEST_SKIP = ("fast_interval", "fast_ts")
# HEALTH["update"] is left out: the restart may be the update it announces.
_HEALTH_KEEP = ("docker", "systemd", "processes", "disk_io")

_restored = {}           # host -> {"at": int, "data": {...}}
_saved_at = {}           # host -> time.monotonic() of its last save
_state_lock = threading.Lock()


# ── Saving ───────────────────────────────────────────────────────────────────

def _due(name):
    with _state_lock:
        last = _saved_at.get(name)
        return last is None or time.monotonic() - last >= SAVE_EVERY


def _without_commands(block):
    """A detected training job carries its command line, and command lines can
    hold tokens. Those stay in memory."""
    if not block.get("training"):
        return block
    jobs = [{k: v for k, v in j.items() if k != "cmd"} for j in block["training"]]
    return dict(block, training=jobs)


def _save(name, reading, write):
    """Run `write(conn, json)` under app.LOCK and commit. Never raises: a
    reading that could not be kept must not cost the collector its cycle."""
    import app as _app
    try:
        payload = json.dumps(reading)          # before the lock: it can be a large document
        with _app.LOCK:
            if _app._DB_MAINTENANCE or _app.DB_EPHEMERAL:
                return
            write(_app.DB, payload)
            _app.DB.commit()
        with _state_lock:
            _saved_at[name] = time.monotonic()
    except Exception as e:
        print(f"last reading of {name} not saved:", e, flush=True)


def save_local():
    """Keep the hub's LATEST + HEALTH. Called by the collector after each cycle."""
    import app as _app
    at = _app.LATEST.get("ts")
    if not at or not _app.HEALTH["at"] or not _due("local"):
        return
    latest = {k: v for k, v in dict(_app.LATEST).items() if k not in _LATEST_SKIP}
    health = {k: _app.HEALTH.get(k) for k in _HEALTH_KEEP}
    _save("local", {"latest": _without_commands(latest), "health": health},
          lambda conn, payload: _repo.save_local(conn, at, payload))


def save_remote(host, data):
    """Keep one remote's probe payload. Called after a successful poll."""
    name = host["name"]
    if not _due(name):
        return
    at = int(time.time())
    _save(name, _without_commands(data),
          lambda conn, payload: _repo.save_remote(conn, name, host["ssh_target"], at, payload))


# ── Loading and the host's life cycle ────────────────────────────────────────

def load():
    """Fill `_restored` from the database. Called once at startup."""
    import app as _app
    try:
        with _app.LOCK:
            rows = _repo.load_all(conn=_app.DB)
    except Exception as e:
        print("last readings not loaded:", e, flush=True)
        return
    for name, at, raw in rows:
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict):
            _restored[name] = {"at": at, "data": data}


def forget(name):
    """A remote was removed or now points at another machine."""
    if name == "local":
        return
    _restored.pop(name, None)
    with _state_lock:
        _saved_at.pop(name, None)


def renamed(old, new):
    entry = _restored.pop(old, None)
    if entry:
        _restored[new] = entry
    with _state_lock:
        _saved_at.pop(old, None)


# ── What the display endpoints read ──────────────────────────────────────────

def _local(part):
    return ((_restored.get("local") or {}).get("data") or {}).get(part) or {}


def latest_is_stale():
    """True while the hub's vitals on display are from before the restart."""
    import app as _app
    return not _app.LATEST.get("ts") and bool(_local("latest"))


def health_is_stale():
    """Same for the Docker/systemd state, which is collected a moment later."""
    import app as _app
    return not _app.HEALTH["at"] and bool(_local("health"))


def local_is_stale():
    """Either of the two. Ask before reading the values: a sample landing in
    between then marks a live value stale once, never an old one live."""
    return latest_is_stale() or health_is_stale()


def local_at():
    """When the hub's reading on display was taken."""
    if local_is_stale():
        return _restored["local"]["at"]
    return int(time.time())


def latest():
    """LATEST, or the last known one until the first sample lands."""
    import app as _app
    return {**_app.LATEST, **_local("latest")} if latest_is_stale() else _app.LATEST


def health():
    """HEALTH, or the last known one until the first health scan is through."""
    import app as _app
    if not health_is_stale():
        return _app.HEALTH
    live = {k: v for k, v in dict(_app.HEALTH).items() if v is not None}
    return {**_app.HEALTH, **_local("health"), **live, "at": _restored["local"]["at"]}


def remote_entry(host, live):
    """The HOST_DATA entry to display for a remote (a list_hosts() row). `live` is
    its current entry, or None. The saved reading stands in only while the host is
    still to be read: a host whose poll has failed, or that the poller skips
    because of its last Test, is offline."""
    live = live or {}
    saved = _restored.get(host["name"])
    tested = ((host.get("last_check") or {}).get("summary") or {}).get("overall")
    if "data" in live or live.get("error") or tested not in ("ok", "warn") or not saved:
        return live
    return {**live, "data": saved["data"], "at": saved["at"], "stale": True}
