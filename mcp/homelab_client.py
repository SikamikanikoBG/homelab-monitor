"""Pure-stdlib client + response shaping for the HomeLab Monitor MCP server.

This module deliberately has **no dependency on the `mcp` SDK** (or any third-party
package). It only knows how to:

  1. call the monitor's existing read-only HTTP endpoints, and
  2. trim/relabel their payloads into compact, LLM-friendly shapes.

Keeping it SDK-free means the substance — the endpoint wrapping and trimming — can
be imported and unit-tested on any Python 3.8+ (the `mcp` SDK needs 3.10+ and only
runs inside the shipped 3.12 image). `server.py` is the thin layer that turns each
function here into an MCP tool/resource.

Everything is **read-only**. There is intentionally no function that mutates the
fleet — see issue #70's guardrails.
"""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = "http://localhost:9800"


def base_url():
    """Monitor base URL, e.g. http://ardi:9800. Trailing slash trimmed."""
    return (os.environ.get("HOMELAB_MONITOR_URL") or DEFAULT_URL).rstrip("/")


def _timeout():
    try:
        return float(os.environ.get("HOMELAB_HTTP_TIMEOUT", "10"))
    except ValueError:
        return 10.0


class MonitorError(RuntimeError):
    """Raised when the monitor can't be reached or returns a non-2xx / bad body.

    Carries a short, human-readable message so the agent gets an actionable error
    (wrong URL, monitor down, unknown host) instead of a raw stack trace.
    """


# In-process transport (#354): the dashboard's own AI agent calls these same
# functions without a network hop by installing a callable here that takes a
# path and returns (status, body_text). Unset (the MCP server, any script) =
# plain urllib, exactly as before.
_transport = None


def set_transport(fn):
    global _transport
    _transport = fn


def _auth_headers():
    """A bearer token when one is configured: HOMELAB_API_TOKEN (a read key an
    external MCP client sets once the dashboard has a login) or the per-container
    HLM_INTERNAL_TOKEN that launch.py hands the built-in MCP server."""
    tok = os.environ.get("HOMELAB_API_TOKEN") or os.environ.get("HLM_INTERNAL_TOKEN")
    return {"Authorization": "Bearer " + tok} if tok else {}


def _via_transport(path):
    status, raw = _transport(path)
    if status >= 400:
        raise MonitorError("monitor returned HTTP %s for %s" % (status, path))
    return raw


def _get(path):
    """GET a JSON endpoint and return the decoded object."""
    if _transport is not None:
        raw = _via_transport(path)
        try:
            return json.loads(raw)
        except ValueError:
            raise MonitorError("monitor returned a non-JSON body for %s" % path)
    url = base_url() + path
    req = urllib.request.Request(url, headers=dict({"Accept": "application/json",
                                                    "User-Agent": "homelab-monitor-mcp"}, **_auth_headers()))
    try:
        with urllib.request.urlopen(req, timeout=_timeout()) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise MonitorError("monitor needs a login (HTTP 401) — set HOMELAB_API_TOKEN to a read key "
                               "from Settings → Integrations → API keys (see website/mcp.md)")
        raise MonitorError("monitor returned HTTP %s for %s" % (e.code, path))
    except urllib.error.URLError as e:
        raise MonitorError("cannot reach monitor at %s (%s)" % (base_url(), e.reason))
    except OSError as e:
        raise MonitorError("cannot reach monitor at %s (%s)" % (base_url(), e))
    try:
        return json.loads(raw)
    except ValueError:
        raise MonitorError("monitor returned a non-JSON body for %s" % path)


def _get_text(path):
    """GET a text endpoint (e.g. /metrics) and return the raw string."""
    if _transport is not None:
        return _via_transport(path)
    url = base_url() + path
    req = urllib.request.Request(url, headers=dict({"User-Agent": "homelab-monitor-mcp"}, **_auth_headers()))
    try:
        with urllib.request.urlopen(req, timeout=_timeout()) as resp:
            return resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise MonitorError("monitor returned HTTP %s for %s" % (e.code, path))
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise MonitorError("cannot reach monitor at %s (%s)" % (base_url(), reason))


# ── shaping helpers ──────────────────────────────────────────────────────────

