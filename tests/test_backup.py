"""Unit tests for database backup and restore (issue #86)."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app
import db_backup


def _seed_db(path):
    conn = sqlite3.connect(path)
    app._apply_schema_migrations(conn)
    conn.execute("INSERT INTO settings(key, value) VALUES('alerts_enabled', '1')")
    conn.execute(
        "INSERT INTO samples(ts,util,mem_used,mem_total,power,temp,cpu,ram_used,ram_total,load1,ctemp) "
        "VALUES(1,0,0,1,0,0,0,0,1,0,0)")
    conn.commit()
    conn.close()


class TestValidateBackup(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.good = os.path.join(self._tmpdir.name, "good.db")
        _seed_db(self.good)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_accepts_homelab_db(self):
        ok, err = db_backup.validate_backup(self.good)
        self.assertTrue(ok, err)
        self.assertIsNone(err)

    def test_rejects_garbage(self):
        bad = os.path.join(self._tmpdir.name, "bad.db")
        with open(bad, "wb") as fh:
            fh.write(b"not a sqlite file" + b"x" * 200)
        ok, err = db_backup.validate_backup(bad)
        self.assertFalse(ok)
        self.assertIn("not a valid SQLite", err)

    def test_rejects_missing_table(self):
        bare = os.path.join(self._tmpdir.name, "bare.db")
        conn = sqlite3.connect(bare)
        conn.execute("CREATE TABLE samples(ts INTEGER PRIMARY KEY)")
        conn.commit()
        conn.close()
        ok, err = db_backup.validate_backup(bare)
        self.assertFalse(ok)
        self.assertIn("missing table", err)

    def test_read_missing_file_returns_error(self):
        ok, err = db_backup.validate_backup(os.path.join(self._tmpdir.name, "nope.db"))
        self.assertFalse(ok)


class TestVacuumInto(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.src = os.path.join(self._tmpdir.name, "src.db")
        self.dst = os.path.join(self._tmpdir.name, "dst.db")
        _seed_db(self.src)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_snapshot_is_valid_backup(self):
        conn = sqlite3.connect(self.src)
        db_backup.vacuum_into(conn, self.dst)
        conn.close()
        ok, err = db_backup.validate_backup(self.dst)
        self.assertTrue(ok, err)
        conn = sqlite3.connect(self.dst)
        row = conn.execute("SELECT value FROM settings WHERE key='alerts_enabled'").fetchone()
        conn.close()
        self.assertEqual(row[0], "1")


class TestReopenDb(unittest.TestCase):
    def test_reopen_db_reconnects(self):
        with patch.object(app, "DB_PATH", ":memory:"):
            app.DB.execute("SELECT 1").fetchone()
            app.reopen_db()
            row = app.DB.execute("SELECT 1").fetchone()
            self.assertEqual(row[0], 1)
        # reopen_db() closed the old connection; open a fresh in-memory DB to restore
        try:
            app.DB.close()
        except Exception:
            pass
        app.DB = app._open_db_connection(":memory:")
        app._apply_schema_migrations(app.DB)
        app.DB_EPHEMERAL = True         # matches the in-memory DB left behind: cost reads follow this flag

class TestBackupApi(unittest.TestCase):
    def test_backup_download_returns_sqlite(self):
        client = app.app.test_client()

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(app, "_data_dir_writable", return_value=True):
                with patch.object(app, "_data_dir", return_value=tmpdir):
                    rv = client.get("/api/backup")

        self.assertEqual(rv.status_code, 200)
        self.assertIn("attachment", rv.headers.get("Content-Disposition", ""))

        payload = rv.get_data()
        self.assertTrue(payload.startswith(db_backup.SQLITE_MAGIC))

    def test_restore_rejects_garbage(self):
        client = app.app.test_client()
        from io import BytesIO

        data = {"backup": (BytesIO(b"not sqlite"), "bad.db")}
        rv = client.post(
            "/api/backup/restore",
            data=data,
            content_type="multipart/form-data",
        )

        self.assertEqual(rv.status_code, 400)
        self.assertFalse(rv.get_json()["ok"])

    def test_app_answers_after_a_restore(self):
        """A real restore, in a process of its own: a freeze can't be undone in
        this one, whose database the other tests share."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env = dict(os.environ, DB_PATH=os.path.join(tmpdir, "gpu.db"),
                       SSH_DIR=os.path.join(tmpdir, "ssh"))
            try:
                done = subprocess.run([sys.executable, "-c", _RESTORE], env=env, cwd=os.path.dirname(app.__file__),
                                      capture_output=True, text=True, timeout=60)
            except subprocess.TimeoutExpired:
                self.fail("the app stopped answering during or after the restore")
        self.assertEqual(done.returncode, 0, done.stderr)


# Backs up a database that has a pending agent approval, and restores it.
_RESTORE = """
import io, os
import app
from backend.agent import maintenance, store

approval, _ = store.approval_propose("run", None, "call", "container.restart", "lab1", {"name": "web"},
                                     "low", None, False, 1, 3600)
client = app.app.test_client()
backup = client.get("/api/backup").get_data()
answer = client.post("/api/backup/restore", data={"backup": (io.BytesIO(backup), "b.db")},
                     content_type="multipart/form-data")
assert answer.status_code == 200, answer.get_data(as_text=True)
assert client.get("/healthz").status_code == 200
assert store.approval_get(approval)["status"] == "expired"
assert [e["kind"] for e in store.admin_log_list()] == ["restore"]
assert not app._DB_MAINTENANCE
with app.LOCK:                      # no other writer can commit for it here
    maintenance.after_restore(app.DB)
    assert not app.DB.in_transaction
os._exit(0)
"""


if __name__ == "__main__":
    unittest.main()
