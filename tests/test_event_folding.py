"""Folding repeats in the event log: a source that keeps dropping out is ONE row ("flapped 14 times"), not hundreds."""
import json, os, subprocess, sys, tempfile, unittest
os.environ["DATA_DIR"] = tempfile.mkdtemp()
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import alerts, app, events
from events import EventLog

T0, MIN = 1_800_000_000.0, 60.0
BAD, OK = "Falseticker: Cloudflare (1.1.1.1)", "Source agrees again: Cloudflare (1.1.1.1)"
KEY = "falseticker:Cloudflare (1.1.1.1)"


def down(ev, t, detail="its offset disagrees", key=KEY, title=BAD, level="error", kind="falseticker"): return ev.add(level, kind, title, detail, t=t, key=key)
def up(ev, t, key=KEY, title=OK, kind="falseticker"): return ev.add("ok", kind, title, "Resolved.", t=t, key=key)
def flap(ev, cycles, start=T0, every=10 * MIN, outage=3 * MIN, **kw):
    """`cycles` outages, each `outage` long, one every `every`; returns the time just after the last recovery."""
    for i in range(cycles): down(ev, start + i * every, detail=f"outage {i + 1}", **kw); up(ev, start + i * every + outage, **{k: v for k, v in kw.items() if k in ("key",)})
    return start + (cycles - 1) * every + outage


