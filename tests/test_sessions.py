import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cratekeeper import db, mods
from cratekeeper.mods import Change, Owns, Refused
from cratekeeper.testing import make_db

OWNS_TRACKS = Owns(other_crates=True, fields=frozenset({"genre"}), tracks=True)


class SessionMod:
    def __init__(self, name, owns, body):
        self.name, self.version, self.owns, self.body = name, "0", owns, body

    def session(self, ctx):
        self.body(ctx)


class PlanMod:
    def __init__(self, name, owns, changes):
        self.name, self.version, self.owns, self.changes = name, "0", owns, changes

    def plan(self, con):
        return self.changes


class Sessions(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "mixxxdb.sqlite"
        make_db(self.db, [(str(self.tmp / "a.mp3"), 4), (str(self.tmp / "b.mp3"), 0)], str(self.tmp))
        patcher = mock.patch.object(db, "mixxx_running", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.log = self.tmp / "actions.log"

    def run_mods(self, ms, dry_run=False):
        return mods.run(self.db, ms, self.tmp / "bk", self.log, dry_run=dry_run, when="after")

    def members(self, crate):
        return list(db.crate_members(db.connect(self.db), crate))

    def digest(self):
        return hashlib.sha256(self.db.read_bytes()).hexdigest()

    def test_a_sequence_commits_and_reads_its_own_writes(self):
        seen = []

        def body(ctx):
            self.assertEqual(ctx.when, "after")
            with ctx.write():
                ctx.add_to_crate("Gig", 1)
                seen.append(list(db.crate_members(ctx.con, "Gig")))  # read inside the transaction
                ctx.update_metadata(1, {"genre": "dnb"})
                ctx.set_bpm_lock(2)
            with ctx.write():
                ctx.remove_from_crate("Gig", 1, why="not marked yet")
                ctx.add_to_crate("Gig", 2)

        done, warnings = self.run_mods([SessionMod("cs", OWNS_TRACKS, body)])
        self.assertEqual((warnings, seen, self.members("Gig")), ([], [[1]], [2]))
        self.assertEqual(len(done["cs"]), 5)
        self.assertIn("cs: track 1: remove from crate 'Gig' (not marked yet)", self.log.read_text())
        self.assertEqual(len(list((self.tmp / "bk").iterdir())), 1)

    def test_a_refused_commit_lets_go_of_the_library(self):
        reader = sqlite3.connect(self.db, isolation_level=None)
        outcomes = []

        def body(ctx):
            with ctx._as_core():
                ctx.con.execute("PRAGMA busy_timeout = 0")
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM library").fetchall()  # a dashboard reading at that moment
            try:
                with ctx.write():
                    ctx.add_to_crate("Gig", 1)
            except sqlite3.OperationalError as e:
                outcomes.append(str(e))
            reader.execute("COMMIT")
            with ctx.write():  # was "cannot start a transaction within a transaction"
                ctx.add_to_crate("Gig", 2)

        done, warnings = self.run_mods([SessionMod("cs", OWNS_TRACKS, body)])
        self.assertEqual((warnings, outcomes, self.members("Gig")), ([], ["database is locked"], [2]))
        db.backup(self.db, self.tmp / "copy.sqlite")  # what hung a real launch: the lock was never let go

    def test_new_cues_only_on_tracks_without_hot_cues_and_only_with_the_claim(self):
        guesser = Owns(crates=frozenset({"Cues: review"}), new_cues=True)

        def body(ctx):
            with ctx.write():
                ids = ctx.add_hot_cues(2, [(100.0, 0x0044FF, "guess"), (200.5, 0x0044FF, "guess")])
                ctx.set_cue_look(ids[0], 0xFF8000, "")

        done, warnings = self.run_mods([SessionMod("cg", guesser, body)])
        self.assertEqual(warnings, [])
        rows = db.connect(self.db).execute("SELECT hotcue, type, position, length, color, label FROM cues "
                                           "WHERE track_id = 2 AND hotcue >= 0 ORDER BY hotcue").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(0, 1, 100, 0, 0xFF8000, ""), (1, 1, 200.5, 0, 0x0044FF, "guess")])

        def onto_cued(ctx):
            with ctx.write():
                ctx.add_hot_cues(1, [(1.0, 0, "")])

        before = self.digest()
        _, warnings = self.run_mods([SessionMod("cg", guesser, onto_cued)])
        self.assertIn("already has hot cues", warnings[0])  # track 1 has 4: never added to, never overwritten
        for owns in (OWNS_TRACKS, Owns(crates=frozenset({"x"}))):
            _, warnings = self.run_mods([SessionMod("other", owns, body)])
            self.assertIn("not something other owns", warnings[0])
        self.assertEqual(self.digest(), before)

    def test_clear_cues_takes_hot_cues_intro_end_and_outro_start(self):
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO cues (track_id, type, position, length, hotcue) VALUES (1, 6, 10, 500, -1)")
        con.execute("INSERT INTO cues (track_id, type, position, length, hotcue) VALUES (1, 7, 9000, 1000, -1)")
        con.execute("INSERT INTO cues (track_id, type, position, length, hotcue) VALUES (1, 2, 10, 0, -1)")
        con.commit()
        con.close()

        def body(ctx):
            with ctx.write():
                self.assertEqual(ctx.clear_cues(1, why="another mix"), 4)

        _, warnings = self.run_mods([SessionMod("cs", OWNS_TRACKS, body)])
        self.assertEqual(warnings, [])
        con = db.connect(self.db)
        self.assertEqual(db.hot_cues(con, 1), [])
        rows = {r[0]: (r[1], r[2]) for r in con.execute("SELECT type, position, length FROM cues WHERE track_id = 1")}
        self.assertEqual(rows, {6: (10, 0), 7: (-1, 10000), 2: (10, 0)})
        self.assertIn("cleared (another mix)", Path(self.log).read_text())

    def test_crate_tracks_only_in_its_own_crate_and_never_over_a_locked_bpm(self):
        import struct
        grid = lambda bpm, first: (b"\x0a\x09\x09" + struct.pack("<d", bpm)  # noqa: E731  BeatGrid-2.0: BPM, first beat
                                   + b"\x12" + bytes([len(db._enc_varint(first)) + 1]) + b"\x08" + db._enc_varint(first))
        con = sqlite3.connect(self.db)
        con.execute("UPDATE library SET beats_version = 'BeatGrid-2.0', bpm = 87, bpm_lock = 0, beats = ?", (grid(87.0, 1000),))
        con.execute("INSERT INTO cues (track_id, type, position, length, hotcue) VALUES (2, 1, 50, 0, 0)")
        db.add_to_crate(con, "Cues: review", 1)
        con.commit()
        con.close()
        reviewer = Owns(crates=frozenset({"Cues: review"}), crate_tracks=True)
        cue1, cue2 = (db.connect(self.db).execute("SELECT min(id) FROM cues WHERE track_id = ?", (t,)).fetchone()[0] for t in (1, 2))

        def in_crate(ctx):
            with ctx.write():
                ctx.set_cue_position(cue1, 12345)
                ctx.set_cue_length(cue1, 0)
                ctx.set_bpm(1, 174)
                ctx.set_beats(1, grid(174.0, 2000))
                ctx.set_bpm_lock(1)

        _, warnings = self.run_mods([SessionMod("cg", reviewer, in_crate)])
        self.assertEqual(warnings, [])
        row = db.connect(self.db).execute("SELECT bpm, bpm_lock, beats, beats_version FROM library WHERE id = 1").fetchone()
        self.assertEqual((row[0], row[1], db.beat_frames(row[2], row[3])), (174, 1, [2000]))

        before = self.digest()
        for name, write in (("outside its crate: a cue", lambda ctx: ctx.set_cue_position(cue2, 1)),
                            ("outside its crate: a grid", lambda ctx: ctx.set_bpm(2, 174)),
                            ("over a locked BPM", lambda ctx: ctx.set_bpm(1, 90)),
                            ("unlocking", lambda ctx: ctx.set_bpm_lock(1, False))):
            def body(ctx, write=write):
                with ctx.write():
                    write(ctx)
            _, warnings = self.run_mods([SessionMod("cg", reviewer, body)])
            self.assertIn("not something cg owns", warnings[0], name)
        self.assertEqual(self.digest(), before)
        # any number of mods: beside cratesync's `tracks` and another crate_tracks holder, none is skipped
        others = [SessionMod("cs", OWNS_TRACKS, lambda ctx: None), SessionMod("cg", reviewer, lambda ctx: None),
                  SessionMod("b2", Owns(crates=frozenset({"Other"}), crate_tracks=True), lambda ctx: None)]
        self.assertEqual(mods.vet(others)[1], [])

    def test_intro_end_and_outro_start_only_where_unset(self):
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO cues (track_id, type, position, length, hotcue) VALUES (2, 6, 500, 0, -1)")  # no end
        con.execute("INSERT INTO cues (track_id, type, position, length, hotcue) VALUES (2, 7, -1, 90000, -1)")  # no start
        con.execute("INSERT INTO cues (track_id, type, position, length, hotcue) VALUES (1, 6, 500, 700, -1)")  # yours
        con.execute("INSERT INTO cues (track_id, type, position, length, hotcue) VALUES (1, 7, 60000, 30000, -1)")
        con.commit()
        con.close()
        guesser = Owns(new_cues=True)

        def body(ctx):
            with ctx.write():
                ctx.set_intro_end(2, 8000.0)
                ctx.set_outro_start(2, 70000.0)

        _, warnings = self.run_mods([SessionMod("cg", guesser, body)])
        self.assertEqual(warnings, [])
        q = "SELECT type, position, length FROM cues WHERE track_id = ? AND type IN (6, 7) ORDER BY type"
        self.assertEqual([tuple(r) for r in db.connect(self.db).execute(q, (2,))], [(6, 500, 7500), (7, 70000, 20000)])
        for call in (lambda ctx: ctx.set_intro_end(1, 9000.0), lambda ctx: ctx.set_outro_start(1, 65000.0),
                     lambda ctx: ctx.set_intro_end(2, 9000.0), lambda ctx: ctx.set_outro_start(2, 1.0)):
            def again(ctx, call=call):
                with ctx.write():
                    call(ctx)
            before = self.digest()
            _, warnings = self.run_mods([SessionMod("cg", guesser, again)])
            self.assertIn("already has", warnings[0])
            self.assertEqual(self.digest(), before)

    def test_only_one_mod_may_add_cues(self):
        a, b = (SessionMod(n, Owns(new_cues=True), lambda ctx: None) for n in "ab")
        _, warnings = mods.vet([a, b])
        self.assertEqual(len(warnings), 2)
        self.assertIn("new hot cues, intro/outro and cue colors is also claimed", warnings[0])

    def test_writing_around_the_guard_is_refused_by_sqlite(self):
        def body(ctx):
            with ctx.write():
                ctx.con.execute("INSERT INTO crates (name) VALUES ('sneaky')")

        for sql in ("DELETE FROM cues", "UPDATE library SET genre = 'x'", "DROP TABLE crates",
                    "PRAGMA user_version = 5", "COMMIT", "ATTACH 'x.db' AS x"):
            before = self.digest()
            done, warnings = self.run_mods([SessionMod("cs", OWNS_TRACKS,
                                                       lambda ctx, sql=sql: ctx.con.execute(sql))])
            self.assertIn("not authorized", warnings[0], sql)
            self.assertEqual(self.digest(), before, sql)
        _, warnings = self.run_mods([SessionMod("cs", OWNS_TRACKS, body)])
        self.assertIn("not authorized", warnings[0])
        self.assertEqual(db.connect(self.db).execute("SELECT count(*) FROM crates WHERE name = 'sneaky'").fetchone()[0], 0)

    def test_writes_outside_a_transaction_or_a_claim_are_refused(self):
        cases = [
            (OWNS_TRACKS, lambda ctx: ctx.add_to_crate("Gig", 1)),  # no ctx.write()
            (Owns(crates=frozenset({"Mine"})), lambda ctx: ctx.add_to_crate("Gig", 1)),
            (Owns(crates=frozenset({"Mine"})), lambda ctx: ctx.update_metadata(1, {"genre": "x"})),
            (Owns(crates=frozenset({"Mine"})), lambda ctx: ctx.remove_track(1)),
            (Owns(crates=frozenset({"Mine"})), lambda ctx: ctx.move_track(1, "/x.mp3")),
            (Owns(crates=frozenset({"Mine"})), lambda ctx: ctx.swap_locations(1, 2)),
            (Owns(crates=frozenset({"Mine"})), lambda ctx: ctx.copy_hot_cues(1, 2)),
            (Owns(crates=frozenset({"Mine"}), new_cues=True, crate_tracks=True), lambda ctx: ctx.clear_cues(1)),
            (Owns(crates=frozenset({"Mine"})), lambda ctx: ctx.set_cue_position(1, 0.0)),
            (Owns(crates=frozenset({"Mine"})), lambda ctx: ctx.set_cue_length(1, 0.0)),
            (Owns(crates=frozenset({"Mine"})), lambda ctx: ctx.set_beats(1, b"")),
            (Owns(crates=frozenset({"Mine"})), lambda ctx: ctx.set_bpm_lock(1)),
            (Owns(crates=frozenset({"Mine"})), lambda ctx: ctx.set_bpm(1, 174.0)),
            (OWNS_TRACKS, lambda ctx: ctx.update_metadata(1, {"title": "x"})),  # field not claimed
        ]
        for i, (owns, write) in enumerate(cases):
            def body(ctx, write=write, wrapped=i > 0):
                if wrapped:
                    with ctx.write():
                        write(ctx)
                else:
                    write(ctx)
            before = self.digest()
            _, warnings = self.run_mods([SessionMod("m", owns, body)])
            self.assertIn("Refused", warnings[0], i)
            self.assertEqual(self.digest(), before, i)

    def test_catch_all_crates_exclude_crates_other_mods_name(self):
        def body(ctx):
            with ctx.write():
                ctx.add_to_crate("Genre: dnb", 1)  # nobody names it: the catch-all owns it
            with ctx.write():
                ctx.add_to_crate("Suggested next", 1)  # named by the plan mod: refused

        suggest = PlanMod("suggest", Owns(crates=frozenset({"Suggested next"})), [])
        _, warnings = self.run_mods([SessionMod("cs", OWNS_TRACKS, body), suggest])
        self.assertEqual(self.members("Genre: dnb"), [1])
        self.assertEqual(self.members("Suggested next"), [])
        self.assertTrue(warnings and "Suggested next" in warnings[0], warnings)

    def test_dry_run_rolls_everything_back_and_reports_it(self):
        flags = []

        def body(ctx):
            flags.append(ctx.dry_run)
            with ctx.write():
                ctx.add_to_crate("Gig", 1)
                ctx.remove_track(2, why="test")

        before = self.digest()
        done, warnings = self.run_mods([SessionMod("cs", OWNS_TRACKS, body)], dry_run=True)
        self.assertEqual(done["cs"], ["track 1: add to crate 'Gig'", "track 2: hide from the library"])
        self.assertEqual((flags, warnings, self.digest()), ([True], [], before))
        self.assertFalse(self.log.exists())
        self.assertFalse((self.tmp / "bk").exists())

    def test_a_failing_session_keeps_its_committed_writes_and_others_run(self):
        def body(ctx):
            with ctx.write():
                ctx.add_to_crate("Gig", 1)
            with ctx.write():
                ctx.add_to_crate("Gig", 2)
                raise ConnectionError("pe1950 went away")

        other = PlanMod("other", Owns(crates=frozenset({"Mine"})), [Change("add_to_crate", 2, crate="Mine")])
        done, warnings = self.run_mods([SessionMod("cs", OWNS_TRACKS, body), other])
        self.assertEqual(self.members("Gig"), [1])  # first transaction kept, second rolled back
        self.assertEqual(self.members("Mine"), [2])
        self.assertIn("cs stopped: ConnectionError('pe1950 went away') (its writes before this were kept)", warnings)

    def test_session_writes_wait_for_mixxx_to_close(self):
        def body(ctx):
            with mock.patch.object(db, "mixxx_running", return_value=True):
                with ctx.write():
                    ctx.add_to_crate("Gig", 1)

        _, warnings = self.run_mods([SessionMod("cs", OWNS_TRACKS, body)])
        self.assertIn("MixxxRunning", warnings[0])
        self.assertEqual(self.members("Gig"), [])

    def test_only_one_catch_all_and_one_tracks_owner(self):
        for a, b in ((Owns(other_crates=True), Owns(other_crates=True)), (Owns(tracks=True), Owns(tracks=True))):
            ok, warnings = mods.vet([SessionMod("a", a, None), SessionMod("b", b, None)])
            self.assertEqual((ok, len(warnings)), ([], 2))
        ok, warnings = mods.vet([type("Nothing", (), {"name": "n", "version": "0", "owns": Owns()})()])
        self.assertEqual(ok, [])
        self.assertIn("neither plan(), session(), live(), performance_hide() nor performance_only()", warnings[0])


