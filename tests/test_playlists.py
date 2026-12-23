import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from cratekeeper import db, host, lists, mods
from cratekeeper.mods import Owns, Refused
from cratekeeper.testing import make_db, session

B2B = "B2B · "


class Mod:
    name, version, owns = "b2b", "0", Owns(playlist_prefixes=frozenset({B2B}))


class Playlists(unittest.TestCase):
    """Mods make, fill and delete their own playlists (Owns.playlist_prefixes)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "mixxxdb.sqlite"
        self.log = self.tmp / "actions.log"
        make_db(self.db, [(str(self.tmp / f"{c}.mp3"), 0) for c in "abcd"], str(self.tmp))
        patcher = mock.patch.object(db, "mixxx_running", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        with closing(db.connect(self.db, write=True)) as con, db.write(con):
            con.execute("INSERT INTO Playlists (id, name, position, hidden, date_created) VALUES"
                        " (1, 'Auto DJ', 1, 1, NULL), (2, 'B2B · mine by hand', 2, 0, 'h')")

    def tracks(self, con, name):
        pid = con.execute("SELECT id FROM Playlists WHERE name = ? AND hidden = 0", (name,)).fetchone()[0]
        return [r[:2] for r in lists.playlist_tracks(con, pid)]

    def test_made_in_order_then_deleted(self):
        name = B2B + "Sam"
        with session(self.db, Mod()) as ctx:
            with ctx.write():
                for tid in (3, 1, 3):  # in order; a playlist may hold a track twice
                    ctx.add_to_playlist(name, tid)
            self.assertEqual(self.tracks(ctx.con, name), [[3, 1], [1, 2], [3, 3]])
            pid, pos, hidden, created = ctx.con.execute(
                "SELECT id, position, hidden, date_created FROM Playlists WHERE name = ?", (name,)).fetchone()
            self.assertEqual((pos, hidden), (3, 0))  # after every other playlist, Auto DJ's included
        self.assertIn(f"b2b: create playlist {name!r} (id {pid}, created {created!r})", self.log.read_text())
        self.assertEqual(mods.playlist_records(self.log), {("b2b", pid, created)})
        with session(self.db, Mod()) as ctx:  # a later session: actions.log is the record
            with ctx.write():
                ctx.add_to_playlist(name, 4)
                ctx.delete_playlist(name, "stick ejected")
            self.assertIsNone(ctx.con.execute("SELECT 1 FROM Playlists WHERE name = ?", (name,)).fetchone())
            self.assertIsNone(ctx.con.execute("SELECT 1 FROM PlaylistTracks WHERE playlist_id = ?", (pid,)).fetchone())
        self.assertIn(f"delete playlist {name!r} (id {pid}, created {created!r}, 4 tracks): stick ejected",
                      self.log.read_text())
        self.assertEqual(mods.playlist_records(self.log), set())

    def test_only_its_own(self):
        with session(self.db, Mod()) as ctx:
            for body in (lambda: ctx.add_to_playlist("Not mine", 1),  # outside the claim
                         lambda: ctx.add_to_playlist(B2B + "mine by hand", 1),  # claimed, but you made it
                         lambda: ctx.delete_playlist(B2B + "mine by hand"),
                         lambda: ctx.delete_playlist(B2B + "none")):
                with self.assertRaises(Refused), ctx.write():
                    body()
            with ctx.write():
                ctx.add_to_playlist(B2B + "x", 1)
        with closing(db.connect(self.db, write=True)) as con, db.write(con):  # reused id, another playlist
            pid = con.execute("SELECT id FROM Playlists WHERE name = ?", (B2B + "x",)).fetchone()[0]
            con.execute("UPDATE Playlists SET date_created = 'later' WHERE id = ?", (pid,))
        with session(self.db, Mod()) as ctx, self.assertRaises(Refused), ctx.write():
            ctx.delete_playlist(B2B + "x")

    def test_pinned_locked_and_hidden_tracks(self):
        with session(self.db, Mod()) as ctx, ctx.write():
            ctx.add_to_playlist(B2B + "x", 1)
        with closing(db.connect(self.db)) as con:
            pid, created = con.execute("SELECT id, date_created FROM Playlists WHERE name = ?", (B2B + "x",)).fetchone()
        ctx_args = dict(playlist_levels={pid: {"level": "pin", "date_created": created}})
        with closing(db.connect(self.db, write=True)) as con:
            ctx = mods.Session(con, Mod(), set(), "before", False, self.db, self.log, **ctx_args)
            for body in (lambda: ctx.add_to_playlist(B2B + "x", 2), lambda: ctx.delete_playlist(B2B + "x")):
                with self.assertRaises(Refused), ctx.write():
                    body()
        with closing(db.connect(self.db, write=True)) as con, db.write(con):
            con.execute("UPDATE Playlists SET locked = 1 WHERE id = ?", (pid,))
        with session(self.db, Mod()) as ctx, self.assertRaises(Refused), ctx.write():
            ctx.add_to_playlist(B2B + "x", 2)
        with closing(db.connect(self.db, write=True)) as con:
            ctx = mods.Session(con, Mod(), set(), "before", False, self.db, self.log, hidden=mods.Hidden(frozenset({2})))
            with ctx.write():
                ctx.add_to_playlist(B2B + "y", 2)  # left out, not refused
            self.assertIsNone(con.execute("SELECT 1 FROM Playlists WHERE name = ?", (B2B + "y",)).fetchone())

    def test_still_its_own_after_coming_back_at_a_new_id(self):
        name = B2B + "x"
        with session(self.db, Mod()) as ctx, ctx.write():
            ctx.add_to_playlist(name, 1)
        cfg = host.Config(mixxx_db=self.db, mixxx_cmd=["true"], state_dir=self.tmp / "state", actions_log=self.log)

        class Hides(Mod):
            def performance_hide(self, con):
                return [], [name]
        with mock.patch.object(host.mods, "load", return_value=([Hides()], [])), mock.patch.object(host, "notify"):
            host.park_hidden(cfg, "before")
            with closing(db.connect(self.db, write=True)) as con, db.write(con):  # Mixxx gives its id away
                old = int(next(iter(host.hidden(cfg)["playlists_parked"])))
                con.execute("INSERT INTO Playlists (id, name, position, hidden, date_created) VALUES (?, 'New', 9, 0, 'n')",
                            (old,))
            host.unpark_hidden(cfg, "before")
        self.assertIn(", was %d)" % old, self.log.read_text())
        with session(self.db, Mod()) as ctx:
            with ctx.write():
                ctx.add_to_playlist(name, 2)
            self.assertEqual(self.tracks(ctx.con, name), [[1, 1], [2, 2]])
            with ctx.write():
                ctx.delete_playlist(name)
        self.assertEqual(mods.playlist_records(self.log), set())

    def test_dry_run_logs_nothing(self):
        with session(self.db, Mod(), dry_run=True) as ctx, ctx.write():
            ctx.add_to_playlist(B2B + "x", 1)
        self.assertFalse(self.log.exists())
        with closing(db.connect(self.db)) as con:
            self.assertIsNone(con.execute("SELECT 1 FROM Playlists WHERE name = ?", (B2B + "x",)).fetchone())

    def test_prefixes_are_vetted(self):
        m = lambda n, *p: type(n, (), {"name": n, "version": "0", "owns": Owns(playlist_prefixes=frozenset(p)),
                                       "session": lambda self, ctx: None})()
        ok, warnings = mods.vet([m("a", "B2B · "), m("b", "B2B · Sam"), m("c", "Other")])
        self.assertEqual(([x.name for x in ok], len(warnings)), (["c"], 2))  # both sides of an overlap
        self.assertIn("empty playlist prefix", mods.vet([m("d", "")])[1][0])


class PerformanceOnly(unittest.TestCase):
    """performance_only(con): recorded at every pass and launch, in both modes, for exports to read."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "mixxxdb.sqlite"
        make_db(self.db, [(str(self.tmp / "a.mp3"), 0)], str(self.tmp))
        mock.patch.object(db, "mixxx_running", return_value=False).start()
        self.addCleanup(mock.patch.stopall)
        with closing(db.connect(self.db, write=True)) as con, db.write(con):
            con.execute("INSERT INTO crates (id, name) VALUES (10, '~Suggested next'), (11, 'House')")
            con.execute("INSERT INTO Playlists (id, name, position, hidden, date_created) VALUES"
                        " (20, 'B2B · live', 1, 0, 'd'), (21, 'Set', 2, 0, 'e')")
        self.cfg = host.Config(mixxx_db=self.db, mixxx_cmd=["true"], state_dir=self.tmp / "state",
                               actions_log=self.tmp / "actions.log", live_mods=("suggest-next",))

        class Suggest:
            name, version = "suggest-next", "0"
            owns = Owns(crates=frozenset({"~Suggested next"}), playlist_prefixes=frozenset({"B2B · "}), live=True)

            def performance_only(self, con):
                return ["~Suggested next", "House"], ["B2B · live", "Set"]  # House and Set aren't its own

        for name, kw in (("load", dict(side_effect=lambda *a: ([Suggest()], []))), ("notify", {})):
            patcher = mock.patch.object(host.mods if name == "load" else host, name, **kw)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_recorded_each_pass_in_both_modes(self):
        self.assertEqual(host.performance_only(self.cfg), {"crates": {}, "playlists": {}})  # never launched
        want = {"crates": {10: "suggest-next"}, "playlists": {20: "suggest-next"}}
        for m in ("maintenance", "performance"):
            host.set_mode(self.cfg, m)
            (self.cfg.state_dir / "performance_only.json").unlink(missing_ok=True)
            host.park_hidden(self.cfg, "before")
            self.assertEqual(host.performance_only(self.cfg), want)
        with closing(db.connect(self.db)) as con:  # neither hidden by it: only exports leave them out
            self.assertEqual(len(lists.snapshot(con)["playlists"]), 2)
        (self.cfg.state_dir / "performance_only.json").write_text("[1")
        with self.assertRaises(ValueError):
            host.performance_only(self.cfg)

    def test_a_live_crate_made_at_launch_counts_at_once(self):
        with closing(db.connect(self.db, write=True)) as con, db.write(con):
            con.execute("DELETE FROM crates WHERE id = 10")
        host.start_live(self.cfg)[0].set()
        cid = db.crate_id(db.connect(self.db), "~Suggested next")
        self.assertEqual(host.performance_only(self.cfg)["crates"], {cid: "suggest-next"})


if __name__ == "__main__":
    unittest.main()