def _host_summary(host):
    """One host's *headline* vitals — the compact form used in the fleet roster."""
    if not host:
        return None
    os_info = host.get("os") or {}
    ram_total = host.get("ram_total") or 0
    ram_used = host.get("ram_used") or 0
    os_name = os_info.get("pretty") or os_info.get("name") or os_info.get("id")
    sec = host.get("sec") or {}
    updates = sec.get("updates") or {}
    reboot_required = sec.get("reboot_required")
    if reboot_required is None and (host.get("reboot_required") or host.get("reboot_pending")):
        reboot_required = True
    out = {
        "os": os_name.strip() if isinstance(os_name, str) else os_name,
        "updates_pending": updates.get("count"),
        "reboot_required": reboot_required,
        "os_upgrade": host.get("os_upgrade") or os_info.get("upgrade") or None,
        "kernel": os_info.get("kernel"),
        "arch": os_info.get("arch"),
        "cpu_pct": host.get("cpu"),
        "cores": host.get("cores"),
        "load1": host.get("load1"),
        "ram_used_mb": ram_used,
        "ram_total_mb": ram_total,
        "ram_pct": round(100 * ram_used / ram_total, 1) if ram_total else None,
        "cpu_temp_c": host.get("ctemp"),
        "uptime_sec": host.get("uptime"),
    }
    # The fullest disk, plus every filesystem the probe reports (it keeps at
    # most six, fullest first), so one roster call answers "how are my disks".
    disks = host.get("disks") or []
    if disks:
        fullest = max(disks, key=lambda d: d.get("pct") or 0)
        out["fullest_disk"] = {"mount": fullest.get("mount"), "pct": fullest.get("pct")}
        out["disks"] = [{"mount": d.get("mount"), "pct": d.get("pct"), "used_gb": d.get("used"),
                         "total_gb": d.get("total")} for d in disks]
    return {k: v for k, v in out.items() if v is not None}


# ── tool implementations (each returns plain JSON-able data) ─────────────────

def _containers(docker):
    """Container counts for one host: how many, how many run, which don't (or are unhealthy)."""
    if not docker:
        return None
    cs = docker.get("containers") or []
    if docker.get("available") is False and not cs:
        return {"available": False}
    bad = [c.get("name") for c in cs
           if (c.get("state") and c.get("state") != "running") or c.get("health") == "unhealthy"
           or c.get("status") == "bad"]
    return {"total": len(cs), "running": sum(1 for c in cs if c.get("state") == "running"),
            "not_running_or_unhealthy": bad[:10]}


def _try_get(path):
    try:
        return _get(path)
    except MonitorError:
        return {}


def _attention(rows, health, data):
    """What the dashboard's Overview event feed shows right now, as data: the
    same rules (hosts offline, a disk at 90 % or more, GPU telemetry lost, GPU
    too hot, hub containers not running or unhealthy, pending updates) plus the
    monitor's own insights (memory, disk I/O, uptime checks down or slow)."""
    out = []
    # Values kept from before a hub restart say nothing about now: they are
    # announced as such and raise nothing.
    waiting = [r for r in rows if r.get("stale")]
    if waiting:
        out.append({"level": "info", "title": "%d host(s) not read yet since the hub restarted" % len(waiting),
                    "detail": "Showing their last known values: " + ", ".join(str(r.get("name")) for r in waiting)})
    off = [r.get("name") for r in rows if not r.get("is_local") and not r.get("online") and not r.get("stale")]
    rows = [r for r in rows if not r.get("stale")]
    if health.get("stale"):
        health = {}
    if off:
        out.append({"level": "critical", "title": "%d host(s) offline" % len(off), "detail": ", ".join(off)})
    for r in rows:
        for d in ((r.get("host") or {}).get("disks") or []):
            if (d.get("pct") or 0) >= 90:
                out.append({"level": "warning", "title": "%s disk %s at %s%%" % (r.get("name"), d.get("mount"), d.get("pct")),
                            "detail": "Worth a clean-up before writes start failing."})
                break
        tele = r.get("gpu_telemetry") or {}
        if tele.get("ok") is False:
            out.append({"level": "critical", "title": "GPU telemetry lost on %s" % r.get("name"),
                        "detail": tele.get("error") or "The host answers but reports no GPU."})
    gpu = ((health.get("now") or {}).get("gpu") or {})
    if (gpu.get("temp") or 0) >= 84:
        out.append({"level": "critical", "title": "GPU running hot (%s °C)" % gpu.get("temp"), "detail": "Check cooling."})
    hub = _containers(health.get("docker")) or {}
    if hub.get("not_running_or_unhealthy"):
        out.append({"level": "warning", "title": "%d container(s) need attention" % len(hub["not_running_or_unhealthy"]),
                    "detail": ", ".join(hub["not_running_or_unhealthy"][:3])})
    upd = sum((((r.get("host") or {}).get("sec") or {}).get("updates") or {}).get("count") or 0 for r in rows)
    if upd:
        out.append({"level": "info", "title": "%d package updates pending" % upd, "detail": "Across the fleet."})
    seen = {a["title"] for a in out}
    for i in data.get("insights") or []:
        if isinstance(i, str):
            i = {"level": "info", "title": i, "detail": ""}
        if isinstance(i, dict) and i.get("title") not in seen:
            out.append({"level": i.get("level"), "title": i.get("title"), "detail": i.get("detail")})
            seen.add(i.get("title"))
    return out


