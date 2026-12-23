import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cratekeeper import db, mods
from cratekeeper.mods import Owns, Refused
from cratekeeper.testing import make_db, session


class Mod:
    name, version, owns = "b2b", "0", Owns(guest_tracks=True)


class GuestTracks(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "mixxxdb.sqlite"
        make_db(self.db, [(str(self.tmp / "a.mp3"), 0)], str(self.tmp))
        self.guest = self.tmp / "stick" / "g.mp3"
        self.guest.parent.mkdir()
        self.guest.write_bytes(b"x" * 10)
        patcher = mock.patch.object(db, "mixxx_running", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_add_hide_and_add_again(self):
        row = {"artist": "G", "title": "Tune", "bpm": 174.0, "beats": b"\x01\x02", "played": 1}
        with session(self.db, Mod()) as ctx:
            with self.assertRaises(ValueError):  # copies only what's another library's own, not its play history
                with ctx.write():
                    ctx.add_track(str(self.guest), row, [])
            del row["played"]
            with ctx.write():
                tid = ctx.add_track(str(self.guest), row, [{"type": 1, "position": 88.5, "hotcue": 0, "label": "drop"}])
            self.assertEqual(db.track_id(ctx.con, str(self.guest)), tid)
            got = ctx.con.execute("SELECT artist, bpm, beats, played, mixxx_deleted FROM library WHERE id = ?", (tid,)).fetchone()
            self.assertEqual(tuple(got), ("G", 174.0, b"\x01\x02", 0, 0))
            self.assertEqual([p for _, p in db.hot_cues(ctx.con, tid)], [88.5])
            with self.assertRaises(Refused), ctx.write():  # never a host track
                ctx.hide_added_track(1)
            with ctx.write():
                ctx.hide_added_track(tid, "stick ejected")
            self.assertIsNone(db.track_id(ctx.con, str(self.guest)))
        log = (self.tmp / "actions.log").read_text()
        self.assertIn(f"b2b: add track {str(self.guest)!r} (id {tid})", log)
        self.assertEqual(mods.track_records(self.tmp / "actions.log"), {tid: "b2b"})
        with session(self.db, Mod()) as ctx:  # a later session: actions.log is the record
            with ctx.write():
                self.assertEqual(ctx.add_track(str(self.guest), {"title": "Tune 2"}, []), tid)
            self.assertEqual(db.track_id(ctx.con, str(self.guest)), tid)
            self.assertEqual(db.hot_cues(ctx.con, tid), [])
            with self.assertRaises(Refused), ctx.write():  # visible already
                ctx.add_track(str(self.guest), {}, [])

    def test_needs_the_claim_and_never_takes_over_a_host_track(self):
        with session(self.db, type("Other", (), {"name": "x", "version": "0", "owns": Owns()})()) as ctx:
            with self.assertRaises(Refused), ctx.write():
                ctx.add_track(str(self.guest), {}, [])
        with session(self.db, Mod()) as ctx:
            with self.assertRaises(Refused), ctx.write():
                ctx.add_track(str(self.tmp / "a.mp3"), {}, [])

    def test_only_one_mod_adds_tracks(self):
        other = type("Other", (), {"name": "y", "version": "0", "owns": Owns(guest_tracks=True), "session": lambda s, c: None})()
        b2b = type("B", (Mod,), {"session": lambda s, c: None})()
        self.assertEqual(mods.vet([b2b, other])[0], [])