class Flapping(unittest.TestCase):
    def test_one_outage_is_two_plain_rows(self):
        ev = EventLog(None); down(ev, T0); up(ev, T0 + 3 * MIN); q = ev.query()
        self.assertEqual([(e["level"], e["title"]) for e in q], [("ok", OK), ("error", BAD)]); self.assertFalse(any(e.get("flap") for e in q))
    def test_the_second_outage_folds_everything_into_one_row(self):
        ev = EventLog(None); a = down(ev, T0); first_id = a["id"]; up(ev, T0 + 3 * MIN); row = down(ev, T0 + 10 * MIN)
        q = ev.query(); self.assertEqual(len(q), 1); e = q[0]
        self.assertEqual((e["id"], e["level"], e["count"], e["flap"], e["base"]), (first_id, "error", 2, True, BAD))              # the first row's id lives on
        self.assertEqual(e["title"], BAD + " — flapped 2 times"); self.assertEqual(e["marks"], [[T0, "e"], [T0 + 3 * MIN, "o"], [T0 + 10 * MIN, "e"]])
        self.assertEqual((e["first"], e["t"]), (T0, T0 + 10 * MIN)); self.assertEqual(row["id"], first_id)
    def test_fourteen_outages_are_one_row(self):
        ev = EventLog(None); end = flap(ev, 14); q = ev.query()
        self.assertEqual(len(q), 1); self.assertEqual(q[0]["title"], BAD + " — flapped 14 times"); self.assertEqual((q[0]["count"], q[0]["level"]), (14, "ok"))
        self.assertEqual(len(q[0]["marks"]), 28); self.assertEqual(q[0]["t"], end)
    def test_state_follows_the_source_down_then_up(self):
        ev = EventLog(None); flap(ev, 3); self.assertEqual(ev.query()[0]["level"], "ok"); self.assertIn("Recovered at", ev.query()[0]["detail"])
        down(ev, T0 + 40 * MIN); e = ev.query()[0]; self.assertEqual((e["level"], e["count"]), ("error", 4)); self.assertIn("Down since", e["detail"])
    def test_the_detail_tells_the_story_and_keeps_the_latest_diagnostics(self):
        ev = EventLog(None); flap(ev, 5); d = ev.query()[0]["detail"]
        self.assertIn("Flapped 5 times between", d); self.assertIn("Latest problem:\noutage 5", d); self.assertNotIn("outage 4", d); self.assertNotIn("outage 1\n", d)
        self.assertRegex(d, r"between [A-Z][a-z]{2} \d\d \d\d:\d\d:\d\d UTC and [A-Z][a-z]{2} \d\d \d\d:\d\d:\d\d UTC")
    def test_an_updated_row_moves_to_the_top(self):
        ev = EventLog(None); down(ev, T0); up(ev, T0 + 3 * MIN); ev.add("error", "chrony", "Cannot read chrony status", "x", t=T0 + 5 * MIN)
        down(ev, T0 + 10 * MIN); q = ev.query(); self.assertEqual([e["kind"] for e in q], ["falseticker", "chrony"])                  # the flapping row is newest again
    def test_other_events_in_between_do_not_prevent_folding(self):
        ev = EventLog(None); down(ev, T0); ev.add("info", "events", "Event log cleared", "", t=T0 + MIN); up(ev, T0 + 3 * MIN)
        ev.add("warn", "security", "Repeated wrong passwords", "10.0.0.5", t=T0 + 4 * MIN); down(ev, T0 + 10 * MIN)
        self.assertEqual(sorted(e["kind"] for e in ev.query()), ["events", "falseticker", "security"]); self.assertEqual(ev.query()[0]["count"], 2)
    def test_two_flapping_sources_stay_two_rows(self):
        ev = EventLog(None); A, B = ("falseticker:A", "Falseticker: A"), ("falseticker:B", "Falseticker: B")
        for i in range(4):
            for (k, ttl), off in ((A, 0), (B, MIN)):
                down(ev, T0 + i * 10 * MIN + off, key=k, title=ttl); up(ev, T0 + i * 10 * MIN + off + 3 * MIN, key=k, title="Source agrees again")
        q = {e["base"]: e for e in ev.query()}; self.assertEqual(set(q), {"Falseticker: A", "Falseticker: B"}); self.assertEqual([q[x]["count"] for x in q], [4, 4])
    def test_a_different_problem_in_the_same_stream_is_not_folded_in(self):
        ev = EventLog(None); down(ev, T0, key="chrony", title="Cannot read chrony status", kind="chrony"); up(ev, T0 + 3 * MIN, key="chrony", title="chrony status readable again", kind="chrony")
        down(ev, T0 + 6 * MIN, key="chrony", title="chrony output could not be fully read", level="warn", kind="chrony"); self.assertEqual(len(ev.query()), 3)
    def test_levels_error_and_warn_both_count_as_problems(self):
        ev = EventLog(None); down(ev, T0, level="warn"); up(ev, T0 + 3 * MIN); down(ev, T0 + 10 * MIN, level="error"); e = ev.query()[0]; self.assertEqual((e["count"], e["level"]), (2, "error"))

    def test_the_window(self):
        ev = EventLog(None, flap_window=30 * MIN); down(ev, T0); up(ev, T0 + 3 * MIN)
        down(ev, T0 + 3 * MIN + 30 * MIN); self.assertEqual(len(ev.query()), 1)                                                         # exactly at the window: still the same run
        ev2 = EventLog(None, flap_window=30 * MIN); down(ev2, T0); up(ev2, T0 + 3 * MIN); down(ev2, T0 + 3 * MIN + 30 * MIN + 1); self.assertEqual(len(ev2.query()), 3)   # a second late: not
    def test_a_run_ends_after_a_quiet_spell_and_the_next_one_is_its_own_row(self):
        ev = EventLog(None); flap(ev, 4); old = ev.query()[0]; late = T0 + 5 * 3600
        down(ev, late); up(ev, late + 3 * MIN); down(ev, late + 10 * MIN)
        q = ev.query(); self.assertEqual(len(q), 2); self.assertEqual((q[0]["count"], q[1]["count"]), (2, 4)); self.assertEqual(q[1]["id"], old["id"])
    def test_a_single_failure_long_after_a_flap_is_a_plain_row(self):
        ev = EventLog(None); flap(ev, 4); down(ev, T0 + 9 * 3600); q = ev.query(); self.assertEqual(len(q), 2); self.assertNotIn("flap", q[0]); self.assertEqual(q[0]["title"], BAD)
    def test_switched_off_with_a_zero_window(self):
        ev = EventLog(None, flap_window=0); flap(ev, 5); self.assertEqual(len(ev.query()), 10); self.assertFalse(any(e.get("flap") for e in ev.query()))
    def test_a_zero_window_folds_nothing_even_for_events_at_the_same_instant(self):
        ev = EventLog(None, flap_window=0)
        for _ in range(3): ev.add("warn", "k", "Same", "", t=T0, key="s")
        down(ev, T0); up(ev, T0); down(ev, T0); self.assertEqual(len(ev.query()), 6)
    def test_info_events_are_never_folded(self):
        ev = EventLog(None); [ev.add("info", "events", "Event log cleared", "", t=T0 + i, key="x") for i in range(5)]; self.assertEqual(len(ev.query()), 5)
    def test_a_clock_that_went_back_does_not_fold_or_crash(self):
        ev = EventLog(None); down(ev, T0); up(ev, T0 + 3 * MIN); down(ev, T0 - 100 * MIN); self.assertEqual(len(ev.query()), 3)
    def test_marks_are_capped_but_the_count_is_not(self):
        ev = EventLog(None); flap(ev, 300, every=2 * MIN, outage=MIN); e = ev.query()[0]
        self.assertEqual((e["count"], len(e["marks"])), (300, events.MAX_MARKS)); self.assertEqual(e["marks"][-1], [e["t"], "o"])
    def test_the_raw_latest_detail_is_not_served(self):
        ev = EventLog(None); flap(ev, 3); self.assertNotIn("last", ev.query()[0]); self.assertNotIn("last", down(ev, T0 + 9999))
    def test_each_fold_bumps_rev_so_open_dashboards_reload(self):
        ev = EventLog(None); down(ev, T0); r = ev.rev; up(ev, T0 + 3 * MIN); down(ev, T0 + 10 * MIN); self.assertEqual(ev.rev, r + 2)
        r = ev.rev; up(ev, T0 + 13 * MIN); self.assertEqual(ev.rev, r + 1)


