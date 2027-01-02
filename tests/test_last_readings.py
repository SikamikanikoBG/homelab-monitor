"""Last known readings survive a restart, and nothing mistakes them for live (#322).

The restart is a real one: a first process saves what its collectors would have
collected and exits, a second one starts on the same database, and its endpoints
are read before anything has been collected again.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app
from backend import collectors, last_readings
from backend.db.repos import last_readings as repo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = "u@nas"
TOKEN = "hf_COMMANDLINE_TOKEN"
CONTAINERS = [{"name": "web", "state": "exited", "status": "crit"}]
DOCKER = {"available": True, "containers": CONTAINERS, "summary": {"total": 1, "running": 0, "problems": 1}}
REMOTE = {"host": {"cpu": 41, "ram_used": 10, "ram_total": 100, "gpus": [],
                   "gpu_error": "nvidia-smi: driver mismatch",
                   "disks": [{"mount": "/", "pct": 97, "used": 97, "total": 100}],
                   "docker": DOCKER},
          "training": [{"pid": 7, "label": "train", "cmd": "train.py --token " + TOKEN}]}

# Keeps the collectors of the child processes off, as under pytest.
_CHILD = "import sys, types; sys.modules['pytest'] = types.ModuleType('pytest'); import app, json\n"
_SAVE = _CHILD + """
from backend import last_readings
seed = json.loads(sys.argv[1])
app.DB.execute("INSERT INTO hosts(name, ssh_target, tags, added_at, last_check_json) VALUES('nas', ?, '', 1, ?)",
               (seed["target"], json.dumps({"summary": {"overall": "ok"}})))
app.LATEST.update(ts=seed["at"], util=77, gpu_avail=True, mem_used=5, mem_total=10,
                  host={"cpu": 63, "ram_used": 1, "ram_total": 2}, training=seed["remote"]["training"])
app.HEALTH.update(docker=seed["docker"],
                  update={"available": True, "latest": "9.9.9"}, at=seed["at"])
last_readings.save_local()
last_readings.save_remote({"name": "nas", "ssh_target": seed["target"]}, seed["remote"])
"""
_READ = _CHILD + """
c = app.app.test_client()
print(json.dumps({p: c.get(p).get_json() for p in
                  ("/api/fleet", "/api/health", "/api/now", "/api/host_data/nas", "/api/host_data/local")}))
