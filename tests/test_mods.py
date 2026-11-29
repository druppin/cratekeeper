import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mixxx_harness import db, mods
from mixxx_harness.mods import Change, Owns
from mixxx_harness.testing import make_db


class FakeMod:
    def __init__(self, name, owns, changes, fail=False):
        self.name, self.version, self.owns, self.changes, self.fail = name, "0", owns, changes, fail

    def plan(self, con):
        return self.changes


class Mods(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "mixxxdb.sqlite"
        make_db(self.db, [(str(self.tmp / "a.mp3"), 0), (str(self.tmp / "b.mp3"), 0)], str(self.tmp))
        patcher = mock.patch.object(db, "mixxx_running", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.log = self.tmp / "actions.log"

    def run_mods(self, ms, dry_run=False):
        return mods.run(self.db, ms, self.tmp / "bk", self.log, dry_run=dry_run)[0]

    def digest(self):
        return hashlib.sha256(self.db.read_bytes()).hexdigest()

    def test_dry_run_writes_nothing(self):
        m = FakeMod("s", Owns(crates=frozenset({"Next"})), [Change("add_to_crate", 1, crate="Next")])
        before = self.digest()
        planned = self.run_mods([m], dry_run=True)
        self.assertEqual(planned["s"], ["track 1: add to crate 'Next'"])
        self.assertEqual(self.digest(), before)
        self.assertFalse((self.tmp / "bk").exists())

    def test_applies_backs_up_and_logs_destructive(self):
        m = FakeMod("s", Owns(crates=frozenset({"Next"}), fields=frozenset({"genre"}), tracks=True),
                    [Change("add_to_crate", 1, crate="Next"), Change("update_metadata", 1, fields=(("genre", "dnb"),)),
                     Change("remove_track", 2)])
        self.run_mods([m])
        con = db.connect(self.db)
        self.assertEqual(list(db.crate_members(con, "Next")), [1])
        self.assertEqual(con.execute("SELECT genre FROM library WHERE id = 1").fetchone()[0], "dnb")
        self.assertEqual(len(list((self.tmp / "bk").iterdir())), 1)
        self.assertEqual(self.log.read_text().count("\n"), 1)
        self.assertIn("s: track 2: hide from the library", self.log.read_text())

    def test_a_mod_straying_outside_its_claim_is_skipped(self):
        for bad in (Change("add_to_crate", 2, crate="B"), Change("update_metadata", 2, fields=(("genre", "x"),)),
                    Change("remove_track", 2), Change("drop_table", 2)):
            ok = FakeMod("ok", Owns(crates=frozenset({"A"})), [Change("add_to_crate", 1, crate="A")])
            # The bad mod's first change is fine; one stray change skips all of its changes.
            planned, warnings = mods.run(self.db, [ok, FakeMod("bad", Owns(crates=frozenset({"B2"})),
                                                               [Change("add_to_crate", 2, crate="B2"), bad])],
                                         self.tmp / "bk", self.log, dry_run=False)
            self.assertEqual(list(planned), ["ok"])
            self.assertTrue(warnings[0].startswith("skipped bad:"), warnings)
            con = db.connect(self.db)
            self.assertEqual(list(db.crate_members(con, "A")), [1])
            self.assertEqual(db.crate_members(con, "B2"), {})
            self.assertEqual(con.execute("SELECT mixxx_deleted FROM library WHERE id = 2").fetchone()[0], 0)

    def test_a_mod_whose_plan_crashes_is_skipped(self):
        class Crashes(FakeMod):
            def plan(self, con):
                raise KeyError("bug")
        ok = FakeMod("ok", Owns(crates=frozenset({"A"})), [Change("add_to_crate", 1, crate="A")])
        planned, warnings = mods.run(self.db, [Crashes("crash", Owns(), []), ok], self.tmp / "bk", self.log,
                                     dry_run=False)
        self.assertEqual(list(planned), ["ok"])
        self.assertIn("skipped crash: plan() failed: KeyError('bug')", warnings)
        self.assertEqual(list(db.crate_members(db.connect(self.db), "A")), [1])

    def test_conflicting_mods_are_skipped_and_the_rest_run(self):
        for a, b in ((Owns(crates=frozenset({"X"})), Owns(crates=frozenset({"X"}))),
                     (Owns(fields=frozenset({"genre"})), Owns(fields=frozenset({"genre"}))),
                     (Owns(tracks=True), Owns(tracks=True))):
            other = FakeMod("other", Owns(crates=frozenset({"Mine"})), [])
            ok, warnings = mods.vet([FakeMod("a", a, []), FakeMod("b", b, []), other])
            self.assertEqual(ok, [other])
            self.assertEqual(len(warnings), 2)
            self.assertTrue(warnings[0].startswith("skipped a:") and "also claimed by b" in warnings[0])
        ok, warnings = mods.vet([FakeMod("a", Owns(), []), FakeMod("a", Owns(), [])])  # same name
        self.assertEqual((ok, len(warnings)), ([], 1))
        ok, warnings = mods.vet([FakeMod("a", Owns(fields=frozenset({"location"})), [])])  # not editable
        self.assertEqual(ok, [])
        self.assertIn("aren't editable", warnings[0])

    def test_run_applies_the_mods_outside_a_conflict(self):
        x = Owns(crates=frozenset({"X"}))
        good = FakeMod("good", Owns(crates=frozenset({"Next"})), [Change("add_to_crate", 1, crate="Next")])
        planned, warnings = mods.run(self.db, [FakeMod("a", x, [Change("add_to_crate", 2, crate="X")]),
                                              FakeMod("b", x, [Change("add_to_crate", 2, crate="X")]), good],
                                     self.tmp / "bk", self.log, dry_run=False)
        self.assertEqual(list(planned), ["good"])
        self.assertEqual(len(warnings), 2)
        con = db.connect(self.db)
        self.assertEqual(list(db.crate_members(con, "Next")), [1])
        self.assertEqual(db.crate_members(con, "X"), {})

    def test_each_mod_is_all_or_nothing(self):
        first = FakeMod("first", Owns(crates=frozenset({"A"})), [Change("add_to_crate", 1, crate="A")])
        second = FakeMod("second", Owns(crates=frozenset({"B"})), [Change("add_to_crate", 2, crate="B")])
        real = mods._apply

        def boom(con, ch):
            real(con, ch)
            if ch.crate == "B":
                raise RuntimeError("partway")

        with mock.patch.object(mods, "_apply", boom), self.assertRaises(RuntimeError):
            self.run_mods([first, second])
        con = db.connect(self.db)
        self.assertEqual(list(db.crate_members(con, "A")), [1])  # first mod's transaction kept
        self.assertEqual(db.crate_members(con, "B"), {})  # second rolled back entirely

    def test_refuses_while_mixxx_runs(self):
        m = FakeMod("s", Owns(crates=frozenset({"Next"})), [Change("add_to_crate", 1, crate="Next")])
        with mock.patch.object(db, "mixxx_running", return_value=True), self.assertRaises(db.MixxxRunning):
            self.run_mods([m])

    def test_load_finds_entry_points(self):
        m = FakeMod("s", Owns(), [])
        ep = mock.Mock(load=mock.Mock(return_value=m))
        with mock.patch.object(mods, "entry_points", return_value=[ep]) as eps:
            self.assertEqual(mods.load(), ([m], []))
        eps.assert_called_once_with(group="mixxx_harness.mods")

    def test_load_skips_disabled_and_broken(self):
        m = FakeMod("s", Owns(), [])
        good = mock.Mock(load=mock.Mock(return_value=m)); good.name = "s"
        off = mock.Mock(load=mock.Mock(side_effect=AssertionError("imported a disabled mod"))); off.name = "off"
        broken = mock.Mock(load=mock.Mock(side_effect=ImportError("nope"))); broken.name = "broken"
        with mock.patch.object(mods, "entry_points", return_value=[good, off, broken]):
            found, warnings = mods.load({"off"})
        self.assertEqual(found, [m])
        self.assertEqual(len(warnings), 1)
        self.assertIn("broken", warnings[0])


if __name__ == "__main__":
    unittest.main()
