"""?since= / ?until= on every endpoint the dashboard's range selector drives (#335).

Each test seeds one row before the window, one inside it and one after it, so a
query that forgot either bound reports a value it must not.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app
from snapshot_helper import FROZEN_TS as NOW, frozen_time
from backend.db.repos import gpu_samples as gpu_repo, host_samples as hs_repo

DAY = 86400
HOUR = 3600
SINCE, UNTIL = NOW - 2 * DAY, NOW - 2 * DAY + 2 * HOUR      # a two-hour window, two days ago
BEFORE, INSIDE, AFTER = SINCE - HOUR, SINCE + HOUR, UNTIL    # `until` itself is outside
EXACT = f"since={SINCE}&until={UNTIL}"

TABLES = ("samples", "samples_1h", "net_samples", "proc", "models", "edges", "events", "disk_io_samples",
          "power_proc", "gpu_samples", "gpu_samples_1h", "host_samples", "host_samples_1h", "runs", "settings")


class WindowCase(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()
        self._clean()
        self.addCleanup(self._clean)

    def _clean(self):
        with app.LOCK:
            for t in TABLES:
                app.DB.execute(f"DELETE FROM {t}")
            app.DB.commit()

    def seed(self, sql, rows):
        with app.LOCK:
            app.DB.executemany(sql, rows)
            app.DB.commit()

    def get(self, url, status=200):
        with frozen_time():
            r = self.client.get(url)
        self.assertEqual(r.status_code, status, r.get_data(as_text=True)[:300])
        return r.get_json()


class TestParsing(WindowCase):
    def window(self, query, default="6h"):
        with frozen_time(), app.app.test_request_context("/?" + query):
            return app.time_window(app.request.args, default)

    def test_a_preset_ends_now_and_stays_open(self):
        w = self.window("range=1h")
        self.assertEqual(w, ("1h", NOW - HOUR, app.NO_END, NOW, NOW - HOUR))

    def test_an_unknown_range_uses_the_default(self):
        self.assertEqual(self.window("range=9y")[:2], ("6h", NOW - 6 * HOUR))

    def test_until_moves_the_end_of_a_preset(self):
        w = self.window(f"range=1h&until={UNTIL}")
        self.assertEqual((w.range, w.since, w.until, w.end), ("1h", UNTIL - HOUR, UNTIL, UNTIL))

    def test_since_and_until_are_an_exact_window(self):
        w = self.window(EXACT)
        self.assertEqual((w.range, w.since, w.until, w.end), ("custom", SINCE, UNTIL, UNTIL))

    def test_since_alone_runs_until_now(self):
        w = self.window(f"since={SINCE}")
        self.assertEqual((w.since, w.until, w.end), (SINCE, app.NO_END, NOW))

    def test_a_future_end_does_not_stretch_the_buckets(self):
        self.assertEqual(self.window(f"since={SINCE}&until={NOW + DAY}").end, NOW)

    def test_all_leaves_the_start_to_the_table(self):
        w = self.window(f"range=all&until={UNTIL}")
        self.assertEqual((w.range, w.since, w.hour_since, w.until), ("all", None, None, UNTIL))

    def test_only_an_exact_window_reaches_back_to_the_hour(self):
        self.assertEqual(self.window(f"since={SINCE + 600}&until={UNTIL}").hour_since, SINCE)
        self.assertEqual(self.window(f"range=1h&until={UNTIL + 600}").hour_since, UNTIL - HOUR)

    def test_junk_is_refused_by_every_endpoint(self):
        for path in ("data", "network", "cost", "costs", "costs?host=box", "costs/entity", "sessions",
                     "models/hof", "runs", "host_history", "gpu/history", "gpu/attribution"):
            url = f"/api/{path}{'&' if '?' in path else '?'}"
            for bad in ("since=x", "until=", f"since={UNTIL}&until={SINCE}", f"since={SINCE}&until={SINCE}",
                        "since=-5", "until=99999999999999999999"):
                with self.subTest(path=path, bad=bad):
                    self.assertIn("error", self.get(url + bad, 400))


class TestHubEndpoints(WindowCase):
    def seed_samples(self, *rows):
        self.seed("INSERT INTO samples(ts,util,mem_used,mem_total,power,temp,cpu,ram_used,ram_total,load1,ctemp,interval_sec)"
                  " VALUES(?,?,1000,24000,?,60,?,8000,16000,1,50,10)", rows)

    def seed_hourly(self, *rows):
        self.seed("INSERT INTO samples_1h(ts,util,mem_used,mem_total,power,temp,cpu,ram_used,ram_total,load1,ctemp,cnt,wsec)"
                  " VALUES(?,?,1000,24000,?,60,?,8000,16000,1,50,360,3600000)", rows)

    def test_data(self):
        three = (BEFORE, INSIDE, AFTER)
        self.seed_samples(*((t, u, 100, u) for t, u in zip(three, (11, 22, 33))))
        self.seed("INSERT INTO proc(ts,service,mem,host) VALUES(?,?,500,'local')", zip(three, "abc"))
        self.seed("INSERT INTO models(ts,service,model,vram,ram) VALUES(?,?,'m',500,0)", zip(three, "abc"))
        self.seed("INSERT INTO edges(ts,caller,server,conns) VALUES(?,'cli',?,1)", zip(three, "abc"))
        self.seed("INSERT INTO events(ts,service,kind,detail) VALUES(?,?,'x','')", zip(three, "abc"))
        self.seed("INSERT INTO disk_io_samples(ts,device,read_mb_s,write_mb_s,util_pct) VALUES(?,?,1,1,1)",
                  zip(three, "abc"))
        d = self.get("/api/data?" + EXACT)
        self.assertEqual((d["range"], d["bucket_sec"]), ("custom", 20))
        self.assertEqual(d["total"]["util"], [22])
        self.assertEqual(list(d["services"]), ["b"])
        self.assertEqual(list(d["disk_io"]), ["b"])
        self.assertEqual([(s["service"], s["present"]) for s in d["summary"]], [("b", 100)])
        self.assertEqual([(m["service"], m["runs"], [c["caller"] for c in m["used_by"]]) for m in d["model_summary"]],
                         [("b", 1, ["cli"])])
        self.assertEqual([c["server"] for c in d["callers"]], ["b"])
        self.assertEqual([e["service"] for e in d["events"]], ["b"])

    def test_data_older_than_the_raw_samples_comes_from_the_rollup(self):
        self.seed_samples((NOW - HOUR, 99, 100, 99))
        self.seed_hourly((BEFORE, 11, 100, 11), (SINCE, 22, 100, 22), (NOW - HOUR, 99, 100, 99))
        # Forty minutes inside one hour: that hour's row is stamped before the window opens.
        d = self.get(f"/api/data?since={SINCE + 600}&until={SINCE + 3000}")
        self.assertEqual((d["labels"], d["total"]["util"], d["bucket_sec"]), ([SINCE], [22], 3600))
        # Once every raw row is gone the rollup still answers.
        self.seed("DELETE FROM samples WHERE ts>?", [(0,)])
        self.assertEqual(self.get("/api/data?" + EXACT)["total"]["util"], [22])

    def test_data_all_reaches_the_first_rollup_row(self):
        self.seed_samples((NOW - HOUR, 99, 100, 99))
        self.seed_hourly((BEFORE, 11, 100, 11), (NOW - HOUR, 99, 100, 99))
        self.assertEqual(self.get("/api/data?range=all")["total"]["util"], [11, 99])

    def test_data_stays_on_raw_samples_while_they_cover_the_window(self):
        self.seed_samples((SINCE + 10, 20, 100, 1), (INSIDE, 40, 100, 1))
        self.seed_hourly((SINCE, 20, 100, 1), (INSIDE, 40, 100, 1))
        self.assertEqual(self.get("/api/data?" + EXACT)["bucket_sec"], 20)
        self.assertEqual(self.get(f"/api/data?range=1h&until={UNTIL}")["total"]["util"], [40])

    def test_data_with_no_history_at_all(self):
        self.assertEqual(self.get("/api/data?range=all")["labels"], [])

    def test_network_rates_are_the_windows_and_now_stays_now(self):
        rows = []
        for start, per_sec in ((SINCE, 100), (NOW - 20, 7)):
            rows += [(start + i * 10, nic, i * 10 * per_sec, i * 10 * per_sec * 2)
                     for i in range(3) for nic in ("eth0", "@web")]
        self.seed("INSERT INTO net_samples(ts,iface,bytes_in,bytes_out) VALUES(?,?,?,?)", rows)
        d = self.get("/api/network?" + EXACT)
        self.assertEqual(d["ifaces"][0]["in"], [100, 100])
        self.assertEqual([(t["name"], t["bytes_in"]) for t in d["talkers"]], [("web", 2000)])
        self.assertEqual(d["current"], {"in": 7, "out": 14})

    def test_cost_series_single_and_dual_tariff(self):
        self.seed_hourly(*((t, 1, 1000, 1) for t in (BEFORE, INSIDE, AFTER)))    # 1 kWh each
        for extra in ((), (("tariff_mode", "dual"), ("kwh_price_night", "2"))):
            with self.subTest(extra=extra):
                self.seed("INSERT OR REPLACE INTO settings VALUES(?,?)", (("kwh_price", "2"),) + extra)
                s = self.get("/api/cost?" + EXACT)["series"]
                self.assertEqual((len(s["labels"]), s["cost_cum"]), (1, [2.0]))

    def test_costs_count_the_hours_the_window_touches(self):
        self.seed("INSERT INTO settings VALUES(?,?)", [("kwh_price", "2")])
        self.seed_hourly(*((t, 1, 1000, 1) for t in (BEFORE, SINCE, INSIDE, AFTER)))
        self.seed("INSERT INTO power_proc(ts,kind,name,watts,interval_sec) VALUES(?,'gpu',?,720,10)",
                  zip((BEFORE, INSIDE, AFTER), "abc"))
        d = self.get("/api/costs?" + EXACT)
        self.assertEqual(d["machines"][0]["energy_kwh"]["gpu"], 2.0)
        self.assertEqual(d["machines"][0]["cost_range"], 4.0)
        self.assertEqual(len(d["components"]["labels"]), 2)
        # 720 W for 10 s, averaged over the two hours asked for and not over two days
        self.assertEqual([(b["name"], b["avg_w"]) for b in d["breakdown"]], [("b", 1)])
        half = self.get(f"/api/costs?since={INSIDE + 600}&until={INSIDE + 2400}")
        self.assertEqual(half["machines"][0]["energy_kwh"]["gpu"], 1.0)

    def test_costs_entity(self):
        self.seed("INSERT INTO power_proc(ts,kind,name,watts,interval_sec) VALUES(?,'gpu','p',?,10)",
                  ((BEFORE, 11), (INSIDE, 22), (AFTER, 33)))
        self.seed("INSERT INTO proc(ts,service,mem,host) VALUES(?,'p',?,'local')",
                  ((BEFORE, 900), (INSIDE, 500), (AFTER, 800)))
        d = self.get("/api/costs/entity?name=p&kind=gpu&" + EXACT)
        self.assertEqual((d["series"]["watts"], d["resources"]["gpu_vram_peak_mb"]), ([22], 500))

    def test_sessions(self):
        for start, util in ((BEFORE, 50), (INSIDE, 60), (AFTER, 70)):
            self.seed_samples((start, util, 100, 1), (start + 10, util, 100, 1))
        self.assertEqual([s["peak_util"] for s in self.get("/api/sessions?" + EXACT)["sessions"]], [60])

    def test_models_hof(self):
        self.seed("INSERT INTO models(ts,service,model,vram,ram,interval_sec) VALUES(?,'s',?,500,0,10)",
                  zip((BEFORE, INSIDE, AFTER), "abc"))
        d = self.get("/api/models/hof?" + EXACT)
        self.assertEqual((d["range"], [m["model"] for m in d["models"]]), ("custom", ["b"]))

    def test_runs_that_were_active_in_the_window(self):
        self.seed("INSERT INTO runs(id,name,source,status,started_at,ended_at,created_at) VALUES(?,?,'api','finished',?,?,0)",
                  (("a", "a", BEFORE - 60, BEFORE), ("b", "b", BEFORE, INSIDE), ("c", "c", AFTER + 60, AFTER + 90)))
        self.assertEqual([r["id"] for r in self.get("/api/runs?" + EXACT)["runs"]], ["b"])


class TestPerHostEndpoints(WindowCase):
    def record(self, host, ts, value):
        with app.LOCK:
            hs_repo.record(app.DB, ts, host, 3600, cpu=value, ram_used=1, ram_total=2, gpu_power=1000)
            gpu_repo.record(app.DB, ts, host, [{"idx": 0, "util": value, "mem_used": 1000, "mem_total": 8000,
                                              "power": 200, "temp": value, "throttle_mask": 0x40}])
            app.DB.commit()

    def purge_raw(self, host):
        self.seed("DELETE FROM host_samples WHERE host=?", [(host,)])
        self.seed("DELETE FROM gpu_samples WHERE host=?", [(host,)])

    def setUp(self):
        super().setUp()
        for ts, v in ((BEFORE, 11), (INSIDE, 22), (AFTER, 33)):
            self.record("box", ts, v)
        self.seed("INSERT INTO proc(ts,service,mem,host) VALUES(?,?,500,'box')", zip((BEFORE, INSIDE, AFTER), "abc"))

    def test_host_history(self):
        d = self.get("/api/host_history?host=box&" + EXACT)
        self.assertEqual((d["range"], d["bucket_sec"], d["cpu"]), ("custom", 20, [22]))
        self.purge_raw("box")
        d = self.get(f"/api/host_history?host=box&since={INSIDE + 600}&until={INSIDE + 1200}")
        self.assertEqual((d["bucket_sec"], d["cpu"]), (3600, [22]))
        self.assertEqual(self.get("/api/host_history?host=box&range=all")["cpu"], [11, 22, 33])

    def test_gpu_history(self):
        d = self.get("/api/gpu/history?host=box&" + EXACT)
        card = d["cards"][0]
        self.assertEqual((d["range"], d["bucket_sec"], card["series"]["util"]), ("custom", 20, [22]))
        self.assertEqual((card["health"]["peak_temp"], len(card["throttle_spans"])), (22, 1))
        self.assertFalse(card["health"]["downsampled"])
        self.purge_raw("box")
        d = self.get(f"/api/gpu/history?host=box&since={INSIDE + 600}&until={INSIDE + 1200}")
        card = d["cards"][0]
        self.assertEqual((d["bucket_sec"], card["series"]["util"], card["health"]["peak_temp"]), (3600, [22], 22))
        self.assertTrue(card["health"]["downsampled"])

    def test_gpu_attribution(self):
        d = self.get("/api/gpu/attribution?host=box&" + EXACT)
        self.assertEqual([(s["service"], s["pct_time"]) for s in d["services"]], [("b", 100.0)])
        self.assertEqual(len(d["labels"]), 1)
        # An hourly row stands for an hour of draw, however short the window is.
        self.purge_raw("box")
        d = self.get(f"/api/gpu/attribution?host=box&since={INSIDE + 600}&until={INSIDE + 1200}")
        self.assertEqual(d["idle"]["est_kwh"], 0.2)

    def test_costs_for_a_remote(self):
        m = self.get("/api/costs?host=box&" + EXACT)["machines"][0]
        self.assertEqual(m["energy_kwh"]["gpu"], 1.0)
        self.assertEqual(len(self.get("/api/costs?host=box&" + EXACT)["components"]["labels"]), 1)


if __name__ == "__main__":
    unittest.main()
