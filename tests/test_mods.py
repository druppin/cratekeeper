import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mixxx_harness import db, mods
from mixxx_harness.mods import Change, Owns, Refused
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
        return mods.run(self.db, ms, self.tmp / "bk", self.log, dry_run=dry_run)

    def digest(self):
        return hashlib.sha256(self.db.read_bytes()).hexdigest()

    def test_dry_run_writes_nothing(self):
        m = FakeMod("s", Owns(crates=frozenset({"Next"})), [Change("add_to_crate", 1, crate="Next")])
        before = self.digest()
        planned = self.run_mods([m], dry_run=True)
        self.assertEqual([mods.describe(c) for c in planned["s"]], ["track 1: add to crate 'Next'"])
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

    def test_change_outside_its_claim_refuses_everything(self):
        ok = FakeMod("ok", Owns(crates=frozenset({"A"})), [Change("add_to_crate", 1, crate="A")])
        for bad in (Change("add_to_crate", 1, crate="B"), Change("update_metadata", 1, fields=(("genre", "x"),)),
                    Change("remove_track", 1), Change("drop_table", 1)):
            before = self.digest()
            with self.assertRaises(Refused):
                self.run_mods([ok, FakeMod("bad", Owns(crates=frozenset({"B2"})), [bad])])
            self.assertEqual(self.digest(), before)  # not even the well-behaved mod wrote

    def test_two_mods_cannot_own_the_same_thing(self):
        for a, b in ((Owns(crates=frozenset({"X"})), Owns(crates=frozenset({"X"}))),
                     (Owns(fields=frozenset({"genre"})), Owns(fields=frozenset({"genre"}))),
                     (Owns(tracks=True), Owns(tracks=True))):
            with self.assertRaises(Refused):
                mods.check_owners([FakeMod("a", a, []), FakeMod("b", b, [])])
        with self.assertRaises(Refused):
            mods.check_owners([FakeMod("a", Owns(), []), FakeMod("a", Owns(), [])])  # same name
        with self.assertRaises(Refused):
            mods.check_owners([FakeMod("a", Owns(fields=frozenset({"location"})), [])])  # not editable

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
            self.assertEqual(mods.load(), [m])
        eps.assert_called_once_with(group="mixxx_harness.mods")


if __name__ == "__main__":
    unittest.main()