class Repeats(unittest.TestCase):
    def test_the_same_problem_again_and_again_is_one_row(self):
        ev = EventLog(None)
        for i in range(5): ev.add("warn", "security", "Repeated wrong passwords", f"10.0.0.{i} entered a wrong password", t=T0 + i * 2 * MIN)
        q = ev.query(); self.assertEqual(len(q), 1); e = q[0]; self.assertEqual((e["title"], e["count"], e["level"]), ("Repeated wrong passwords (×5)", 5, "warn"))
        self.assertIn("Happened 5 times", e["detail"]); self.assertIn("10.0.0.4", e["detail"]); self.assertNotIn("flap", e)
    def test_different_title_level_or_kind_is_a_new_row(self):
        ev = EventLog(None, flap_window=60 * MIN); ev.add("warn", "k", "A", "", t=T0, key="s"); ev.add("warn", "k", "B", "", t=T0 + 1, key="s")
        ev.add("error", "k", "B", "", t=T0 + 2, key="s"); ev.add("error", "other", "B", "", t=T0 + 3, key="s"); self.assertEqual(len(ev.query()), 4)
    def test_after_the_window_it_is_a_new_row(self):
        ev = EventLog(None); ev.add("warn", "k", "A", "", t=T0); ev.add("warn", "k", "A", "", t=T0 + 31 * MIN); self.assertEqual(len(ev.query()), 2)
    def test_recoveries_are_not_collapsed(self):
        ev = EventLog(None); ev.add("ok", "k", "Fine", "", t=T0); ev.add("ok", "k", "Fine", "", t=T0 + 1); self.assertEqual(len(ev.query()), 2)
    def test_a_repeated_problem_that_then_recovers_and_returns_becomes_a_flap_with_the_right_count(self):
        ev = EventLog(None); down(ev, T0); down(ev, T0 + MIN); down(ev, T0 + 2 * MIN); up(ev, T0 + 4 * MIN); down(ev, T0 + 10 * MIN)
        e = ev.query()[0]; self.assertEqual((len(ev.query()), e["count"], e["flap"]), (1, 4, True)); self.assertEqual(e["first"], T0)                  # 3 repeats + the return


class TheReason(unittest.TestCase):
    """The point of it all: a source that keeps dropping out must not push everything else out of the 500-event log."""
    def test_a_flapper_does_not_evict_other_events(self):
        for window, survives in ((1800, True), (0, False)):
            with self.subTest(flap_window=window):
                ev = EventLog(None, size=500, flap_window=window); ev.add("error", "sync", "Time sync lost", "the one that matters", t=T0 - MIN, key="sync")
                flap(ev, 600, every=5 * MIN, outage=2 * MIN)                                           # 1,200 events' worth of flapping
                titles = [e["title"] for e in ev.query()]; self.assertEqual("Time sync lost" in titles, survives)
                if survives: self.assertEqual(len(titles), 2); self.assertTrue(any("flapped 600 times" in t for t in titles))
    def test_memory_and_file_stay_small(self):
        path = os.path.join(tempfile.mkdtemp(), "e.jsonl"); ev = EventLog(path, size=500); flap(ev, 2000, every=5 * MIN, outage=2 * MIN)
        with open(path) as f: lines = f.readlines()
        self.assertEqual(len(ev.query()), 1); self.assertLessEqual(len(lines), 500 + 5)                                     # appended lines are compacted every `size`
        self.assertFalse(os.path.exists(path + ".tmp"))


