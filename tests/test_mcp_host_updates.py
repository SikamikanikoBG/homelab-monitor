"""Compact fleet results used by the built-in update report."""
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "host_updates_test_client", Path(__file__).resolve().parents[1] / "mcp" / "homelab_client.py"
)
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


class TestHostUpdateSummary(unittest.TestCase):
    def test_fleet_preserves_per_host_counts_and_explicit_reboot_states(self):
        rows = [
            {"name": "local", "is_local": True, "online": True,
             "host": {"sec": {"updates": {"count": 0}, "reboot_required": False}}},
            {"name": "lab", "online": True,
             "host": {"docker": {"containers": [{"name": "worker"}] * 40},
                      "sec": {"updates": {"count": 3}, "reboot_required": True}}},
            {"name": "unknown", "online": True,
             "host": {"sec": {"updates": {"count": None, "security": 2},
                              "reboot_required": None}}},
        ]
        with patch.object(client, "_get", return_value={"hosts": rows}), \
                patch.object(client, "_try_get", return_value={}):
            by_host = {row["name"]: row["vitals"] for row in client.list_hosts()["hosts"]}

        self.assertEqual(by_host["local"]["updates_pending"], 0)
        self.assertIs(by_host["local"]["reboot_required"], False)
        self.assertEqual(by_host["lab"]["updates_pending"], 3)
        self.assertIs(by_host["lab"]["reboot_required"], True)
        self.assertNotIn("updates_pending", by_host["unknown"])
        self.assertNotIn("reboot_required", by_host["unknown"])

    def test_legacy_reboot_hint_and_upgrade_remain_visible(self):
        vitals = client._host_summary({
            "reboot_pending": True, "os_upgrade": {"new_release": "next"},
        })
        self.assertIs(vitals["reboot_required"], True)
        self.assertEqual(vitals["os_upgrade"], {"new_release": "next"})
        self.assertNotIn("updates_pending", vitals)


if __name__ == "__main__":
    unittest.main()
