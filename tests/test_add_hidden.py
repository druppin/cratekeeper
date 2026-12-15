import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cratekeeper import db
from cratekeeper.mods import Owns, Refused
from cratekeeper.testing import make_db, session


class Tracks:
    name, version, owns = "sync", "0", Owns(tracks=True)


class Crates:
    name, version, owns = "other", "0", Owns(crates=("X",))


class AddHidden(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "mixxxdb.sqlite"
        self.a = str(self.tmp / "m/a.mp3")
        make_db(self.db, [(self.a, 0)], str(self.tmp / "m"))
        self.q = self.tmp / "m/_quarantine/x.mp3"
        self.q.parent.mkdir(parents=True)
        self.q.write_bytes(b"x" * 10)
        patcher = mock.patch.object(db, "mixxx_running", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_file_gets_a_hidden_row_once(self):
        with session(self.db, Tracks()) as ctx:
            with ctx.write():
                tid = ctx.add_hidden(self.q, "quarantined")
            self.assertIsNone(db.track_id(ctx.con, str(self.q)))  # not shown
            self.assertEqual(db.track_id(ctx.con, str(self.q), hidden=True), tid)  # but held: a rescan skips it
            self.assertEqual(tuple(ctx.con.execute("SELECT filesize, fs_deleted FROM track_locations t JOIN library l "
                                             "ON l.location = t.id WHERE l.id = ?", (tid,)).fetchone()), (10, 0))
            with self.assertRaises(Refused), ctx.write():
                ctx.add_hidden(self.q)
            with self.assertRaises(Refused), ctx.write():  # a shown track's file too
                ctx.add_hidden(self.a)
        self.assertIn(f"sync: add hidden {str(self.q)!r} (id {tid}) (quarantined)",
                      (self.tmp / "actions.log").read_text())

    def test_needs_tracks(self):
        with session(self.db, Crates()) as ctx, self.assertRaises(Refused), ctx.write():
            ctx.add_hidden(self.q)


if __name__ == "__main__":
    unittest.main()