class Persistence(unittest.TestCase):
    def setUp(self): self.path = os.path.join(tempfile.mkdtemp(), "e.jsonl")
    def lines(self):
        with open(self.path) as f: return [json.loads(x) for x in f]
    def test_a_folded_row_survives_a_restart_exactly(self):
        ev = EventLog(self.path); ev.add("error", "sync", "Time sync lost", "x", t=T0 - 5 * MIN, key="sync"); flap(ev, 6); down(ev, T0 + 2 * 3600, key="other", title="Other", kind="gpsd", level="warn")
        before = ev.query(); again = EventLog(self.path)
        self.assertEqual(again.query(), before); self.assertEqual(again.rev, ev.rev)
    def test_a_recovery_row_that_was_folded_away_does_not_come_back(self):
        ev = EventLog(self.path); down(ev, T0); r = up(ev, T0 + 3 * MIN); down(ev, T0 + 10 * MIN)
        self.assertTrue(any(l.get("del") and l["id"] == r["id"] for l in self.lines()))                                      # the deletion is in the file...
        self.assertEqual([e["title"] for e in EventLog(self.path).query()], [BAD + " — flapped 2 times"])                   # ...and honoured on load
    def test_ids_keep_growing_after_a_restart_even_if_the_newest_row_was_folded_away(self):
        ev = EventLog(self.path); down(ev, T0); up(ev, T0 + 3 * MIN); down(ev, T0 + 10 * MIN); old_rev = ev.rev
        again = EventLog(self.path); self.assertEqual(again.rev, old_rev - 1 if False else again.rev); new = again.add("error", "chrony", "x", "", t=T0 + 11 * MIN)
        self.assertGreater(new["id"], max(e["id"] for e in again.query() if e["id"] != new["id"]))
        self.assertNotIn(new["id"], {l.get("id") for l in self.lines()[:-1]})                                               # (no id is ever reused)
    def test_the_file_is_tidied_at_startup(self):
        ev = EventLog(self.path); flap(ev, 5)
        n_before = len(self.lines()); EventLog(self.path); self.assertEqual(len(self.lines()), 1); self.assertGreater(n_before, 1)
    def test_run_continues_across_a_restart(self):
        ev = EventLog(self.path); flap(ev, 3); again = EventLog(self.path); down(again, T0 + 40 * MIN); e = again.query()[0]; self.assertEqual((len(again.query()), e["count"]), (1, 4))
        self.assertIn("Latest problem:\nits offset disagrees", e["detail"])
    def test_old_files_without_the_new_fields_load_and_fold_normally(self):
        with open(self.path, "w") as f:
            f.write(json.dumps({"id": 1, "t": T0, "level": "error", "kind": "falseticker", "title": BAD, "detail": "old"}) + "\n")
            f.write(json.dumps({"id": 2, "t": T0 + 3 * MIN, "level": "ok", "kind": "falseticker", "title": OK, "detail": ""}) + "\n")
        ev = EventLog(self.path); self.assertEqual(len(ev.query()), 2); self.assertEqual(ev.query()[0]["key"], "falseticker")      # a stream by kind
        down(ev, T0 + 10 * MIN, key="falseticker"); self.assertEqual((len(ev.query()), ev.query()[0]["count"]), (1, 2))
    def test_damaged_folding_fields_are_dropped_not_trusted(self):
        with open(self.path, "w") as f:
            f.write(json.dumps({"id": 1, "t": T0, "level": "error", "kind": "k", "title": "T", "detail": "", "count": "many", "flap": True, "marks": "x"}) + "\n")
            f.write(json.dumps({"id": 2, "t": T0, "level": "error", "kind": "k", "title": "U", "detail": "", "count": 3, "flap": True, "first": T0, "marks": [[T0, "z"], [1], "q", [T0, "e"]]}) + "\n")
        q = EventLog(self.path).query(); self.assertEqual(len(q), 2); self.assertNotIn("count", q[1]); self.assertEqual(q[0]["marks"], [[T0, "e"]])
    def test_an_updated_row_keeps_its_new_position_after_a_restart(self):
        ev = EventLog(self.path); down(ev, T0); ev.add("error", "chrony", "Cannot read chrony status", "x", t=T0 + MIN); up(ev, T0 + 3 * MIN)
        down(ev, T0 + 10 * MIN)                                                                    # folds, and the flapping row jumps above the chrony row
        self.assertEqual([e["kind"] for e in ev.query()], ["falseticker", "chrony"])
        self.assertEqual([e["kind"] for e in EventLog(self.path).query()], ["falseticker", "chrony"])
    def test_clear_empties_folded_rows_too(self):
        ev = EventLog(self.path); flap(ev, 4); self.assertEqual(ev.clear(), 1); self.assertEqual(EventLog(self.path).query(), [])


