import datetime
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from cratekeeper import db, host, lists
from cratekeeper.testing import make_db


class Library(unittest.TestCase):
    """A test library with crates 10 Gig (1, 2), 11 House (3), 12 Old (4) and playlist 20 Set."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "mixxxdb.sqlite"
        make_db(self.db, [(str(self.tmp / f"{c}.mp3"), 0) for c in "abcd"], str(self.tmp))
        self.cfg = host.Config(mixxx_db=self.db, mixxx_cmd=["true"], state_dir=self.tmp / "state",
                               actions_log=self.tmp / "actions.log")
        patcher = mock.patch.object(db, "mixxx_running", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for p in ("notify",):
            patcher = mock.patch.object(host, p)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sql("INSERT INTO crates (id, name, locked) VALUES (10, 'Gig', 1), (11, 'House', 0), (12, 'Old', 0)",
                 "INSERT INTO crate_tracks VALUES (10, 1), (10, 2), (11, 3), (12, 4)",
                 "INSERT INTO Playlists (id, name, position, hidden, date_created) VALUES (20, 'Set', 1, 0, 'd'),"
                 " (21, 'Auto DJ', 0, 1, NULL), (22, '2026-11-29', 2, 2, NULL)",
                 "INSERT INTO PlaylistTracks (playlist_id, track_id, position, pl_datetime_added) VALUES"
                 " (20, 3, 1, 'x'), (20, 1, 2, 'y'), (22, 2, 1, NULL)")
        host.take_snapshot(self.cfg)

    def sql(self, *statements):
        with closing(db.connect(self.db, write=True)) as con, db.write(con):
            for s in statements:
                con.execute(s)

    def snap(self):
        with closing(db.connect(self.db)) as con:
            return lists.snapshot(con)


class Lists(Library):
    """Snapshots, deletions noticed, protected ones put back, pinned track lists kept."""

    def test_snapshot_leaves_out_auto_dj_and_history(self):
        s = self.snap()
        self.assertEqual(set(s["playlists"]), {"20"})
        self.assertEqual(s["playlists"]["20"]["tracks"], [[3, 1, "x"], [1, 2, "y"]])
        self.assertEqual(s["crates"]["10"], {"name": "Gig", "show": 1, "locked": 1, "autodj_source": 0, "tracks": [1, 2]})

    def test_unprotected_deletions_wait_on_the_dashboard(self):
        self.sql("DELETE FROM crate_tracks WHERE crate_id = 11", "DELETE FROM crates WHERE id = 11")
        host.guard_lists(self.cfg, "after")
        self.assertIsNone(db.crate_id(db.connect(self.db), "House"))  # not protected: not put back by itself
        waiting = host.deleted(self.cfg)
        self.assertEqual([(e["kind"], e["id"], e["data"]["name"]) for e in waiting], [("crate", 11, "House")])
        self.assertIn("restore crate 'House' (id 11, 1 tracks)", host.restore_deleted(self.cfg, 0))
        self.assertEqual(lists.crate_tracks(db.connect(self.db), 11), [3])
        self.assertEqual(host.deleted(self.cfg), [])
        self.assertIn("cratekeeper: restore crate 'House'", self.cfg.actions_log.read_text())

    def test_restore_needs_mixxx_closed_and_let_go_forgets(self):
        self.sql("DELETE FROM crates WHERE id = 12")
        host.guard_lists(self.cfg, "after")
        with mock.patch.object(db, "mixxx_running", return_value=True), self.assertRaises(RuntimeError):
            host.restore_deleted(self.cfg, 0)
        host.let_go(self.cfg, 0)
        self.assertEqual(host.deleted(self.cfg), [])
        self.assertIsNone(db.crate_id(db.connect(self.db), "Old"))

    def test_old_entries_drop_off_after_30_days(self):
        path = self.tmp / "deleted.json"
        then = datetime.datetime(2026, 1, 1)
        lists.remember_deleted(path, [("crate", 1, {"name": "A", "tracks": []})], then)
        kept = lists.remember_deleted(path, [], then + datetime.timedelta(days=31))
        self.assertEqual(kept, [])

    def test_protected_ones_come_back_with_their_ids(self):
        host.set_protection(self.cfg, "crates", 10, "restore")
        host.set_protection(self.cfg, "playlists", 20, "restore", created="d")
        self.sql("DELETE FROM crate_tracks WHERE crate_id = 10", "DELETE FROM crates WHERE id = 10",
                 "DELETE FROM PlaylistTracks WHERE playlist_id = 20", "DELETE FROM Playlists WHERE id = 20",
                 "UPDATE library SET mixxx_deleted = 1 WHERE id = 2")  # hidden, still in the library: kept
        host.guard_lists(self.cfg, "after")
        s = self.snap()
        self.assertEqual(s["crates"]["10"], {"name": "Gig", "show": 1, "locked": 1, "autodj_source": 0, "tracks": [1, 2]})
        self.assertEqual(s["playlists"]["20"]["tracks"], [[3, 1, "x"], [1, 2, "y"]])
        self.assertEqual(host.deleted(self.cfg), [])
        log = self.cfg.actions_log.read_text()
        self.assertIn("cratekeeper: restore crate 'Gig' (id 10, 2 tracks)", log)
        self.assertIn("cratekeeper: restore playlist 'Set' (id 20, 2 tracks)", log)
        self.assertTrue(any("restore" in b.name for b in self.cfg.backup_dir.iterdir()))  # backed up first

    def test_a_name_or_id_now_taken(self):
        host.set_protection(self.cfg, "playlists", 20, "pin", [[3, 1, "x"]], "d")
        self.sql("DELETE FROM PlaylistTracks WHERE playlist_id = 20", "DELETE FROM Playlists WHERE id = 20",
                 "INSERT INTO Playlists (id, name, position, hidden, date_created) VALUES (20, 'Set', 5, 0, 'e')")  # a new one, same id and name
        host.guard_lists(self.cfg, "after")
        with closing(db.connect(self.db)) as con:
            row = con.execute("SELECT id FROM Playlists WHERE name = 'Set (restored)'").fetchone()
            self.assertEqual(lists.playlist_tracks(con, row[0]), [[3, 1, "x"]])  # pinned, at its new id
            self.assertEqual(lists.playlist_tracks(con, 20), [])  # yours, untouched
        self.assertEqual(set(host.protection(self.cfg)["playlists"]), {row[0]})  # protection moved with it

    def test_pin_puts_back_exactly_what_was_pinned(self):
        with closing(db.connect(self.db)) as con:
            host.set_protection(self.cfg, "crates", 10, "pin", lists.crate_tracks(con, 10))
            host.set_protection(self.cfg, "playlists", 20, "pin", lists.playlist_tracks(con, 20), "d")
        self.sql("DELETE FROM crate_tracks WHERE crate_id = 10 AND track_id = 1", "INSERT INTO crate_tracks VALUES (10, 4)",
                 "DELETE FROM PlaylistTracks WHERE playlist_id = 20 AND track_id = 3",
                 "UPDATE crates SET name = 'Gig 2027' WHERE id = 10")  # renamed: still pinned, by id
        host.guard_lists(self.cfg, "after")
        with closing(db.connect(self.db)) as con:
            self.assertEqual(lists.crate_tracks(con, 10), [1, 2])
            self.assertEqual(lists.playlist_tracks(con, 20), [[3, 1, "x"], [1, 2, "y"]])
        self.assertIn("pin crate id 10: put back 1 track(s), took out 1", self.cfg.actions_log.read_text())
        backups = len(list(self.cfg.backup_dir.iterdir()))
        host.guard_lists(self.cfg, "before")  # nothing differs now: no backup, no write
        self.assertEqual(len(list(self.cfg.backup_dir.iterdir())), backups)

    def test_a_damaged_settings_file_stops_and_says_so(self):
        (self.cfg.state_dir / "protection.json").write_text("{oops")
        self.sql("DELETE FROM crates WHERE id = 12")
        with self.assertLogs("cratekeeper", "ERROR"):
            host.guard_lists(self.cfg, "after")
        host.notify.assert_called()

    def test_launch_order(self):
        calls = []
        for name in ("guard_lists", "unpark_hidden", "apply_mods", "park_hidden", "take_snapshot"):
            patcher = mock.patch.object(host, name, side_effect=lambda *a, n=name: calls.append((n, a[-1] if n != "take_snapshot" else "")))
            patcher.start()
            self.addCleanup(patcher.stop)
        with mock.patch.object(host, "start_live", return_value=(mock.Mock(), [])), \
                mock.patch.object(host.subprocess, "run", return_value=mock.Mock(returncode=0)):
            host._launch(self.cfg)
        self.assertEqual(calls, [(n, when) for when in ("before", "after") for n in
                                 ("guard_lists", "unpark_hidden", "apply_mods", "park_hidden")] and
                         [("guard_lists", "before"), ("unpark_hidden", "before"), ("apply_mods", "before"),
                          ("park_hidden", "before"), ("take_snapshot", ""), ("guard_lists", "after"),
                          ("unpark_hidden", "after"), ("apply_mods", "after"), ("park_hidden", "after"),
                          ("take_snapshot", "")])


class Hiding(Library):
    """Hidden from Mixxx only: parked while Mixxx could see it, back in the library for the mods
    during each pass; its tracks kept out of every mod's additions."""

    def setUp(self):
        super().setUp()
        self.installed = []
        patcher = mock.patch.object(host.mods, "load", side_effect=lambda *a: (self.installed, []))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_maintenance_shows_everything_performance_hides_again(self):
        from cratekeeper.mods import Owns

        class Gig:
            name, version, owns = "gig", "0", Owns(crates=frozenset({"House"}), playlist_prefixes=frozenset({"Set"}))

            def performance_hide(self, con):
                return ["House", "Old"], ["Set"]  # Old isn't its own: left alone

        self.installed = [Gig()]
        host.set_hidden(self.cfg, [10], True)
        host.set_protection(self.cfg, "playlists", 20, "restore", created="d")
        for _ in self.passes():
            pass
        s = self.snap()
        self.assertEqual((sorted(s["crates"]), sorted(s["playlists"])), (["12"], []))  # Gig, House and Set out
        self.assertEqual(host.hidden(self.cfg)["by_mods"], {"crates": {11: "gig"}, "playlists": {20: "gig"}})
        self.assertIn("hide playlist 'Set' (id 20, 2 tracks) for gig", self.cfg.actions_log.read_text())
        self.sql("INSERT INTO Playlists (id, name, position, hidden, date_created) VALUES (20, 'New', 3, 0, 'n')")
        host.set_mode(self.cfg, "maintenance")
        with closing(db.connect(self.db)) as con:
            self.assertEqual(host.hidden_tracks(self.cfg, con), set())  # your hidden crates' tracks count again
        for _ in self.passes():
            pass
        s = self.snap()
        self.assertEqual(sorted(s["crates"]), ["10", "11", "12"])
        self.assertEqual(s["crates"]["10"]["tracks"], [1, 2])
        sets = [i for i, p in s["playlists"].items() if p["name"] == "Set"]
        self.assertEqual((len(sets), s["playlists"][sets[0]]["tracks"]), (1, [[3, 1, "x"], [1, 2, "y"]]))
        self.assertEqual(host.protection(self.cfg)["playlists"],  # Mixxx gave id 20 away: protection followed
                         {int(sets[0]): {"level": "restore", "date_created": "d"}})
        self.assertEqual(host.deleted(self.cfg), [])  # never mistaken for a deletion
        self.assertIn("show playlist 'Set' again", self.cfg.actions_log.read_text())
        host.set_mode(self.cfg, "performance")
        for _ in self.passes():
            pass
        self.assertEqual(sorted(self.snap()["crates"]), ["12"])
        self.assertEqual([p["name"] for p in self.snap()["playlists"].values()], ["New"])

    def passes(self, n=1):  # what a launch does around the mods, minus Mixxx
        for _ in range(n):
            host.guard_lists(self.cfg, "before")
            host.unpark_hidden(self.cfg, "before")
            yield  # the mods run here
            host.park_hidden(self.cfg, "before")
            host.take_snapshot(self.cfg)

    def test_hidden_from_mixxx_but_there_for_the_mods(self):
        host.set_protection(self.cfg, "crates", 10, "keep")
        host.set_hidden(self.cfg, [10], True)
        self.assertEqual(self.snap()["crates"]["10"]["tracks"], [1, 2])  # nothing happens until a pass
        for _ in self.passes():
            self.assertIn("10", self.snap()["crates"])  # first pass: still there while the mods run
        self.assertNotIn("10", self.snap()["crates"])  # parked: Mixxx won't see it
        labels = lambda: sorted(b.name.split("-", 3)[-1] for b in self.cfg.backup_dir.iterdir())
        self.assertEqual(labels(), ["before-hide.sqlite"])  # hidden for the first time
        for _ in self.passes(2):
            self.assertEqual(self.snap()["crates"]["10"]["tracks"], [1, 2])  # back for the mods, same id
        self.assertNotIn("10", self.snap()["crates"])
        self.assertEqual(set(labels()), {"before-hide.sqlite", "before-hidden.sqlite"})  # putting back: backed up
        self.assertEqual(self.cfg.actions_log.read_text().count("hide crate 'Gig' (id 10, 2 tracks)"), 1)
        self.assertEqual(host.deleted(self.cfg), [])  # never mistaken for a deletion
        host.set_hidden(self.cfg, [10], False)
        for _ in self.passes():
            pass
        self.assertEqual(self.snap()["crates"]["10"],
                         {"name": "Gig", "show": 1, "locked": 1, "autodj_source": 0, "tracks": [1, 2]})
        h = host.hidden(self.cfg)
        self.assertEqual((h["want"], h["parked"], h["visiting"]), (set(), {}, set()))
        self.assertEqual(self.cfg.actions_log.read_text().count("show crate 'Gig' again (id 10, 2 tracks)"), 1)
        self.assertEqual(host.protected(self.cfg), {10: "keep"})  # by id: the same crate throughout

    def test_a_crash_mid_pass_loses_nothing(self):
        host.set_hidden(self.cfg, [10], True)
        for _ in self.passes():
            pass
        host.unpark_hidden(self.cfg, "before")  # the launcher dies before parking it again
        for _ in self.passes():  # the next launch carries on
            pass
        self.assertNotIn("10", self.snap()["crates"])
        self.assertEqual(host.hidden(self.cfg)["parked"][10]["tracks"], [1, 2])
        h = host.hidden(self.cfg)  # the file written, the database not (parking rolled back)
        self.sql("INSERT INTO crates (id, name) VALUES (10, 'Gig')", "INSERT INTO crate_tracks VALUES (10, 1), (10, 2)")
        for _ in self.passes():
            pass
        self.assertNotIn("10", self.snap()["crates"])
        self.assertEqual(host.hidden(self.cfg)["parked"][10]["tracks"], [1, 2])

    def test_mods_edit_hidden_crates_but_never_add_hidden_tracks_elsewhere(self):
        from cratekeeper import mods
        from cratekeeper.mods import Change, Owns

        class Catchall:  # like cratesync: every crate no other mod names
            name, version, owns = "cs", "0", Owns(other_crates=True)

            def session(self, ctx):
                with ctx.write():
                    ctx.add_to_crate("Gig", 4)  # into the hidden crate: fine
                    ctx.remove_from_crate("Gig", 1)
                    ctx.add_to_crate("House", 2)  # a hidden crate's track elsewhere: left out

        class Plan:
            name, version, owns = "p", "0", Owns(crates=frozenset({"Next"}))

            def plan(self, con):
                return [Change("add_to_crate", t, crate="Next") for t in (2, 3)]

        host.set_hidden(self.cfg, [10], True)  # Gig: tracks 1 and 2
        for _ in self.passes(2):
            _, warnings = mods.run(self.db, [Catchall(), Plan()], self.tmp / "bk", self.cfg.actions_log,
                                   dry_run=False, hidden=host.mod_hidden(self.cfg))
            self.assertEqual(warnings, [])
        self.assertNotIn("10", self.snap()["crates"])  # hidden again, with the mod's edits kept
        self.assertEqual(host.hidden(self.cfg)["parked"][10]["tracks"], [2, 4])
        with closing(db.connect(self.db)) as con:
            self.assertEqual((sorted(db.crate_members(con, "Next")), sorted(db.crate_members(con, "House"))), ([3], [3]))

    def test_live_writes_leave_hidden_tracks_out_at_once(self):
        from cratekeeper import live
        from cratekeeper.mods import Owns

        class LiveMod:
            name, version, owns = "suggest-next", "0", Owns(crates=frozenset({"House"}), live=True)

        w = live.LiveWriter(self.db, LiveMod(), set, dict, lambda con: host.hidden_tracks(self.cfg, con))
        host.set_hidden(self.cfg, [10], True)  # mid-gig: not parked yet, but its tracks are out already
        with mock.patch.object(db, "mixxx_running", return_value=True):
            self.assertTrue(w.set_crate("House", [1, 3, 4]))
        self.assertEqual(lists.crate_tracks(db.connect(self.db), 11), [3, 4])
        for _ in self.passes():  # and once parked, from its saved track list
            pass
        with mock.patch.object(db, "mixxx_running", return_value=True):
            self.assertTrue(w.set_crate("House", [2, 3]))
        self.assertEqual(lists.crate_tracks(db.connect(self.db), 11), [3])

if __name__ == "__main__":
    unittest.main()