"""


def _run(code, db, *args):
    env = dict(os.environ, DB_PATH=db, SSH_DIR=os.path.join(os.path.dirname(db), "ssh"))
    out = subprocess.run([sys.executable, "-c", code, *args], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=120)
    if out.returncode:
        raise AssertionError(out.stderr)
    return out.stdout


class TestRestart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = os.path.join(cls.tmp.name, "gpu.db")
        cls.at = int(time.time()) - 90
        _run(_SAVE, cls.db, json.dumps({"target": TARGET, "at": cls.at, "remote": REMOTE,
                                        "docker": DOCKER}))
        cls.got = json.loads(_run(_READ, cls.db).strip().splitlines()[-1])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_fleet_shows_the_last_values_marked_stale(self):
        hub, nas = self.got["/api/fleet"]["hosts"]
        self.assertEqual((hub["host"]["cpu"], hub["stale"], hub["at"]), (63, True, self.at))
        self.assertEqual(hub["containers"], CONTAINERS)
        self.assertEqual((nas["host"]["cpu"], nas["stale"]), (41, True))
        self.assertAlmostEqual(nas["at"], time.time(), delta=120)

    def test_a_stale_remote_is_not_called_online_and_reports_no_gpu_loss(self):
        nas = self.got["/api/fleet"]["hosts"][1]
        self.assertFalse(nas["online"])
        self.assertIsNone(nas["gpu_telemetry"])

    def test_overview_shows_the_last_values_marked_stale(self):
        health = self.got["/api/health"]
        self.assertTrue(health["stale"])
        self.assertEqual(health["updated"], self.at)
        self.assertEqual(health["now"]["gpu"]["util"], 77)
        self.assertEqual(health["docker"]["containers"], CONTAINERS)
        live = self.got["/api/now"]["now"]
        self.assertEqual((live["util"], live["stale"], live["ts"]), (77, True, self.at))

    def test_an_update_notice_is_not_carried_over(self):
        self.assertFalse(self.got["/api/health"]["update"]["available"])

    def test_host_tabs_show_the_last_values(self):
        nas, hub = self.got["/api/host_data/nas"], self.got["/api/host_data/local"]
        self.assertEqual((nas["host"]["cpu"], nas["stale"], nas["online"]), (41, True, False))
        self.assertEqual((hub["host"]["cpu"], hub["stale"], hub["at"]), (63, True, self.at))

    def test_command_lines_are_not_written_to_disk(self):
        for name in os.listdir(self.tmp.name):
            if name.startswith("gpu.db"):
                with open(os.path.join(self.tmp.name, name), "rb") as f:
                    self.assertNotIn(TOKEN.encode(), f.read(), name)


class _Restored(unittest.TestCase):
    """One registered remote, `nas`, and a hub that has not read anything yet."""

    def setUp(self):
        latest = {k: (0 if k == "ts" else v) for k, v in app.LATEST.items()}
        for p in (patch.object(app, "LATEST", latest),
                  patch.object(app, "FLEET_REV", app.FLEET_REV),
                  patch.object(app, "DB_EPHEMERAL", False),   # CI has no writable /data
                  patch.dict(app.HEALTH, {"docker": None, "systemd": None, "processes": None, "at": 0}),
                  patch.dict(app.HOST_DATA, {}, clear=True),
                  patch.dict(last_readings._restored, {}, clear=True),
                  patch.dict(last_readings._saved_at, {}, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self._clean)
        self._clean()
        self.host = {"name": "nas", "ssh_target": TARGET}
        app.add_host("nas", TARGET, "")
        self.last_test_said("ok")

    @staticmethod
    def _clean():
        with app.LOCK:
            app.DB.execute("DELETE FROM hosts WHERE name IN ('nas','box')")
            app.DB.execute("DELETE FROM last_readings")
            app.DB.commit()

    @staticmethod
    def last_test_said(overall):
        """What the last Test of `nas` said; the poller only reads "ok" and "warn"."""
        with app.LOCK:
            app.DB.execute("UPDATE hosts SET last_check_json=? WHERE name='nas'",
                           (json.dumps({"summary": {"overall": overall}}),))
            app.DB.commit()

    def tab(self):
        return app.app.test_client().get("/api/host_data/nas").get_json()

    def restore(self):
        last_readings.save_remote(self.host, REMOTE)
        with app.LOCK:
            repo.save_local(app.DB, 100, json.dumps({
                "latest": {"ts": 100, "util": 99, "gpu_avail": True, "host": {"cpu": 63}},
                "health": {"docker": DOCKER}}))
            app.DB.commit()
        last_readings.load()

    def row(self, name="nas"):
        return next(r for r in app.fleet_payload()["hosts"] if r["name"] == name)

    def saved(self):
        with app.LOCK:
            return {r[0]: json.loads(r[2]) for r in repo.load_all(conn=app.DB)}


class TestLiveReplacesRestored(_Restored):
    def test_first_good_poll_wins(self):
        self.restore()
        app.HOST_DATA["nas"] = {"data": {"host": {"cpu": 5}}, "at": int(time.time())}
        r = self.row()
        self.assertEqual((r["host"]["cpu"], r["stale"], r["online"]), (5, False, True))

    def test_a_failed_first_poll_makes_the_host_offline(self):
        self.restore()
        app.HOST_DATA["nas"] = {"error": "Connection refused", "fails": 1}
        for got in (self.row(), self.tab()):
            self.assertEqual((got["host"], got["online"], bool(got.get("stale")), got["error"]),
                             (None, False, False, "Connection refused"))

    def test_a_host_the_poller_skips_is_offline(self):
        self.restore()
        self.last_test_said("warn")
        self.assertEqual((self.row()["stale"], self.tab()["stale"]), (True, True))
        self.last_test_said("fail")
        for got in (self.row(), self.tab()):
            self.assertEqual((got["host"], got["online"], bool(got.get("stale"))), (None, False, False))

    def test_hub_goes_live_with_its_first_sample_and_scan(self):
        self.restore()
        self.assertTrue(self.row("local")["stale"])
        app.LATEST.update(ts=200, util=1, host={"cpu": 2})
        self.assertFalse(app.live_now()["stale"])
        self.assertEqual(app.live_now()["util"], 1)
        self.assertTrue(self.row("local")["stale"])          # Docker is still the old state
        app.HEALTH.update(docker={"available": True, "containers": []}, at=200)
        r = self.row("local")
        self.assertEqual((r["stale"], r["containers"], r["host"]["cpu"]), (False, [], 2))

    def test_nothing_saved_reads_as_before(self):
        last_readings.load()
        self.assertEqual((self.row()["host"], self.row()["stale"]), (None, False))
        self.assertFalse(app.live_now()["stale"])

    def test_unreadable_row_is_ignored(self):
        with app.LOCK:
            app.DB.executemany("INSERT INTO last_readings VALUES(?,1,?)", [("nas", "{cut off"), ("local", "[]")])
            app.DB.commit()
        last_readings.load()
        self.assertEqual(last_readings._restored, {})


class TestNothingActsOnRestored(_Restored):
    """The restored host has a full disk, a stopped container and a dead GPU
    driver: everything here would fire if it were taken for live."""

    def setUp(self):
        super().setUp()
        self.restore()

    def test_live_stores_stay_empty(self):
        self.assertEqual(app.HOST_DATA, {})
        self.assertEqual(app.LATEST["ts"], 0)
        self.assertIsNone(app.HEALTH["docker"])

    def scan(self):
        """What one alert scan fires, and the alerts of ours it clears."""
        fired, cleared = [], []
        settings = dict(app.get_settings(), alerts_enabled="1", ntfy_topic="lab")
        with patch.object(app, "get_settings", return_value=settings), \
             patch.object(app, "_emit", side_effect=lambda s, key, *a, **k: fired.append(key)), \
             patch.object(app, "_clear", side_effect=cleared.append):
            app.notify_scan()
        return fired, [k for k in cleared if "nas" in k or "web" in k]

    def test_no_alert_fires_or_clears(self):
        self.assertEqual(self.scan(), ([], []))
        app.HOST_DATA["nas"] = {"data": REMOTE, "at": int(time.time())}      # the same values, live
        self.assertTrue(self.scan()[0])

    def test_agent_sees_no_restored_host(self):
        from backend.agent import ports
        self.assertEqual(ports.host_data("nas"), {})
        self.assertEqual(ports.host_block("nas"), {})
        self.assertFalse(ports.host_online("nas"))
        self.assertIsNone(ports.host_health("local").get("docker"))

    def test_brief_and_public_status_do_not_read_restored_values(self):
        with patch.object(app, "_public_status_enabled", return_value=True):
            public = app.app.test_client().get("/api/public-status")
        self.assertEqual(public.status_code, 200)
        for seen in (json.dumps(app._brief_assemble(), default=str), public.get_data(as_text=True)):
            self.assertNotIn("99%", seen)          # the restored hub's GPU load
            self.assertNotIn("0/1 up", seen)       # and its containers

    def test_update_count_leaves_out_a_remote_not_read_yet(self):
        old = {"host": {"sec": {"updates": {"count": 9, "security": 3}}}}
        last_readings._restored["nas"] = {"at": 1, "data": old}
        self.assertEqual(app.os_updates_summary()["total_updates"], 0)
        app.HOST_DATA["nas"] = {"data": old, "at": int(time.time())}
        self.assertEqual(app.os_updates_summary()["total_updates"], 9)

    def test_metrics_do_not_export_restored_values(self):
        body = app.app.test_client().get("/metrics").get_data(as_text=True)
        self.assertNotIn(" 99.0\n", body)

    def test_mcp_attention_names_the_host_as_not_read_and_nothing_else(self):
        from backend.tools.read import client
        hc = client()
        rows, health = [self.row()], app.app.test_client().get("/api/health").get_json()
        self.assertEqual([a["level"] for a in hc._attention(rows, health, {})], ["info"])
        app.HOST_DATA["nas"] = {"error": "Connection refused"}
        rows = [self.row()]
        self.assertEqual([a["title"] for a in hc._attention(rows, health, {})], ["1 host(s) offline"])


class TestHostLifeCycle(_Restored):
    def test_rename_takes_the_reading_along(self):
        self.restore()
        app.rename_host("nas", "box")
        self.assertEqual(self.row("box")["host"]["cpu"], 41)
        self.assertEqual(set(self.saved()), {"local", "box"})

    def test_rename_replaces_a_reading_left_under_the_new_name(self):
        self.restore()
        with app.LOCK:
            app.DB.execute("INSERT INTO last_readings VALUES('box',1,'{}')")
            app.DB.commit()
        app.rename_host("nas", "box")
        self.assertEqual(self.saved()["box"]["host"]["cpu"], 41)
        self.assertEqual(set(self.saved()), {"local", "box"})

    def test_removing_a_host_forgets_it(self):
        self.restore()
        app.delete_host("nas")
        self.assertNotIn("nas", last_readings._restored)
        app.add_host("nas", TARGET, "")
        self.assertIsNone(self.row()["host"])
        self.assertEqual(set(self.saved()), {"local"})

    def test_the_hubs_own_reading_cannot_be_removed_or_overwritten(self):
        self.restore()
        self.assertFalse(app.delete_host("local"))
        with app.LOCK:
            repo.save_remote(app.DB, "local", TARGET, 1, "{}")
        self.assertEqual(self.saved()["local"]["latest"]["util"], 99)
        self.assertTrue(self.row("local")["stale"])

    def test_a_new_target_forgets_the_old_machine(self):
        self.restore()
        app.update_host("nas", ssh_target="u@other")
        self.assertIsNone(self.row()["host"])
        self.assertEqual(set(self.saved()), {"local"})

    def test_new_tags_keep_the_reading(self):
        self.restore()
        app.update_host("nas", tags="lab")
        self.assertEqual(self.row()["host"]["cpu"], 41)

    def test_a_poll_that_lands_late_is_not_kept(self):
        app.update_host("nas", ssh_target="u@other")
        last_readings.save_remote(self.host, REMOTE)          # polled at the old address
        self.assertEqual(self.saved(), {})
        app.delete_host("nas")
        last_readings._saved_at.clear()
        last_readings.save_remote(self.host, REMOTE)          # polled before the removal
        self.assertEqual(self.saved(), {})


class _EndOfPass(BaseException):
    """Ends the collector's endless loop after one pass."""