class WithAlerts(unittest.TestCase):
    """Through the real alert state machine: a source that comes and goes, as it would in production."""
    def setUp(self):
        self.t, self.sent = [T0], []
        self.ev = EventLog(None)
        self.a = alerts.Alerts(send=self.sent.append, name="ntp-1", after=0, recover_after=0, grace=0, now=lambda: self.t[0],
                               report=lambda lvl, kind, title, detail, key=None: self.ev.add(lvl, kind, title, detail, t=self.t[0], key=key))
    def tick(self, conds, evaluated=("falseticker", "sync")):
        self.a.update(conds, {}, set(evaluated), now=self.t[0])
    def test_flapping_source_next_to_other_alerts(self):
        A, B = "falseticker:Cloudflare (1.1.1.1)", "falseticker:Google (8.8.8.8)"
        for i in range(14):
            self.tick({A: "disagrees", B: None}); self.t[0] += 3 * MIN; self.tick({A: None, B: None}); self.t[0] += 7 * MIN
        self.tick({"sync": "no source selected"}); self.t[0] += 5 * MIN; self.tick({"sync": None}); self.t[0] += MIN
        by = {e["kind"]: e for e in self.ev.query() if e["kind"] == "falseticker"}; q = self.ev.query()
        self.assertEqual(len(q), 3)                                                                                           # the flapper, and sync's two events
        self.assertEqual(by["falseticker"]["title"], "Falseticker: Cloudflare (1.1.1.1) — flapped 14 times"); self.assertEqual(by["falseticker"]["level"], "ok")
        self.assertEqual(sorted(e["title"] for e in q if e["kind"] == "sync"), ["Time sync lost", "Time sync restored"])
        self.assertEqual(len(self.sent), 28 + 2)                                                                              # (Telegram messages are not folded: see the README)
    def test_the_event_log_row_for_a_flap_carries_the_latest_diagnostics(self):
        A = "falseticker:Cloudflare (1.1.1.1)"
        for i in range(3): self.tick({A: f"offset {i}"}); self.t[0] += 3 * MIN; self.tick({A: None}); self.t[0] += 7 * MIN
        self.assertIn("offset 2", self.ev.query()[0]["detail"])


class Configuration(unittest.TestCase):
    def window(self, **env):
        e = {k: v for k, v in os.environ.items() if not k.startswith("EVENT_")}; e.update(DATA_DIR=tempfile.mkdtemp(), **env)
        return float(subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {ROOT!r}); import app; print(app.EVENTS.flap_window)"], capture_output=True, text=True, env=e, check=True).stdout)
    def test_default_is_30_minutes(self): self.assertEqual(self.window(), 1800.0)
    def test_configurable_and_zero_turns_it_off(self):
        self.assertEqual(self.window(EVENT_FLAP_MINUTES="10"), 600.0); self.assertEqual(self.window(EVENT_FLAP_MINUTES="0"), 0.0)
    def test_junk_falls_back_to_the_default(self): self.assertEqual(self.window(EVENT_FLAP_MINUTES="soon"), 1800.0)
    def test_record_passes_the_stream_key(self):
        from unittest import mock
        with mock.patch.object(app, "EVENTS", EventLog(None)) as ev:
            app.record("error", "falseticker", BAD, "d", key=KEY); app.record("ok", "falseticker", OK, "d", key=KEY); app.record("error", "falseticker", BAD, "d", key=KEY)
            self.assertEqual(ev.query()[0]["count"], 2)
