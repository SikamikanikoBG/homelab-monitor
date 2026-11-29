"""Per-target AI probe scheduling and exponential backoff (#371)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backend import collectors, probes  # noqa: E402


class TestProbeBackoff(unittest.TestCase):
    CUSTOM = {"name": "lm", "host": "10.0.0.9", "port": 1234, "provider": "vllm"}

    def setUp(self):
        with collectors._AI_PROBE_CACHE_LOCK:
            collectors._AI_PROBE_CACHE.clear()
        probes._PROBE_DOWN.clear()

    def tearDown(self):
        with collectors._AI_PROBE_CACHE_LOCK:
            collectors._AI_PROBE_CACHE.clear()
        probes._PROBE_DOWN.clear()

    def test_custom_probe_uses_ui_inventory_interval(self):
        calls = []

        def healthy(desc):
            calls.append(desc["name"])
            return [("model", None, None, None)]

        first = collectors._probe_ai_server(
            self.CUSTOM, healthy, now=0, base_interval=15)
        cached = collectors._probe_ai_server(
            self.CUSTOM, healthy, now=14, base_interval=15)
        refreshed = collectors._probe_ai_server(
            self.CUSTOM, healthy, now=15, base_interval=15)

        self.assertEqual(first, [("model", None, None, None)])
        self.assertEqual(cached, first)
        self.assertEqual(refreshed, first)
        self.assertEqual(calls, ["lm", "lm"])

    def test_failures_back_off_exponentially_and_respect_cap(self):
        calls = []
        key = probes.probe_state_key(self.CUSTOM)

        def refuse(desc):
            calls.append(desc["name"])
            probes._PROBE_DOWN.add(key)
            return []

        for at, expected_calls in (
            (0, 1), (14, 1), (15, 2), (44, 2), (45, 3),
            (104, 3), (105, 4), (164, 4), (165, 5), (224, 5),
        ):
            collectors._probe_ai_server(
                self.CUSTOM, refuse, now=at, base_interval=15, max_backoff=60)
            self.assertEqual(len(calls), expected_calls, "unexpected probe at t=%s" % at)

        state = collectors._AI_PROBE_CACHE[key]
        self.assertEqual(state["failures"], 5)
        self.assertEqual(state["next_at"], 225)

    def test_recovery_resets_backoff_and_manual_success_releases_wait(self):
        calls = []
        key = probes.probe_state_key(self.CUSTOM)

        def refuse(desc):
            calls.append("down")
            probes._PROBE_DOWN.add(key)
            return []

        def healthy(desc):
            calls.append("up")
            probes._PROBE_DOWN.discard(key)
            return [("model", None, None, None)]

        collectors._probe_ai_server(self.CUSTOM, refuse, now=0, base_interval=15)
        # The explicit Test endpoint can prove recovery before the backoff expires.
        probes._PROBE_DOWN.discard(key)
        rows = collectors._probe_ai_server(self.CUSTOM, healthy, now=5, base_interval=15)
        self.assertEqual(rows, [("model", None, None, None)])
        self.assertEqual(calls, ["down", "up"])
        self.assertEqual(collectors._AI_PROBE_CACHE[key]["failures"], 0)
        self.assertEqual(collectors._AI_PROBE_CACHE[key]["next_at"], 20)

    def test_wyoming_uses_its_inner_probe_failure_key(self):
        desc = {"name": "wyoming-piper", "image": "wyoming-piper",
                "ip": "10.0.0.8"}
        key = probes.probe_state_key(desc)
        self.assertEqual(key, ("wyoming", "10.0.0.8"))
        probes._PROBE_DOWN.add(key)
        self.assertTrue(probes.probe_is_down(desc))

    def test_removed_targets_are_pruned(self):
        key = probes.probe_state_key(self.CUSTOM)
        collectors._AI_PROBE_CACHE[key] = {
            "rows": [], "failures": 1, "next_at": 100,
        }
        collectors._prune_ai_probe_cache([])
        self.assertNotIn(key, collectors._AI_PROBE_CACHE)


if __name__ == "__main__":
    unittest.main()
