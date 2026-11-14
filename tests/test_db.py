import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mixxx_harness import db
from mixxx_harness.testing import make_db


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "mixxxdb.sqlite"
        patcher = mock.patch.object(db, "mixxx_running", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)


class MixxxDb(Base):
    def test_reads_and_writes(self):
        a = str(self.tmp / "m/A/a.mp3")
        make_db(self.db, [(a, 5), (str(self.tmp / "m/B/b.mp3"), 0)], str(self.tmp / "m"))
        con = db.connect(self.db, write=True)
        self.assertEqual(db.track_id(con, a), 1)
        self.assertEqual(db.hot_cue_counts(con), {1: 5, 2: 0})
        with db.write(con):
            db.add_to_crate(con, "Gig", 1)
            db.add_to_crate(con, "Gig", 1)  # idempotent
            db.update_metadata(con, 1, {"genre": "dnb, darkstep"})
            db.set_bpm_lock(con, 2)
        self.assertEqual(db.crate_members(con, "Gig"), {1: a})
        self.assertEqual(con.execute("SELECT genre FROM library WHERE id = 1").fetchone()[0], "dnb, darkstep")
        self.assertEqual([tuple(r) for r in con.execute("SELECT id, bpm_lock FROM library ORDER BY id")], [(1, 0), (2, 1)])
        with self.assertRaises(ValueError):
            with db.write(con):
                db.update_metadata(con, 1, {"location": 9})
        with db.write(con):
            db.remove_track(con, 1)
        self.assertEqual(db.crate_members(con, "Gig"), {})
        self.assertIsNone(db.track_id(con, a))

    def test_swap_locations_merges_a_fresh_row_back(self):
        old, new = str(self.tmp / "m/A/old.mp3"), str(self.tmp / "m/A/new.mp3")
        make_db(self.db, [(old, 4), (new, 0)], str(self.tmp / "m"))
        con = db.connect(self.db, write=True)
        with db.write(con):
            db.update_metadata(con, 1, {"comment": "triple dropper"})
            db.swap_locations(con, 1, 2)
            db.remove_track(con, 2)
        self.assertEqual((db.track_id(con, new), db.track_path(con, 1), db.track_path(con, 2)), (1, new, old))
        self.assertEqual(len(db.hot_cues(con, 1)), 4)
        self.assertIsNone(db.track_id(con, old))
        self.assertEqual(db.track_id(con, old, hidden=True), 2)  # a hidden row still holds its path

    def test_failed_transaction_rolls_back(self):
        make_db(self.db, [(str(self.tmp / "a.mp3"), 0)], str(self.tmp))
        con = db.connect(self.db, write=True)
        with self.assertRaises(KeyError):
            with db.write(con):
                db.add_to_crate(con, "Gig", 1)
                raise KeyError("boom")
        self.assertEqual(db.crate_members(con, "Gig"), {})

    def test_refuses_writes_while_mixxx_runs(self):
        make_db(self.db, [], str(self.tmp))
        con = db.connect(self.db, write=True)
        with mock.patch.object(db, "mixxx_running", return_value=True):
            with self.assertRaises(db.MixxxRunning):
                db.connect(self.db, write=True)
            with self.assertRaises(db.MixxxRunning):
                with db.write(con):
                    pass
            db.connect(self.db).close()  # reading is fine
        with self.assertRaises(sqlite3.OperationalError):
            db.connect(self.db).execute("INSERT INTO crates (name) VALUES ('x')")  # read-only connection

    def test_refuses_writes_to_an_unverified_schema(self):
        make_db(self.db, [], str(self.tmp))
        self.assertEqual(db.schema_version(db.connect(self.db)), "39")
        for version in ("40", None):
            raw = sqlite3.connect(self.db)
            if version:
                raw.execute("UPDATE settings SET value = ? WHERE name = 'mixxx.schema.version'", (version,))
            else:
                raw.execute("DELETE FROM settings WHERE name = 'mixxx.schema.version'")
            raw.commit()
            raw.close()
            with self.assertRaises(db.UnverifiedSchema):
                db.connect(self.db, write=True)
            self.assertEqual(db.crates(db.connect(self.db)), [])  # reading still works

    def test_backup_is_a_full_copy(self):
        make_db(self.db, [(str(self.tmp / "a.mp3"), 4)], str(self.tmp))
        copy = db.backup(self.db, self.tmp / "bk" / "copy.sqlite")
        self.assertEqual(db.hot_cue_counts(db.connect(copy)), {1: 4})

class MixxxRunningWindows(unittest.TestCase):
    def check(self, stdout):
        done = mock.Mock(stdout=stdout)
        with mock.patch.object(db.os, "name", "nt"), mock.patch.object(db.subprocess, "run", return_value=done):
            return db.mixxx_running()

    def test_tasklist(self):
        self.assertTrue(self.check('"System","4","Services","0","148 K"\n"Mixxx.exe","9","Console","1","1 K"\n'))
        self.assertFalse(self.check('"mixxx-harness.exe","9","Console","1","1 K"\n'))
        self.assertFalse(self.check('INFO: No tasks are running which match the specified criteria.\n'))


if __name__ == "__main__":
    unittest.main()
