"""What the agent reads about one host and its containers (#388, #389):
get_host keeps the security/update facts ahead of the long lists, so the
result cap never cuts them off, and the hub's container uptime comes from
StartedAt instead of Docker's rounded "Up 2 weeks"."""
import json
import os
import sys
import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
import app  # noqa: E402
import homelab_client as hc  # noqa: E402
from backend.agent import toolbox  # noqa: E402

CID = "a" * 64
DAY = 86400


class TestHostDetailOrder(unittest.TestCase):
    def test_update_facts_survive_the_result_cap(self):
        containers = [{"id": "%064d" % i, "name": "service-%d" % i, "image": "registry.example/image-%d:latest" % i,
                       "state": "running", "status": "Up 2 weeks", "ports": ""} for i in range(120)]
        payload = {"name": "lab2", "online": True, "at": 1, "host": {
            "cpu": 3, "docker": {"available": True, "containers": containers},
            "os": {"pretty": "Debian"}, "sec": {"reboot_required": True, "updates": {"pending": 7}},
            "systemd": {"services": []}}}
        # The API answers with sorted keys (Flask's default), so `docker` comes
        # before `sec` whatever order the probe wrote them in.
        api = json.loads(json.dumps(payload, sort_keys=True))
        with patch.object(hc, "_get", return_value=api):
            data = hc.get_host("lab2")
        self.assertEqual(data["host"], payload["host"])          # nothing lost, only reordered
        text = toolbox.wrap("get_host", data)
        self.assertIn("[truncated:", text)                       # the case the issue is about
        self.assertIn('"reboot_required": true', text)
        self.assertIn('"pending": 7', text)
        self.assertEqual(list(data["host"])[-1], "docker")


class TestLaunchpadApps(unittest.TestCase):
    PINS = {"shortcuts": [{"name": "Chess", "url": "http://hub:8800", "icon": "", "group": "", "host": "", "container": "chess"},
                          {"name": "Notes", "url": "http://lab2:80", "icon": "", "group": "", "host": "lab2", "container": ""}]}

    def _get(self, path):
        return {"/api/fleet": {"hosts": []}, "/api/shortcuts": self.PINS}.get(path, {})

    def test_list_hosts_names_the_pinned_apps(self):
        with patch.object(hc, "_get", side_effect=self._get):
            self.assertEqual(hc.list_hosts()["launchpad"], [
                {"name": "Chess", "url": "http://hub:8800", "container": "chess"},
                {"name": "Notes", "url": "http://lab2:80", "host": "lab2"}])

    def test_the_agent_is_told_them_up_front(self):
        from backend.agent import ports, prompts
        with patch("app.get_settings", return_value={"home_shortcuts": json.dumps(self.PINS["shortcuts"])}):
            apps = ports.launchpad_apps()
        kw = dict(hosts=["local"], modes={}, rules={}, run_mode="act", attended=True)
        self.assertIn("- Chess: http://hub:8800", prompts.build(apps=apps, **kw))
        self.assertNotIn("pinned to the Launchpad (name", prompts.build(**kw))

    def test_no_pins_no_field(self):
        with patch.object(hc, "_get", side_effect=lambda p: {}):
            self.assertNotIn("launchpad", hc.list_hosts())

    def test_apps_of_a_host_that_is_off_stay_hidden(self):
        scope = SimpleNamespace(off_hosts=lambda: {"lab2"}, visible=lambda h: True)
        with patch.object(hc, "_get", side_effect=self._get), patch.object(toolbox, "install_transport"), \
                patch.object(toolbox, "client", return_value=hc):
            ok, text = toolbox.call_read(scope, "list_hosts", {})
        self.assertTrue(ok)
        self.assertIn("http://hub:8800", text)
        self.assertNotIn("http://lab2:80", text)


class TestHubContainerUptime(unittest.TestCase):
    def setUp(self):
        app._docker_enrich.update(data={}, at=0)
        self.addCleanup(app._docker_enrich.update, data={}, at=0)

    def _collect(self, status, started):
        def docker(path):
            if path.startswith("/containers/json"):
                return json.dumps([{"Id": CID, "Names": ["/web"], "State": "running", "Status": status}]).encode()
            if path.endswith("/json"):
                if started is None:
                    raise OSError("inspect failed")
                return json.dumps({"State": {"StartedAt": started}}).encode()
            return b"{}"
        with patch.object(app, "_docker", side_effect=docker), \
             patch.object(app, "ENABLE_CONTROLS", False), \
             patch.object(app, "_maybe_refresh_docker_disk"):
            return app.collect_docker()["containers"][0]["uptime_s"]

    @staticmethod
    def _iso(ts):
        return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + ".123456789Z"

    def test_uptime_is_exact(self):
        up = self._collect("Up 2 weeks", self._iso(time.time() - 17 * DAY))
        self.assertAlmostEqual(up, 17 * DAY, delta=5)

    def test_falls_back_to_the_status_text(self):
        self.assertEqual(self._collect("Up 2 weeks", None), 14 * DAY)
        app._docker_enrich.update(data={}, at=0)
        self.assertEqual(self._collect("Up 2 weeks", "0001-01-01T00:00:00Z"), 14 * DAY)

    def test_restart_shows_before_the_next_inspect(self):
        self._collect("Up 2 weeks", self._iso(time.time() - 17 * DAY))
        app._docker_enrich["at"] = time.time() - 20               # inspected 20 s ago, cache still valid
        self.assertEqual(self._collect("Up 5 seconds", None), 5)  # restarted since


if __name__ == "__main__":
    unittest.main()
