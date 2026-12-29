"""From a checkout run python - < tests/bench_cost_readers.py on a four-core host."""
import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter
from unittest.mock import patch

with TemporaryDirectory() as tmp:
    os.environ.update(DB_PATH=tmp + "/history.db", SSH_DIR=tmp + "/ssh")
    import app
    from backend.api.costs import api_costs

    assert not app.DB_EPHEMERAL
    with app.DB:
        app.DB.execute("INSERT INTO samples_1h(ts,power,cnt,wsec) VALUES(1699999200,150,1,1500)")
        app.DB.executemany(
            "INSERT INTO power_proc(ts,kind,name,watts,interval_sec) VALUES(?,?,?,?,?)",
            ((1700000000 + i * 10, "proc", "worker", 150, 10) for i in range(60000)),
        )

    def request(start=None):
        with app.app.test_request_context(url):
            if start is not None:
                start.wait(timeout=15)
            before = perf_counter()
            response = api_costs()
            duration = perf_counter() - before
            assert response.status_code == 200
            assert response.get_json()["breakdown"][0]["energy_kwh"] == 25
            return response.data, round(duration, 3)

    failures = []
    with patch("time.time", return_value=1700600000), ThreadPoolExecutor(max_workers=4) as pool:
        for url in ("/api/costs?range=7d", "/api/costs?range=7d&host=all"):
            expected, _ = request()
            print(url, hashlib.sha256(expected).hexdigest())
            slow = 0
            for trial in range(2):
                before = perf_counter()
                for _ in range(4):
                    assert request()[0] == expected
                serial = perf_counter() - before
                print("serial4", round(serial, 3))
                for count in (1, 2, 4):
                    start = Barrier(count + 1)
                    jobs = [pool.submit(request, start) for _ in range(count)]
                    before = perf_counter()
                    start.wait(timeout=15)
                    results = [job.result() for job in jobs]
                    elapsed = perf_counter() - before
                    assert all(data == expected for data, _ in results)
                    print(count, round(elapsed, 3), [t for _, t in results], flush=True)
                slow += elapsed > 3 * serial
            if slow == 2:
                failures.append(url)
    if failures:
        raise SystemExit(f"Four overlapping scans took >3x serial time twice: {failures}")
