"""Pin the clock of one module for tests that read hourly rollups.

/api/costs integrates samples_1h / host_samples_1h, whose rows are stamped with
the start of their hour, over [now - span, now]. Fixtures written at
`time.time() - 100` land in the previous hour's row when the suite runs in the
first ~100 s after a full hour, and that row starts before `now - 1h`, so a
range=1h request found nothing (nightly arm64 run, 2026-12-05 12:00 UTC).
"""
import time
from unittest.mock import patch


def mid_hour_now():
    """Half past the current hour: `now - 100` is in the same hourly row as `now`."""
    return (int(time.time()) // 3600) * 3600 + 1800


class _FrozenTime:
    """Stands in for the `time` module: time() is fixed, the rest is the real module."""

    def __init__(self, now):
        self._now = now

    def time(self):
        return float(self._now)

    def __getattr__(self, name):
        return getattr(time, name)


def freeze_module_clock(test, module, now):
    """Make `module.time.time()` return `now` for this test only (not the global
    time.time, which background threads and Flask also use)."""
    p = patch(f"{module}.time", _FrozenTime(now))
    p.start()
    test.addCleanup(p.stop)