def list_hosts():
    """Fleet roster + headline vitals for every registered host (local hub first),
    with each host's container counts, the Overview's active events and, when apps are
    pinned to the Launchpad, their names and URLs. A row (or
    any other answer) with `stale: true` holds the last values from before a hub
    restart, not current ones."""
    data = _get("/api/fleet")
    health = _try_get("/api/health")
    rows = data.get("hosts", [])
    hosts = []
    for row in rows:
        vitals = _host_summary(row.get("host"))
        docker = health.get("docker") if row.get("is_local") else (row.get("host") or {}).get("docker")
        cont = _containers(docker)
        if vitals is not None and cont is not None:
            vitals["containers"] = cont
        tele = row.get("gpu_telemetry") or {}
        hosts.append({
            "name": row.get("name"),
            "label": row.get("label"),
            "online": row.get("online"),
            "stale": bool(row.get("stale")),
            "is_local": row.get("is_local"),
            "ssh_target": row.get("ssh_target"),
            "last_seen_ts": row.get("at"),
            "overall": ((row.get("last_check") or {}).get("summary") or {}).get("overall"),
            "vitals": vitals,
            "gpu_telemetry_lost": (tele.get("error") or True) if tele.get("ok") is False else None,
            "error": row.get("error"),
        })
    attention = _attention(rows, health, _try_get("/api/data?range=1h"))
    out = {"count": len(hosts), "sample_interval_sec": data.get("interval"), "hosts": hosts,
           "attention": attention, "attention_count": len(attention)}
    apps = [{k: s[k] for k in ("name", "url", "host", "container") if s.get(k)}
            for s in _try_get("/api/shortcuts").get("shortcuts") or []]
    if apps:
        out = {"launchpad": apps, **out}         # ahead of the long list, so a size cap never cuts it
    return out


def _facts_first(host):
    """A host block with the security/update and OS facts first and the long
    service and container lists last. The API sorts keys alphabetically, which
    puts `docker` ahead of `sec`, and a reader that cuts long results (the
    agent does) would never see the updates on a host with many containers."""
    first, last = ("sec", "os"), ("systemd", "docker")
    keys = ([k for k in first if k in host]
            + [k for k in host if k not in first + last]
            + [k for k in last if k in host])
    return {k: host[k] for k in keys}


def get_host(name):
    """Full System / Network / Security inventory for one host.

    `name` is the registered host name, or "local" for the hub itself.
    """
    data = _get("/api/host_data/" + urllib.parse.quote(str(name)))
    host = data.get("host")
    if host is None and not data.get("online", True):
        # Host known but no successful poll yet — return the waiting state verbatim.
        return {"name": data.get("name", name), "online": False,
                "error": data.get("error") or "no data yet", "at": data.get("at")}
    return {
        "name": data.get("name", name),
        "online": data.get("online"),
        "at": data.get("at"),
        "stale": bool(data.get("stale")),
        "stale_for_sec": data.get("stale_for") or 0,
        "error": data.get("error"),
        "host": _facts_first(host) if isinstance(host, dict) else host,
    }