class RenameCrate(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "mixxxdb.sqlite"
        make_db(self.db, [(str(self.tmp / "a.mp3"), 4)], str(self.tmp))
        con = sqlite3.connect(self.db)
        con.executescript("INSERT INTO crates (name) VALUES ('House'), ('Taken'), ('Locked'), ('Theirs');"
                          "UPDATE crates SET locked = 1 WHERE name = 'Locked';"
                          "INSERT INTO crate_tracks (crate_id, track_id) SELECT id, 1 FROM crates WHERE name = 'House';")
        con.commit()
        con.close()
        patcher = mock.patch.object(db, "mixxx_running", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.log = self.tmp / "actions.log"

    def run_step(self, step, dry_run=False):
        seen = {}

        def body(ctx):
            seen["may"] = {c: ctx.may_write_crate(c) for c in ("House", "Theirs", "New name")}
            with ctx.write():
                step(ctx)
        other = PlanMod("other", Owns(crates=frozenset({"Theirs"})), [])
        _, warnings = mods.run(self.db, [SessionMod("s", Owns(other_crates=True), body), other], self.tmp / "bk",
                               self.log, dry_run=dry_run, when="after")
        return seen.get("may"), warnings

    def names(self):
        return {r[0]: r[1] for r in sqlite3.connect(self.db).execute("SELECT id, name FROM crates")}

    def test_rename_keeps_id_and_tracks_and_logs(self):
        before = self.names()
        may, warnings = self.run_step(lambda c: c.rename_crate("House", "House - all", why="from the dashboard"))
        self.assertEqual(warnings, [])
        self.assertEqual(may, {"House": True, "Theirs": False, "New name": True})
        cid = next(i for i, n in before.items() if n == "House")
        self.assertEqual(self.names()[cid], "House - all")
        self.assertEqual(list(db.crate_members(db.connect(self.db), "House - all")), [1])
        self.assertIn(f"s: rename crate 'House' to 'House - all' (id {cid}): from the dashboard", self.log.read_text())

    def test_refusals(self):
        cases = {"exists": lambda c: c.rename_crate("House", "Taken"),
                 "locked": lambda c: c.rename_crate("Locked", "Unlocked"),
                 "not something s owns": lambda c: c.rename_crate("Theirs", "Mine"),
                 "owns": lambda c: c.rename_crate("House", "Theirs"),  # onto another mod's name
                 "no such crate": lambda c: c.rename_crate("Gone", "X"),
                 "empty": lambda c: c.rename_crate("House", "  ")}
        before = self.names()
        for why, step in cases.items():
            _, warnings = self.run_step(step)
            self.assertTrue(warnings and why.split()[-1] in warnings[0], (why, warnings))
        self.assertEqual(self.names(), before)

    def test_dry_run_renames_nothing(self):
        before = self.names()
        self.run_step(lambda c: c.rename_crate("House", "Other"), dry_run=True)
        self.assertEqual(self.names(), before)


if __name__ == "__main__":
    unittest.main()
