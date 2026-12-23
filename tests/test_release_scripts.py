"""The release scripts read and bump VERSION where the app keeps it.

#392 moved VERSION from app.py into version.py; scripts/release.py and
scripts/check_release_ready.py still looked in app.py, so every release
(manual bump + Release Validate on main) would have failed.
"""
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CHANGELOG = """# Changelog

## [Unreleased] — `next`

## [1.2.3](https://example.invalid/releases/tag/v1.2.3) — 2026-01-01 · **Title**
- something
"""


class ReleaseScriptsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "scripts").mkdir()
        for name in ("release.py", "check_release_ready.py"):
            shutil.copy(ROOT / "scripts" / name, self.tmp / "scripts" / name)
        (self.tmp / "version.py").write_text('"""Version."""\n\nVERSION = "1.2.3"\n')
        (self.tmp / "CHANGELOG.md").write_text(CHANGELOG)

    def test_app_reads_version_py(self):
        # Guard the premise: if VERSION moves again, these scripts must follow.
        self.assertIn("from version import VERSION", (ROOT / "app.py").read_text())

    def test_check_release_ready_reads_version_py(self):
        res = subprocess.run(
            [sys.executable, str(self.tmp / "scripts" / "check_release_ready.py")],
            capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"},
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("v1.2.3", res.stdout)

    def test_check_release_ready_catches_mismatch(self):
        (self.tmp / "version.py").write_text('VERSION = "1.2.4"\n')
        res = subprocess.run(
            [sys.executable, str(self.tmp / "scripts" / "check_release_ready.py")],
            capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"},
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("1.2.4", res.stderr)

    def test_release_bumps_version_py(self):
        spec = importlib.util.spec_from_file_location("release_under_test", self.tmp / "scripts" / "release.py")
        release = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release)
        old, text = release.bump_version_text("1.3.0")
        self.assertEqual(old, "1.2.3")
        self.assertIn('VERSION = "1.3.0"', text)
        self.assertIn('"""Version."""', text)


if __name__ == "__main__":
    unittest.main()
