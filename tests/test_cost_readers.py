"""The cost aggregations should not serialize independent readers (#320)."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock

import app
from backend import db
from backend.db.repos import costs


def test_cost_queries_overlap_on_separate_connections(tmp_path, monkeypatch):
    path = str(tmp_path / "costs.db")
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(app, "DB_PATH", path)
    monkeypatch.setattr(app, "DB_EPHEMERAL", False)
    barrier = Barrier(2)
    readers = []

    def query(*args, conn=None, **kwargs):
        assert conn is not app.DB
        assert conn is db.connection()
        readers.append(conn)
        barrier.wait(timeout=5)
        return []

    monkeypatch.setattr(costs, "power_proc_entity", query)

    def read():
        with app.app.test_request_context("/api/costs/entity?name=test&kind=cpu&range=1h"):
            from backend.api.costs import api_costs_entity
            return api_costs_entity().status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(read) for _ in range(2)]
        assert [job.result() for job in jobs] == [200, 200]
    assert readers[0] is not readers[1]


def test_process_power_fetches_run_one_at_a_time():
    """Fetching many rows in several threads at once is far slower than in turn."""
    start, overlap, count = Barrier(4), Event(), Lock()
    inside = peak = 0

    class Connection:
        def execute(self, *args):
            return self

        def fetchall(self):
            nonlocal inside, peak
            with count:
                inside += 1
                peak = max(peak, inside)
                if inside > 1:
                    overlap.set()
            overlap.wait(timeout=0.2)  # stay here long enough for another thread to come in
            with count:
                inside -= 1
            return []

    def read():
        start.wait(timeout=5)
        return costs.power_proc_since(0, conn=Connection())

    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(read) for _ in range(4)]
        assert [job.result(timeout=10) for job in jobs] == [[]] * 4
    assert peak == 1


def test_ephemeral_history_keeps_the_original_connection(monkeypatch):
    monkeypatch.setattr(app, "DB_EPHEMERAL", True)
    with db.read_snapshot(app) as conn:
        assert conn is app.DB


def test_cost_snapshot_is_stable_and_released_for_restore(tmp_path, monkeypatch):
    from contextlib import closing
    from threading import Event

    path = str(tmp_path / "history.db")
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(app, "DB_PATH", path)
    monkeypatch.setattr(app, "DB_EPHEMERAL", False)
    started = Event()

    def restore():
        started.set()
        with db.pause_readers():
            return True

    with closing(db._open_db_connection(path)) as writer, ThreadPoolExecutor(1) as pool:
        writer.execute("CREATE TABLE samples (watts INTEGER)")
        with db.read_snapshot(app) as reader:
            assert reader.execute("SELECT * FROM samples").fetchall() == []
            writer.execute("INSERT INTO samples VALUES (42)")
            writer.commit()
            assert reader.execute("SELECT * FROM samples").fetchall() == []
            job = pool.submit(restore)
            assert started.wait(timeout=5)
            assert not job.done()
        assert job.result(timeout=5)
        with db.read_snapshot(app) as reader:
            assert reader.execute("SELECT * FROM samples").fetchall() == [(42,)]