def get_snapshot():
    """Live, DB-free vitals: GPU, host, Docker + systemd health, and the overview.

    Mirrors the dashboard's at-a-glance state. Container/service lists are trimmed
    to *problems* plus headline counts so the payload stays small; ask `get_host`
    for full per-host detail.
    """
    h = _get("/api/health")
    docker = h.get("docker") or {}
    systemd = h.get("systemd") or {}
    containers = docker.get("containers") or []
    services = systemd.get("services") or []
    # Genuine problems only: a non-running container, or one Docker reports
    # explicitly unhealthy. (A "starting"/"" health is transient, not a problem.)
    problem_containers = [c for c in containers
                          if c.get("state") not in (None, "running")
                          or c.get("health") == "unhealthy"]
    # systemd "failed" is the real failure state. A completed oneshot is
    # "inactive", not failed — don't surface those as problems (matches the
    # monitor's own `summary.failed` count). `status == "bad"` catches anything
    # the monitor itself flags as bad even if ActiveState differs.
    failed_services = [s for s in services
                       if s.get("active") == "failed" or s.get("status") == "bad"]
    update = h.get("update") or {}
    return {
        "version": h.get("version"),
        "updated_ts": h.get("updated"),
        "stale": bool(h.get("stale")),
        "overview": h.get("overview"),
        "gpu": (h.get("now") or {}).get("gpu"),
        "host": _host_summary((h.get("now") or {}).get("host")),
        "docker": {
            "available": docker.get("available"),
            "reason": docker.get("reason"),
            "summary": docker.get("summary"),
            "problem_containers": problem_containers,
        },
        "systemd": {
            "available": systemd.get("available"),
            "reason": systemd.get("reason"),
            "summary": systemd.get("summary"),
            "failed_services": failed_services,
        },
        "os_updates": h.get("os_updates"),
        "diagnostics": h.get("diagnostics"),
        "update_available": bool(update.get("available")),
        "current_version": update.get("current") or h.get("version"),
    }


def get_containers():
    """Every Docker container with full detail (the Containers tab).

    Each item: name, id, image, state, status/status_text, health label, exposed
    ports, RAM (`mem_bytes`), VRAM (`vram_bytes`), image disk (`disk_bytes`),
    uptime. Returns the complete list, not just problems.
    """
    h = _get("/api/health")
    d = h.get("docker") or {}
    return {"available": d.get("available"), "reason": d.get("reason"), "stale": bool(h.get("stale")),
            "summary": d.get("summary"), "containers": d.get("containers") or []}


def get_services():
    """Every systemd unit with full detail (the Services tab).

    Each item: name, active/sub state, description, listening ports, RAM
    (`mem_bytes`), uptime, whether it's an admin/vendor unit and whether it's
    explicitly watched, plus the monitor's own status verdict.
    """
    h = _get("/api/health")
    s = h.get("systemd") or {}
    return {"available": s.get("available"), "reason": s.get("reason"), "stale": bool(h.get("stale")),
            "summary": s.get("summary"), "services": s.get("services") or []}


def get_ai_models(range="6h"):
    """Which model servers are loaded, their VRAM, and *who is driving them*.

    `loaded` is the current snapshot of model servers; `vram_summary` is peak/avg
    VRAM per (server, model) over `range`; `callers` is connection-seconds per
    caller→server edge over `range` — the "driven by" attribution.
    """
    data = _get("/api/data?range=" + urllib.parse.quote(str(range)))
    now = data.get("now") or {}
    return {
        "range": data.get("range", range),
        "stale": bool(now.get("stale")),
        "loaded": now.get("models") or [],
        "vram_summary": data.get("model_summary") or [],
        "callers": data.get("callers") or [],
    }


def get_installed_models():
    """The Installed-models registry (#219): every AI model available on the hub —
    not just what's loaded — grouped by provider (ollama, vllm, llama.cpp, …).

    Ollama entries carry full on-disk detail (size, quant, param size, last
    modified); other providers carry name/loaded/vram only (most catalogue APIs
    don't expose on-disk size). `totals` is count/loaded/disk-GB across all
    providers; `providers` lists which ones were detected. Answers "what can I
    run, and where — without SSHing in".
    """
    data = _get("/api/models")
    return {
        "enabled": data.get("enabled"),
        "ollama_reachable": data.get("ollama_reachable"),
        "providers": data.get("providers") or [],
        "models": data.get("models") or [],
        "totals": data.get("totals") or {},
    }


