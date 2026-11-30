import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from mixxx_harness import db, host, live, mods
from mixxx_harness.mods import Owns
from mixxx_harness.testing import make_db

SUGGEST = Owns(crates=frozenset({"Suggested next"}), live=True)


class LiveMod:
    def __init__(self, name="suggest-next", owns=SUGGEST, body=None):
        self.name, self.version, self.owns, self.body = name, "0", owns, body

    def live(self, writer, stop):
        self.body(writer, stop)


def dump(path, skip_crate=None) -> dict:
    """Every row of every table, except one crate's crate_tracks rows."""
    con = sqlite3.connect(path)
    out = {}
    for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
        rows = con.execute(f'SELECT * FROM "{t}"').fetchall()
        if t == "crate_tracks" and skip_crate is not None:
            rows = [r for r in rows if r[0] != skip_crate]
        out[t] = sorted(map(repr, rows))
    con.close()
    return out


class Live(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "mixxxdb.sqlite"
        make_db(self.db, [(str(self.tmp / f"{c}.mp3"), 4) for c in "abcd"], str(self.tmp))
        con = sqlite3.connect(self.db)
        con.execute("UPDATE library SET mixxx_deleted = 1 WHERE id = 4")
        con.execute("INSERT INTO crates (name) VALUES ('Gig')")
        con.execute("INSERT INTO crate_tracks VALUES (1, 1)")
        con.commit()
        con.close()
        # Mixxx is running for every test here: live writes don't care, everything else must.
        patcher = mock.patch.object(db, "mixxx_running", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        with mock.patch.object(db, "mixxx_running", return_value=False):
            live.ensure_crates(self.db, [LiveMod()], ["suggest-next"], self.tmp / "actions.log")
        self.crate = sqlite3.connect(self.db).execute("SELECT id FROM crates WHERE name = 'Suggested next'").fetchone()[0]
        self.w = live.LiveWriter(self.db, LiveMod())

    def members(self):
        return sorted(r[0] for r in sqlite3.connect(self.db).execute(
            "SELECT track_id FROM crate_tracks WHERE crate_id = ?", (self.crate,)))

    def test_crates_it_creates_are_logged_once(self):
        log = self.tmp / "actions.log"
        self.assertIn(f"suggest-next: create crate 'Suggested next' (id {self.crate})", log.read_text())
        with mock.patch.object(db, "mixxx_running", return_value=False):
            live.ensure_crates(self.db, [LiveMod()], ["suggest-next"], log)  # exists now: nothing to log
        self.assertEqual(log.read_text().count("create crate"), 1)

    def test_a_protected_crate_is_never_rewritten(self):
        guarded = {self.crate: "restore"}  # restore only: a mod may still rewrite it
        w = live.LiveWriter(self.db, LiveMod(), set, lambda: guarded)
        self.assertTrue(w.set_crate("Suggested next", [2]))
        guarded[self.crate] = "keep"  # raised on the dashboard while Mixxx runs
        with self.assertLogs("mixxx_harness.live", "WARNING") as logs:
            self.assertTrue(w.set_crate("Suggested next", [3]))
            self.assertTrue(w.set_crate("Suggested next", [4]))
        self.assertEqual(len(logs.output), 1)  # said once, not at every update
        self.assertEqual(self.members(), [2])

    def test_switched_off_mod_stops_writing(self):
        off = set()
        w = live.LiveWriter(self.db, LiveMod(), lambda: off)
        self.assertTrue(w.set_crate("Suggested next", [2]))
        off.add("suggest-next")  # unticked in the dashboard while Mixxx runs
        with self.assertRaises(live.NotAllowed):
            w.set_crate("Suggested next", [3])
        self.assertEqual(self.members(), [2])

    def test_writes_only_its_own_crates_rows(self):
        before = dump(self.db, skip_crate=self.crate)
        self.assertTrue(self.w.set_crate("Suggested next", [2, 3, 2, 99, 4]))  # 99 unknown, 4 deleted
        self.assertEqual(self.members(), [2, 3])
        self.assertTrue(self.w.set_crate("Suggested next", [1]))
        self.assertEqual(self.members(), [1])
        self.assertEqual(dump(self.db, skip_crate=self.crate), before)  # every other row identical

    def test_read_is_read_only(self):
        con = self.w.read()
        self.assertEqual(con.execute("SELECT count(*) FROM library").fetchone()[0], 4)
        with self.assertRaises(sqlite3.OperationalError):
            con.execute("DELETE FROM library")
        con.close()

    def test_refuses_crates_it_doesnt_name(self):
        for owns, crate in ((SUGGEST, "Gig"), (Owns(other_crates=True, live=True), "Gig")):
            with self.assertRaises(live.NotAllowed):
                live.LiveWriter(self.db, LiveMod(owns=owns)).set_crate(crate, [2])
        self.assertEqual(sqlite3.connect(self.db).execute("SELECT count(*) FROM crate_tracks").fetchone()[0], 1)

    def test_a_busy_database_is_skipped_at_once(self):
        self.w.set_crate("Suggested next", [2])
        mixxx = sqlite3.connect(self.db, isolation_level=None)
        mixxx.execute("BEGIN IMMEDIATE")  # Mixxx is writing
        t = time.monotonic()
        self.assertFalse(self.w.set_crate("Suggested next", [3]))
        self.assertLess(time.monotonic() - t, 0.5)  # didn't wait
        mixxx.execute("ROLLBACK")
        mixxx.close()
        self.assertEqual(self.members(), [2])  # previous suggestions stay
        self.assertTrue(self.w.set_crate("Suggested next", [3]))  # the next update gets through

    def test_all_or_nothing(self):
        self.w.set_crate("Suggested next", [2, 3])

        class Boom(Exception):
            pass

        def ids():
            yield 1
            raise Boom()

        with self.assertRaises(Boom):
            self.w.set_crate("Suggested next", ids())
        self.assertEqual(self.members(), [2, 3])

    def test_unverified_schema_refuses(self):
        con = sqlite3.connect(self.db)
        con.execute("UPDATE settings SET value = '40' WHERE name = 'mixxx.schema.version'")
        con.commit()
        con.close()
        with self.assertRaises(db.UnverifiedSchema):
            self.w.set_crate("Suggested next", [2])

    def test_needs_both_the_mods_ask_and_your_permission(self):
        ran = []
        asks = LiveMod(body=lambda w, stop: ran.append("asks"))
        no_ask = LiveMod("quiet", Owns(crates=frozenset({"Q"})), body=lambda w, stop: ran.append("quiet"))
        for allowed_names in ([], ["quiet"]):
            stop, threads = live.start(self.db, [asks, no_ask], allowed_names)
            for t in threads:
                t.join()
            self.assertEqual(ran, [])
        stop, threads = live.start(self.db, [asks, no_ask], ["suggest-next", "quiet"])
        for t in threads:
            t.join()
        self.assertEqual(ran, ["asks"])

    def test_vet_skips_a_live_mod_without_named_crates(self):
        ok, warnings = mods.vet([LiveMod(owns=Owns(other_crates=True, live=True))])
        self.assertEqual(ok, [])
        self.assertIn("names no crates", warnings[0])


class HostRunsLiveMods(unittest.TestCase):
    def test_live_mod_runs_while_mixxx_runs_and_stops_after(self):
        tmp = Path(tempfile.mkdtemp())
        make_db(tmp / "mixxxdb.sqlite", [(str(tmp / "a.mp3"), 0), (str(tmp / "b.mp3"), 0)], str(tmp))
        seen = threading.Event()
        log = []

        def body(writer, stop):
            log.append(writer.set_crate("Suggested next", [2]))
            seen.set()
            stop.wait()
            log.append("stopped")

        # "Mixxx" runs until the live mod has written, so the write happens while it runs.
        mixxx = [sys.executable, "-c", "import time; time.sleep(0.3)"]
        cfg = host.Config(mixxx_db=tmp / "mixxxdb.sqlite", mixxx_cmd=mixxx, state_dir=tmp / "state",
                          actions_log=tmp / "actions.log", live_mods=("suggest-next",))
        with mock.patch.object(mods, "load", return_value=([LiveMod(body=body)], [])), \
                mock.patch.object(db, "mixxx_running", return_value=False), mock.patch.object(host, "notify"):
            self.assertEqual(host.launch(cfg), 0)
        self.assertTrue(seen.is_set())
        self.assertEqual(log, [True, "stopped"])
        con = sqlite3.connect(tmp / "mixxxdb.sqlite")
        self.assertEqual(con.execute("SELECT ct.track_id FROM crate_tracks ct JOIN crates c ON c.id = ct.crate_id "
                                     "WHERE c.name = 'Suggested next'").fetchall(), [(2,)])

    def test_config_reads_live_mods(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "c.toml").write_text('live_mods = ["suggest-next"]\n')
        self.assertEqual(host.load_config(str(tmp / "c.toml")).live_mods, ("suggest-next",))
        (tmp / "d.toml").write_text("")
        self.assertEqual(host.load_config(str(tmp / "d.toml")).live_mods, ())  # off by default


if __name__ == "__main__":
    unittest.main()
