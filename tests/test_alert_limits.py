"""User-set alert limits (#304): RAM on every host, and the free-VRAM limit
behind the VRAM pressure alert. Blank keeps today's behaviour for both."""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _ram(pct, total=16000):
    return {"ram_total": total, "ram_used": total * pct / 100}


def _remote(host, online=True):
    return {"data": {"host": host}, "at": int(time.time()) if online else 100, "window": 60}


class _LimitCase(unittest.TestCase):
    """Runs the real _emit/_clear edge logic; only the outbound send is faked."""

    def setUp(self):
        import app
        from backend import notify
        self.app, self.notify = app, notify
        self.settings = {"alerts_enabled": "1", "webhook_url": "http://example.invalid",
                         "ram_alert_pct": "80", "ram_sustain_s": "0"}
        self.sent = []
        self.clock = 1_000_000
        for target, name, new in (
                (app, "HEALTH", {}),
                (app, "get_settings", lambda: self.settings),
                (app, "get_notification_rules", lambda: []),
                (notify, "dispatch_alert",
                 lambda s, level, title, detail, host=None: self.sent.append((level, title, detail)) or []),
                (app, "dispatch_alert",
                 lambda s, level, title, detail, host=None: self.sent.append((level, title, detail)) or []),
                (app, "notify_uptime", lambda s: None)):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self._forget)
        self._forget()

    def _forget(self):
        for key in [k for k in self.app._NOTIFIED if k.startswith(("ram:", "gpu:vram_pressure", "host:"))]:
            self.app._clear(key)
        for key in [k for k in self.notify._GPU_SINCE if k.startswith("ram:")]:
            self.notify._GPU_SINCE.pop(key)

    def scan(self, hub=None, after=10, latest=None, **remotes):
        """One notify_scan `after` seconds later; returns the RAM and
        VRAM titles it sent (an offline host has an alert of its own)."""
        self.clock += after
        before = len(self.sent)
        # Only the RAM clock is faked, so _host_is_online keeps real time.
        clock = mock.Mock(wraps=time, **{"time.return_value": self.clock})
        with mock.patch.object(self.app, "LATEST", {"host": hub or {}, **(latest or {})}), \
             mock.patch.dict(self.app.HOST_DATA, remotes, clear=True), \
             mock.patch.object(self.notify, "time", clock):
            self.notify.notify_scan()
        return [t for _, t, _ in self.sent[before:] if "RAM" in t]


class TestRamLimit(_LimitCase):
    def test_off_until_a_limit_is_set(self):
        for blank in ("", "  ", None):
            self.settings["ram_alert_pct"] = blank
            self.assertEqual(self.scan(_ram(99), vader=_remote(_ram(99))), [])

    def test_hub_and_remote_alert_separately(self):
        self.assertEqual(self.scan(_ram(85), vader=_remote(_ram(96))),
                         ["🟠 RAM at 85%", "🔴 vader: RAM at 96%"])
        self.assertEqual([level for level, _, _ in self.sent], ["warning", "critical"])
        self.assertEqual(self.sent[0][2], "13.3 GB / 15.6 GB used (85%). Your limit is 80%.")

    def test_one_alert_per_crossing(self):
        self.assertEqual(len(self.scan(_ram(80))), 1)
        self.assertEqual(self.scan(_ram(90)), [])
        self.assertEqual(self.scan(_ram(78)), [])      # just under: still the same crossing
        self.assertEqual(self.scan(_ram(81)), [])
        self.assertEqual(self.scan(_ram(70)), [])      # recovered
        self.assertEqual(len(self.scan(_ram(81))), 1)

    def test_must_last_the_sustain_time_without_a_break(self):
        self.settings["ram_sustain_s"] = "60"
        self.assertEqual(self.scan(_ram(90)), [])
        self.assertEqual(self.scan(_ram(90), after=50), [])
        self.assertEqual(self.scan(_ram(50)), [])
        self.assertEqual(self.scan(_ram(90)), [])
        self.assertEqual(self.scan(_ram(90), after=59), [])
        self.assertEqual(len(self.scan(_ram(90), after=1)), 1)

    def test_offline_or_unreadable_host_is_not_judged(self):
        self.settings["ram_sustain_s"] = "60"
        high = _remote(_ram(90))
        self.scan(vader=high)
        self.assertEqual(self.scan(after=100, vader=_remote(_ram(90), online=False)), [])
        # Back after a gap: the time it was away doesn't count.
        self.assertEqual(self.scan(vader=high), [])
        self.assertEqual(len(self.scan(after=60, vader=high)), 1)
        # A failed read is not a recovery, so it doesn't alert a second time.
        for gone in ({}, {"ram_total": 0, "ram_used": 0}, {"ram_total": None}):
            self.assertEqual(self.scan(vader=_remote(gone)), [])
        self.scan(vader=high)
        self.assertEqual(self.scan(after=60, vader=high), [])
        self.assertEqual(self.scan(vader={"error": "timeout"}), [])

    def test_switching_off_and_on_starts_fresh(self):
        self.assertEqual(len(self.scan(_ram(90))), 1)
        self.settings["ram_alert_pct"] = ""
        self.assertEqual(self.scan(_ram(90)), [])
        self.settings["ram_alert_pct"] = "85"
        self.assertEqual(len(self.scan(_ram(90))), 1)


