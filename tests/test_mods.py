import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cratekeeper import db, lists, mods
from cratekeeper.mods import Change, Owns
from cratekeeper.testing import make_db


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
        self.assertEqual(self.log.read_text().count("\n"), 2)
        self.assertIn("s: create crate 'Next' (id 1)", self.log.read_text())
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

        def boom(con, ch, guarded=()):
            out = real(con, ch, guarded)
            if ch.crate == "B":
                raise RuntimeError("partway")
            return out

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
            self.assertEqual(mods.load(), ([m], []))  # in both groups, loaded once
        self.assertEqual(eps.call_args_list, [mock.call(group="cratekeeper.mods"), mock.call(group="mixxx_harness.mods")])

    def test_old_import_name_gives_the_same_modules(self):
        import mixxx_harness.mods
        from mixxx_harness import testing
        self.assertIs(mixxx_harness.mods, mods)
        self.assertIs(testing.make_db, __import__("cratekeeper.testing").testing.make_db)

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


class CrateRecords(unittest.TestCase):
    """Crate creation is logged with the crate's id; delete_crate needs that record."""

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

    def crates(self):
        return {name: cid for cid, name, *_ in db.crates(db.connect(self.db))}

    def make_crate(self, name):  # as if you made it in Mixxx
        con = db.connect(self.db, write=True)
        with db.write(con):
            db.ensure_crate(con, name)

    def test_create_then_delete(self):
        owns = Owns(crate_prefixes=frozenset({"~From "}))
        self.run_mods([FakeMod("s", owns, [Change("add_to_crate", 1, crate="~From House"),
                                           Change("add_to_crate", 2, crate="~From House")])])
        self.assertIn("s: create crate '~From House' (id 1)", self.log.read_text())
        self.assertEqual(self.log.read_text().count("create crate"), 1)  # once, not per track
        self.assertEqual(mods.crate_records(self.log), {"~From House": ("s", 1)})
        planned, warnings = self.run_mods([FakeMod("s", owns, [Change("delete_crate", crate="~From House")])])
        self.assertEqual((planned["s"], warnings), (["delete crate '~From House'"], []))
        self.assertEqual(self.crates(), {})
        self.assertEqual(db.connect(self.db).execute("SELECT count(*) FROM crate_tracks").fetchone()[0], 0)
        self.assertIn("s: delete crate '~From House' (id 1, 2 tracks)", self.log.read_text())
        self.assertEqual(mods.crate_records(self.log), {})

    def test_delete_refused_unless_the_log_shows_this_mod_made_this_crate(self):
        owns = Owns(crate_prefixes=frozenset({"~From "}))
        self.make_crate("~From Mine")  # yours, though the mod's prefix covers it
        self.run_mods([FakeMod("other", Owns(crates=frozenset({"Theirs"})), [Change("add_to_crate", 1, crate="Theirs")])])
        for crate, why in (("~From Mine", "doesn't show s created it"), ("~From Nothing", "no such crate"),
                           ("Theirs", "isn't one it owns")):
            _, warnings = self.run_mods([FakeMod("s", owns, [Change("delete_crate", crate=crate)])])
            self.assertEqual(len(warnings), 1)
            self.assertIn(why, warnings[0])
        _, warnings = self.run_mods([FakeMod("s", owns, [Change("delete_crate", crate="~From Mine")] * 2)])
        self.assertIn("skipped s", warnings[0])
        self.assertEqual(set(self.crates()), {"~From Mine", "Theirs"})

    def test_a_crate_made_again_by_hand_is_not_the_mods(self):
        owns = Owns(crate_prefixes=frozenset({"~From "}))
        self.run_mods([FakeMod("s", owns, [Change("add_to_crate", 1, crate="~From House")])])
        con = db.connect(self.db, write=True)
        with db.write(con):  # you delete it in Mixxx, then make your own with the same name
            db.delete_crate(con, db.crate_id(con, "~From House"))
            db.ensure_crate(con, "~From House")
        _, warnings = self.run_mods([FakeMod("s", owns, [Change("delete_crate", crate="~From House")])])
        self.assertIn("doesn't show s created it (id 2)", warnings[0])
        self.assertIn("~From House", self.crates())

    def test_older_crates_claimed_by_exact_name_are_adopted_once(self):
        self.make_crate("Next")
        self.make_crate("~From Old")  # prefix only: never adopted
        owns = Owns(crates=frozenset({"Next"}), crate_prefixes=frozenset({"~From "}))
        planned, warnings = self.run_mods([FakeMod("s", owns, [Change("delete_crate", crate="Next")])], dry_run=True)
        self.assertEqual((planned["s"], warnings), (["delete crate 'Next'"], []))
        self.assertFalse(self.log.exists())  # a dry run logs nothing, adoption included
        self.run_mods([FakeMod("s", owns, [])])
        self.run_mods([FakeMod("s", owns, [])])
        self.assertEqual(self.log.read_text().count("s: adopt crate 'Next' (id 1)"), 1)
        self.assertEqual(mods.crate_records(self.log), {"Next": ("s", 1)})
        _, warnings = self.run_mods([FakeMod("s", owns, [Change("delete_crate", crate="~From Old")])])
        self.assertIn("doesn't show s created it", warnings[0])

    def test_prefix_claims_conflict_like_names(self):
        pre = FakeMod("pre", Owns(crate_prefixes=frozenset({"~From "})), [])
        for other in (Owns(crates=frozenset({"~From House"})), Owns(crate_prefixes=frozenset({"~From H"})),
                      Owns(crate_prefixes=frozenset({"~"}))):
            vetted, warnings = mods.vet([pre, FakeMod("b", other, [])])
            self.assertEqual((vetted, len(warnings)), ([], 2))
        vetted, warnings = mods.vet([FakeMod("x", Owns(crate_prefixes=frozenset({""})), [])])
        self.assertIn("empty crate prefix", warnings[0])
        catch_all = FakeMod("all", Owns(other_crates=True), [Change("add_to_crate", 1, crate="~From House")])
        _, warnings = self.run_mods([pre, catch_all])
        self.assertIn("isn't one it owns", warnings[0])  # another mod's prefix is off limits to other_crates

    def test_session_delete_and_a_why_that_tries_to_forge_a_record(self):
        class S:
            name, version, owns = "s", "0", Owns(crate_prefixes=frozenset({"~From "}))

            def session(self, ctx):
                with ctx.write():
                    ctx.add_to_crate("~From A", 1)
                    ctx.remove_from_crate("~From A", 1, why="x\n2026-01-01T00:00:00 s: create crate '~From B' (id 9)")
                with ctx.write():
                    ctx.delete_crate("~From A", why="source unticked")

        self.make_crate("~From B")  # id 1; the mod's crate gets id 2
        _, warnings = self.run_mods([S()])
        self.assertEqual(warnings, [])
        text = self.log.read_text()
        self.assertIn("s: delete crate '~From A' (id 2, 0 tracks): source unticked", text)
        self.assertEqual(len(text.splitlines()), 3)
        self.assertEqual(mods.crate_records(self.log), {})
        self.assertEqual(set(self.crates()), {"~From B"})


