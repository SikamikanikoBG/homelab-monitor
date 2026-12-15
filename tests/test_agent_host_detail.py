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