class TestFreeVramLimit(_LimitCase):
    GPU = {"mem_total": 24000, "mem_used": 21000}      # 3000 MB free

    def pressure(self, limit):
        self._forget()
        self.settings["gpu_vram_free_alert_mb"] = limit
        return len(self.scan(latest=self.GPU, vader=_remote({"gpu": self.GPU})))

    def test_limit_applies_to_hub_and_remotes(self):
        self.assertEqual(self.pressure("4000"), 2)
        self.assertEqual(self.pressure("3000"), 0)

    def test_blank_keeps_the_environment_value(self):
        with mock.patch.object(self.app, "PRESSURE_MB", 2048):
            self.assertEqual(self.pressure(""), 0)
        with mock.patch.object(self.app, "PRESSURE_MB", 4000):
            self.assertEqual(self.pressure(""), 2)

    def test_zero_turns_it_off(self):
        with mock.patch.object(self.app, "PRESSURE_MB", 4000):
            self.assertEqual(self.pressure("0"), 0)


class TestSavingLimits(unittest.TestCase):
    KEYS = ("disk_alert_pct", "ram_alert_pct", "ram_sustain_s", "gpu_vram_free_alert_mb")

    def setUp(self):
        import app
        self.app = app
        saved = {k: app.get_settings()[k] for k in self.KEYS}
        self.addCleanup(app.save_settings, saved)
        # The login gate has its own tests; this one is about the values.
        from flask import Flask
        from backend.api.system import bp
        web = Flask(__name__)
        web.register_blueprint(bp)
        self.client = web.test_client()

    def post(self, **body):
        return self.client.post("/api/settings", json=body)

    def test_unusable_values_are_refused_and_not_saved(self):
        self.post(disk_alert_pct="90", ram_alert_pct="80")
        for body in ({"disk_alert_pct": "ninety"}, {"disk_alert_pct": "101"}, {"disk_alert_pct": "-1"},
                     {"ram_alert_pct": "85.5"}, {"ram_alert_pct": "0"}, {"ram_alert_pct": "101"},
                     {"ram_alert_pct": True}, {"ram_alert_pct": [80]}, {"ram_sustain_s": "-5"},
                     {"ram_sustain_s": "3601"}, {"gpu_vram_free_alert_mb": "2 GB"},
                     {"gpu_vram_free_alert_mb": "-1"}):
            r = self.post(**body)
            self.assertEqual(r.status_code, 400, body)
            self.assertIn("must be", r.get_json()["error"])
        s = self.app.get_settings()
        self.assertEqual((s["disk_alert_pct"], s["ram_alert_pct"]), ("90", "80"))

    def test_usable_values_are_saved(self):
        for body in ({"disk_alert_pct": "85", "ram_alert_pct": "100", "gpu_vram_free_alert_mb": "0"},
                     {"disk_alert_pct": 70, "ram_alert_pct": 10},      # JSON numbers
                     {"disk_alert_pct": "", "ram_alert_pct": "", "gpu_vram_free_alert_mb": ""},
                     {"disk_alert_pct": None, "ram_alert_pct": None}):
            self.assertEqual(self.post(**body).status_code, 200, body)
            s = self.app.get_settings()
            self.assertEqual({k: s[k] for k in body}, {k: "" if v is None else str(v) for k, v in body.items()})


if __name__ == "__main__":
    unittest.main()
