import datetime
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from mixxx_harness import db, host, lists
from mixxx_harness.testing import make_db


class Lists(unittest.TestCase):
    """Snapshots, deletions noticed, protected ones put back, pinned track lists kept."""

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
        self.assertIn("harness: restore crate 'House'", self.cfg.actions_log.read_text())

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
        self.assertIn("harness: restore crate 'Gig' (id 10, 2 tracks)", log)
        self.assertIn("harness: restore playlist 'Set' (id 20, 2 tracks)", log)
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
        with self.assertLogs("mixxx_harness", "ERROR"):
            host.guard_lists(self.cfg, "after")
        host.notify.assert_called()

    def test_launch_order(self):
        calls = []
        for name in ("guard_lists", "apply_mods", "take_snapshot"):
            patcher = mock.patch.object(host, name, side_effect=lambda *a, n=name: calls.append((n, a[-1] if n != "take_snapshot" else "")))
            patcher.start()
            self.addCleanup(patcher.stop)
        with mock.patch.object(host, "start_live", return_value=(mock.Mock(), [])), \
                mock.patch.object(host.subprocess, "run", return_value=mock.Mock(returncode=0)):
            host._launch(self.cfg)
        self.assertEqual(calls, [("guard_lists", "before"), ("apply_mods", "before"), ("take_snapshot", ""),
                                 ("guard_lists", "after"), ("apply_mods", "after"), ("take_snapshot", "")])


if __name__ == "__main__":
    unittest.main()