class TestSaving(_Restored):
    def test_a_good_poll_is_saved(self):
        with patch.object(app, "_poll_and_adapt", return_value=(REMOTE, None)):
            app._poll_one_host(app.list_hosts()[0])
        self.assertEqual(self.saved()["nas"]["host"]["cpu"], 41)

    def test_a_failed_poll_is_not_saved(self):
        with patch.object(app, "_poll_and_adapt", return_value=(None, "timed out")):
            app._poll_one_host(app.list_hosts()[0])
        self.assertEqual(self.saved(), {})

    def test_the_collector_saves_the_hub_and_announces_it_once_it_is_live(self):
        live = []
        with patch.object(collectors, "sample_once", side_effect=lambda: app.LATEST.update(ts=100, util=9)), \
             patch.object(app, "health_scan", side_effect=lambda: app.HEALTH.update(at=100)), \
             patch.object(app, "bump_fleet", side_effect=lambda: live.append(app.HEALTH["at"])), \
             patch.object(app, "oom_scan"), patch.object(app, "diskio_scan"), patch.object(app, "notify_scan"), \
             patch.object(collectors.time, "sleep", side_effect=_EndOfPass):
            self.assertRaises(_EndOfPass, collectors.collector)
        self.assertEqual(self.saved()["local"]["latest"]["util"], 9)
        self.assertEqual(live, [100])

    def test_at_most_one_write_a_minute_per_host(self):
        newer = {"host": {"cpu": 1}}
        last_readings.save_remote(self.host, REMOTE)
        last_readings.save_remote(self.host, newer)
        self.assertEqual(self.saved()["nas"]["host"]["cpu"], 41)
        last_readings._saved_at["nas"] -= last_readings.SAVE_EVERY
        last_readings.save_remote(self.host, newer)
        self.assertEqual(self.saved()["nas"]["host"]["cpu"], 1)

    def test_hub_waits_for_its_first_full_cycle(self):
        app.LATEST["ts"] = 100
        last_readings.save_local()
        self.assertEqual(self.saved(), {})
        app.HEALTH["at"] = 100
        last_readings.save_local()
        self.assertEqual(set(self.saved()), {"local"})

    def test_nothing_is_written_during_a_restore_or_without_a_data_volume(self):
        for flag in ("_DB_MAINTENANCE", "DB_EPHEMERAL"):
            with patch.object(app, flag, True):
                last_readings.save_remote(self.host, REMOTE)
            self.assertEqual(self.saved(), {}, flag)

    def test_a_failed_save_does_not_raise(self):
        with patch.object(repo, "save_remote", side_effect=ValueError("disk full")):
            last_readings.save_remote(self.host, REMOTE)
        self.assertEqual(self.saved(), {})


if __name__ == "__main__":
    unittest.main()