class Protected(unittest.TestCase):
    """Crates you protect: no mod removes their tracks or deletes them; adding is fine."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "mixxxdb.sqlite"
        make_db(self.db, [(str(self.tmp / "a.mp3"), 0), (str(self.tmp / "b.mp3"), 0)], str(self.tmp))
        patcher = mock.patch.object(db, "mixxx_running", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.log = self.tmp / "actions.log"
        self.level = "keep"
        owns = Owns(crates=frozenset({"Gig", "Other"}))
        self.run_mods([FakeMod("s", owns, [Change("add_to_crate", t, crate=c) for c in ("Gig", "Other") for t in (1, 2)])])
        self.gig = db.crate_id(db.connect(self.db), "Gig")

    def run_mods(self, ms, dry_run=False):
        return mods.run(self.db, ms, self.tmp / "bk", self.log, dry_run=dry_run,
                        protected={self.gig: self.level} if hasattr(self, "gig") else {})

    def members(self, crate):
        return sorted(db.crate_members(db.connect(self.db), crate))

    def test_removing_and_deleting_refused_adding_allowed(self):
        owns = Owns(crates=frozenset({"Gig"}))
        for bad in (Change("remove_from_crate", 1, crate="Gig"), Change("delete_crate", crate="Gig")):
            for dry in (True, False):
                _, warnings = self.run_mods([FakeMod("s", owns, [bad])], dry_run=dry)
                self.assertIn("'Gig' is protected (keep)", warnings[0])
        con = db.connect(self.db, write=True)
        with db.write(con):  # renamed in Mixxx: still protected, it's kept by id
            con.execute("UPDATE crates SET name = 'Gig 2027' WHERE id = ?", (self.gig,))
        _, warnings = self.run_mods([FakeMod("s", Owns(other_crates=True), [Change("remove_from_crate", 1, crate="Gig 2027")])])
        self.assertIn("protected", warnings[0])
        _, warnings = self.run_mods([FakeMod("s", Owns(crates=frozenset({"Gig 2027"})), [Change("add_to_crate", 1, crate="Gig 2027")])])
        self.assertEqual(warnings, [])
        self.assertEqual(self.members("Gig 2027"), [1, 2])

    def test_hiding_a_track_keeps_it_in_protected_crates(self):
        self.run_mods([FakeMod("s", Owns(tracks=True), [Change("remove_track", 1)])])
        self.assertEqual((self.members("Gig"), self.members("Other")), ([1, 2], [2]))

    def test_each_level(self):
        owns = Owns(crates=frozenset({"Gig"}))
        add, remove = Change("add_to_crate", 1, crate="Gig"), Change("remove_from_crate", 1, crate="Gig")
        delete = Change("delete_crate", crate="Gig")  # s made it: allowed unless protected
        expect = {"off": (True, True, True), "restore": (True, True, True), "stay": (True, True, False),
                  "keep": (True, False, False), "freeze": (False, False, False), "pin": (False, False, False)}
        self.assertEqual(tuple(expect), lists.LEVELS)
        for level, (may_add, may_remove, may_delete) in expect.items():
            self.level = level
            for ch, ok in ((add, may_add), (remove, may_remove), (delete, may_delete)):
                _, warnings = self.run_mods([FakeMod("s", owns, [ch])], dry_run=True)
                self.assertEqual(warnings == [], ok, (level, ch.kind, warnings))

    def test_hiding_keeps_tracks_only_from_keep_up(self):
        self.level = "restore"
        self.run_mods([FakeMod("s", Owns(tracks=True), [Change("remove_track", 1)])])
        self.assertEqual(self.members("Gig"), [2])

    def test_session_refused_too(self):
        class S:
            name, version, owns = "s", "0", Owns(crates=frozenset({"Gig", "Other"}), tracks=True)

            def __init__(self, step):
                self.step = step

            def session(self, ctx):
                with ctx.write():
                    self.step(ctx)

        for step in (lambda c: c.remove_from_crate("Gig", 1), lambda c: c.empty_crate("Gig", [1, 2]),
                     lambda c: c.delete_crate("Gig")):
            _, warnings = self.run_mods([S(step)])
            self.assertIn("'Gig' is protected", warnings[0])
        self.run_mods([S(lambda c: c.remove_track(2))])
        self.assertEqual((self.members("Gig"), self.members("Other")), ([1, 2], [1]))


if __name__ == "__main__":
    unittest.main()