def get_events(range="6h"):
    """Recent persisted events and alert firings (OOM, disk-I/O, notifications) + insights.

    Alert rows carry the stable alert key in `service`, `alert:<level>` in `kind`,
    and the alert title plus detail in `detail`. OOM rows retain their existing
    `blame` attribution. `insights` are the human-readable takeaways the dashboard
    derives from the same window.
    """
    data = _get("/api/data?range=" + urllib.parse.quote(str(range)))
    return {
        "range": data.get("range", range),
        "events": data.get("events") or [],
        "insights": data.get("insights") or [],
    }


def get_uptime(range="24h"):
    """Uptime checks and maintenance windows over `range`.

    The monitor keeps the current check state and maintenance windows in separate
    endpoints; combine them so an agent can tell whether a down check was silenced.
    """
    data = _get("/api/uptime?range=" + urllib.parse.quote(str(range)))
    try:
        maintenance = _get("/api/maintenance") or []
    except MonitorError:
        maintenance = []
    return {
        "range": data["range"],
        "checks": data.get("checks") or [],
        "maintenance": maintenance,
    }


# Alias kept because the issue lists both names; alerts == edge-triggered events.
def get_alerts(range="6h"):
    """Alias for get_events — the monitor's alerts *are* its edge-triggered events."""
    return get_events(range)


def get_memory(range="6h"):
    """RAM breakdown — the data behind the System tab's memory treemap.

    `per_service` is peak/avg/present RAM (MB) per container/systemd service over
    `range`; `current_procs` is the current RAM (MB) per service right now;
    `ram_kernel_mb` is non-reclaimable kernel memory (slab/page-tables/stacks).
    Together these explain where used RAM is going.
    """
    data = _get("/api/data?range=" + urllib.parse.quote(str(range)))
    now = data.get("now") or {}
    # NB: /api/data's top-level `mem_total` and `now.mem_used` are GPU *VRAM* (see
    # get_gpu). System RAM lives on the host snapshot — read it from there.
    host = now.get("host") or {}
    return {
        "range": data.get("range", range),
        "stale": bool(now.get("stale")),
        "ram_total_mb": host.get("ram_total"),
        "ram_used_mb": host.get("ram_used"),
        "ram_kernel_mb": host.get("ram_kernel"),
        "peak_used_mb": data.get("peak_mem"),
        "pressure_free_mb": data.get("pressure_free_mb"),
        "per_service": data.get("summary") or [],
        "current_procs": now.get("procs") or [],
    }


def get_gpu(range="6h"):
    """GPU detail — current utilisation/VRAM/power/temp, per-model VRAM use and the
    caller→server attribution that explains *who is driving the GPU*.

    `models_vram` is peak/avg VRAM (MB) per (server, model) over `range`;
    `callers` is connection-seconds per caller→server edge over the same window.
    """
    data = _get("/api/data?range=" + urllib.parse.quote(str(range)))
    now = data.get("now") or {}
    return {
        "range": data.get("range", range),
        "stale": bool(now.get("stale")),
        "available": now.get("gpu_avail"),
        "util_pct": now.get("util"),
        "vram_used_mb": now.get("mem_used"),
        "vram_total_mb": now.get("mem_total"),
        "power_w": now.get("power"),
        "temp_c": now.get("temp"),
        "pressure_free_mb": data.get("pressure_free_mb"),
        "models_vram": data.get("model_summary") or [],
        "callers": data.get("callers") or [],
    }


def get_history(range="6h"):
    """Charted time-series the dashboard graphs over `range`.

    `labels` are unix timestamps; `series` holds aligned arrays: GPU `util`/`mem`/
    `power`/`temp`, host `cpu`/`ram_used`/`ram_total`/`load1`/`ctemp`, and `mempk`
    (peak GPU VRAM per bucket). `bucket_sec` is the down-sampling bucket width.
    """
    data = _get("/api/data?range=" + urllib.parse.quote(str(range)))
    return {
        "range": data.get("range", range),
        "bucket_sec": data.get("bucket_sec"),
        "labels": data.get("labels") or [],
        "series": data.get("total") or {},
        "peak_mem_mb": data.get("peak_mem"),
    }


# ── costs & experiments (the AI Lab Cockpit, over MCP) ───────────────────────

def get_costs(range="7d", host=""):
    """Power-cost summary (the Costs tab): what the machine drew and what it
    cost over `range`, plus the ranked list of which processes, containers,
    services and models cost the most.

    Pass `host` (a registered host's name) to price a remote machine instead of
    the hub — integrated over that host's own poll history. Remote hosts have
    no per-process breakdown yet, so `breakdown` is [] there.

    Returns `currency` and `tariff` (flat, or a day/night split), the `machine`
    totals (`now_w` live draw, `energy_kwh`, and `cost` windows for today/7d/30d
    plus `cost_range` for the selected window), and `breakdown` — the top energy
    consumers, each with `kind`, `name`, `energy_kwh`, `cost` and `avg_w`.
    `enabled` is False when no tariff is configured (energy is still reported,
    cost reads 0). Answers "what did my homelab cost, and what's the biggest line
    item?". The per-bucket stacked-area chart is omitted to keep this compact.
    """
    q = "/api/costs?range=" + urllib.parse.quote(str(range))
    if host:
        q += "&host=" + urllib.parse.quote(str(host))
    d = _get(q)
    machines = d.get("machines") or []
    m = machines[0] if machines else {}
    return {
        "range": d.get("range", range),
        "enabled": d.get("enabled"),
        "currency": d.get("currency"),
        "rapl_available": d.get("rapl_available"),
        "tariff": d.get("tariff"),
        "machine": {
            "now_w": m.get("now_w"),
            "energy_kwh": m.get("energy_kwh"),
            "cost": m.get("cost"),
            "cost_range": m.get("cost_range"),
            "measured": m.get("measured"),
            "estimated": m.get("estimated"),
        },
        "breakdown": d.get("breakdown") or [],
    }


def get_entity_cost(name, kind="", range="7d"):
    """Cost drill-down for one process / container / service / model by `name`
    (the Costs tab's click-through). Pass the `kind`/`name` pair from
    `get_costs`' breakdown; `kind` is optional but disambiguates same-named rows.

    Returns `energy_kwh` and `cost` over `range`, the `avg_w`/`peak_w` it drew,
    and `resources` (e.g. peak GPU VRAM). Answers "what did *this* model/container
    cost me?". The per-bucket cost-curve series is omitted to keep this compact.
    """
    q = "?name=" + urllib.parse.quote(str(name)) + "&range=" + urllib.parse.quote(str(range))
    if kind:
        q += "&kind=" + urllib.parse.quote(str(kind))
    d = _get("/api/costs/entity" + q)
    return {
        "name": d.get("name", name),
        "kind": d.get("kind", kind),
        "range": d.get("range", range),
        "currency": d.get("currency"),
        "energy_kwh": d.get("energy_kwh"),
        "cost": d.get("cost"),
        "avg_w": d.get("avg_w"),
        "peak_w": d.get("peak_w"),
        "resources": d.get("resources"),
    }


def get_experiments(range="7d", status=""):
    """Tracked training/eval runs (the Experiments tab), each with the GPU energy
    the whole box drew over the run's window — NOT attributed per run, so
    concurrent runs each report the same shared figure. Optionally filter by
    `status` (running / finished / failed / killed).

    Returns one row per run: `id`, `name`, `source` (sdk/mlflow/…), `status`,
    `started_at`/`ended_at`/`duration`, `host`, `params`, `tags`,
    `metrics_latest` (the last value logged per metric — e.g. loss/accuracy, and
    for LLM training/fine-tuning runs, throughput as `tokens_per_sec` — or
    `tok_per_sec`/`tokens_sec`/`tok_s`, whichever alias the script used — if the
    training script logged it), and the energy it cost: `energy_kwh`, `cost`,
    `avg_w`, `peak_util`. Answers "which runs ran, how did they do, and what did
    each one cost — and how many tokens/sec were they pushing?".
    """
    q = "?range=" + urllib.parse.quote(str(range))
    if status:
        q += "&status=" + urllib.parse.quote(str(status))
    d = _get("/api/runs" + q)
    runs = d.get("runs") or []
    return {
        "range": d.get("range", range),
        "currency": d.get("currency"),
        "tariff_mode": d.get("tariff_mode"),
        "count": len(runs),
        "runs": runs,
    }


def get_experiment(run_id):
    """Full detail for one tracked run by `run_id` (from `get_experiments`).

    Returns its logged-metric series (`metrics`: per-key steps/ts/values — the
    loss curve, and a `tokens_per_sec` series too if the script logged one — see
    `get_experiments`), the GPU `resource` time-series (`power_w`/`util_pct` over
    the run), and the whole-box energy drawn over that window (`energy_kwh`,
    `cost`, `avg_w`, `peak_util`) — not attributed to this run alone. An unknown id surfaces as an HTTP 404 error.
    """
    return _get("/api/runs/" + urllib.parse.quote(str(run_id)))


def get_benchmarks(range="30d", model=""):
    """LLM Benchmark Lab results (the Benchmarks tab) — stored, rerunnable
    benchmarks of the host's local models. Optionally filter by `model`.

    Returns one row per benchmark run (a model measured across a context-size
    ladder): `id`, `model`, `family`/`param_size`/`quant`/`size_gb`, `status`,
    `created_at`, `duration`, and a `summary` with `best_gen_tps`,
    `best_prompt_tps`, `min_load_ms`, `max_fit_ctx` (largest context that stays
    fully in VRAM), `recommended_ctx`, `fit` (vram/partial/cpu), `vram_mb`,
    `ram_offload_mb`, plus `energy_kwh`/`cost`. Answers "which local model is
    fastest here, what actually fits in VRAM, and what context should I cap it to?".
    """
    q = "?range=" + urllib.parse.quote(str(range))
    if model:
        q += "&model=" + urllib.parse.quote(str(model))
    d = _get("/api/bench" + q)
    runs = d.get("runs") or []
    return {
        "range": d.get("range", range),
        "currency": d.get("currency"),
        "count": len(runs),
        "job": d.get("job"),
        "runs": runs,
    }


def get_benchmark(run_id):
    """Full detail for one benchmark run by `run_id` (from `get_benchmarks`): every
    measured point across the context ladder — `ctx`, `gen_tps`, `prompt_tps`,
    `load_ms`, `ttft_ms`, `vram_mb`, `ram_offload_mb`, `fit`, and which GPU the
    weights landed on — plus the derived `summary`. An unknown id surfaces as an
    HTTP 404 error.
    """
    return _get("/api/bench/" + urllib.parse.quote(str(run_id)))


def scan_disk(path="/", rescan=False, max_wait=60):
    """WizTree-style nested folder-size treemap for a host path (the Disks tab).

    Wraps the monitor's on-demand `/api/disk_scan`, which runs in the background;
    this polls until it's `done` (up to `max_wait` seconds) and returns the tree.
    `entries` is a nested list of {name, path, bytes, children}. `path` must be an
    absolute host path (e.g. "/", "/var", "/home"). Set `rescan=True` to force a
    fresh scan instead of reusing a cached one.
    """
    base_q = "?path=" + urllib.parse.quote(str(path))
    query = base_q + ("&rescan=1" if rescan else "")
    waited = 0.0
    while True:
        d = _get("/api/disk_scan" + query)
        state = d.get("state")
        if state != "scanning":
            return {"path": d.get("path", path), "state": state,
                    "total_bytes": d.get("total"), "free_bytes": d.get("free"),
                    "entries": d.get("entries") or [], "error": d.get("error")}
        if waited >= max_wait:
            return {"path": path, "state": "scanning",
                    "note": "still scanning after %ds — call scan_disk again to poll" % int(max_wait)}
        time.sleep(1.5)
        waited += 1.5
        query = base_q  # never re-trigger a rescan on subsequent polls


def get_metrics():
    """Raw Prometheus exposition text from the monitor's /metrics endpoint."""
    return _get_text("/metrics")


def get_version():
    """Liveness + running version from /healthz (cheap, never blocks)."""
    return _get("/healthz")
