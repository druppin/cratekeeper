import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cratekeeper import db, host, mods
from cratekeeper.mods import Change, Owns
from cratekeeper.testing import make_db

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtWidgets import QApplication, QLabel
except ImportError:
    QApplication = None


class FakeMod:
    def __init__(self, name, owns, changes, page=None):
        self.name, self.version, self.owns, self.changes = name, "0", owns, changes
        if page:
            self.page = page

    def plan(self, con):
        return self.changes


class Host(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        make_db(self.tmp / "mixxxdb.sqlite", [(str(self.tmp / "a.mp3"), 0)], str(self.tmp))
        # "Mixxx" here writes a marker file, so the test can see it ran, and in which order.
        self.marker = self.tmp / "mixxx-ran"
        cfg = self.tmp / "config.toml"
        cfg.write_text(f'mixxx_db = "{self.tmp}/mixxxdb.sqlite"\nstate_dir = "{self.tmp}/state"\nbackups_kept = 2\n'
                       f'mixxx_cmd = "{sys.executable} -c \'open(\\"{self.marker}\\", \\"w\\")\'"\n')
        self.cfg = host.load_config(str(cfg))
        patcher = mock.patch.object(db, "mixxx_running", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        notify = mock.patch.object(host, "notify")
        self.notify = notify.start()
        self.addCleanup(notify.stop)

    def test_config_defaults_and_unknown_keys(self):
        with mock.patch.dict(os.environ, {"CRATEKEEPER_CONFIG": str(self.tmp / "none.toml")}):
            cfg = host.load_config()
        self.assertEqual(cfg.mixxx_db, Path.home() / ".mixxx/mixxxdb.sqlite")
        self.assertEqual(cfg.mixxx_cmd, ["mixxx"])
        self.assertEqual(cfg.actions_log, cfg.state_dir / "actions.log")
        bad = self.tmp / "bad.toml"
        bad.write_text('mixx_db = "typo"\n')
        with self.assertRaises(ValueError):
            host.load_config(str(bad))

    def test_mac_default_db(self):
        home = self.tmp / "home"
        with mock.patch.object(host.sys, "platform", "darwin"), mock.patch.dict(os.environ, {"HOME": str(home)}):
            self.assertEqual(host.default_db(), host.MAC_DBS[0])  # neither exists: the sandboxed one
            plain = Path(os.path.expanduser(host.MAC_DBS[1]))
            plain.parent.mkdir(parents=True)
            plain.touch()
            self.assertEqual(host.default_db(), host.MAC_DBS[1])
            self.assertEqual(host.default_cmd(), "open -W -a Mixxx")

    @unittest.skipIf(os.name == "nt", "no liveness check on Windows")
    def test_progress_of_a_dead_launcher_is_ignored(self):
        path = self.tmp / "progress.json"
        dead = subprocess.Popen(["true"])
        dead.wait()
        for pid, alive in ((os.getpid(), True), (dead.pid, False), (None, False)):
            path.write_text(json.dumps({"pid": pid, "step": 1}))
            self.assertEqual(host.read_progress(path) is not None, alive, pid)

    def test_launch_applies_before_and_after_mixxx(self):
        seen, steps = [], []

        class Watches(FakeMod):
            def plan(this, con):
                seen.append(self.marker.exists())  # did "Mixxx" run yet?
                steps.append(host.read_progress(self.cfg.state_dir / "launch.json")["step"])
                return [Change("add_to_crate", 1, crate="Next")]

        with mock.patch.object(mods, "load", return_value=([Watches("w", Owns(crates=frozenset({"Next"})), [])], [])):
            self.assertEqual(host.launch(self.cfg), 0)
        self.assertEqual(seen, [False, True])
        self.assertEqual(steps, [1, 3])  # what the dashboard was shown during each mod pass
        self.assertFalse((self.cfg.state_dir / "launch.json").exists())  # gone once the launch ends
        self.assertEqual(list(db.crate_members(db.connect(self.cfg.mixxx_db), "Next")), [1])
        self.assertEqual(len(list(self.cfg.backup_dir.iterdir())), 2)  # backups_kept = 2

    def test_disabled_mods_round_trip(self):
        self.assertEqual(host.disabled(self.cfg), set())
        host.set_disabled(self.cfg, "a", True)
        host.set_disabled(self.cfg, "b", True)
        host.set_disabled(self.cfg, "a", False)
        self.assertEqual(host.disabled(self.cfg), {"b"})
        with mock.patch.object(mods, "load", return_value=([], [])) as load:
            host.launch(self.cfg)
        load.assert_called_with({"b"})

    def test_cancel_kills_only_a_launch_still_applying_mods(self):
        stuck = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(stuck.kill)
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        progress = host.Progress(self.cfg.state_dir / "launch.json")
        progress.state["pid"] = stuck.pid
        progress.step(2, "Opening Mixxx")
        self.assertFalse(host.cancel_launch(self.cfg))  # Mixxx opening: left alone
        self.assertIsNone(stuck.poll())
        progress.step(1, "Applying mod changes before Mixxx opens")
        self.assertTrue(host.cancel_launch(self.cfg))
        self.assertEqual(stuck.wait(timeout=5), -signal.SIGTERM)
        self.assertFalse(host.cancel_launch(self.cfg))  # nothing running any more

    def test_mixxx_starts_even_if_mods_fail(self):
        with mock.patch.object(mods, "load", side_effect=RuntimeError("broken install")):
            self.assertEqual(host.launch(self.cfg), 0)
        self.assertTrue(self.marker.exists())
        self.notify.assert_called()

    def test_refuses_when_mixxx_is_open(self):
        with mock.patch.object(db, "mixxx_running", return_value=True):
            self.assertEqual(host.launch(self.cfg), 1)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.cfg.backup_dir.exists())

    def test_refuses_while_another_launch_is_in_progress(self):
        # The 09:56 incident: launch #2 passed mixxx_running() while #1 was still applying mods.
        with host.launch_lock(self.cfg.state_dir / "launch.lock") as got:
            self.assertTrue(got)
            self.assertEqual(host.launch(self.cfg), 1)
        self.assertFalse(self.marker.exists())
        self.assertIn("already starting", self.notify.call_args[0][0])
        with host.launch_lock(self.cfg.state_dir / "launch.lock"):
            host.Progress(self.cfg.state_dir / "launch.json").step(host.STEPS, "Applying mod changes after Mixxx closed")
            self.assertEqual(host.launch(self.cfg), 1)
        self.assertIn("still saving changes", self.notify.call_args[0][0])  # 16:37: the last session was finishing
        (self.cfg.state_dir / "launch.json").unlink()
        self.assertEqual(host.launch(self.cfg), 0)  # released once the first launcher is done
        self.assertTrue(self.marker.exists())

    def test_plan_prints_and_writes_nothing(self):
        before = self.cfg.mixxx_db.read_bytes()
        m = FakeMod("s", Owns(crates=frozenset({"Next"})), [Change("add_to_crate", 1, crate="Next")])
        out = io.StringIO()
        with mock.patch.object(mods, "load", return_value=([m], ["skipped x: crate 'Y' is also claimed by z"])), \
                contextlib.redirect_stdout(out):
            host.plan(self.cfg)
        self.assertEqual(out.getvalue().splitlines(),
                         ["skipped x: crate 'Y' is also claimed by z", "s: 1 change(s)", "  track 1: add to crate 'Next'"])
        self.assertEqual(self.cfg.mixxx_db.read_bytes(), before)

    def test_protection_file(self):
        self.assertEqual(host.protected(self.cfg), {})
        host.set_protection(self.cfg, "crates", 7, "keep")
        host.set_protection(self.cfg, "crates", 9, "pin", [1, 2])
        host.set_protection(self.cfg, "playlists", 3, "restore", created="2026-11-29 20:00:00")
        host.set_protection(self.cfg, "crates", 7, "off")
        self.assertEqual(host.protected(self.cfg), {9: "pin"})
        self.assertEqual(host.protection(self.cfg)["crates"][9]["tracks"], [1, 2])
        for bad in (("playlists", 3, "keep", None, "d"), ("crates", 1, "pin", None), ("crates", 1, "keep", [1]),
                    ("playlists", 3, "restore", None, None)):
            with self.assertRaises(ValueError):
                host.set_protection(self.cfg, *bad)
        for damaged in ("{oops", '["Gig"]', '{"crates": {"1": {"level": "max"}}}'):
            (self.cfg.state_dir / "protection.json").write_text(damaged)
            with self.assertRaises(ValueError):
                host.protected(self.cfg)  # the pass stops: protection never silently off

    @unittest.skipIf(QApplication is None, "needs PySide6 (uv sync, dev group)")
    def test_crates_and_playlists_tabs(self):
        from cratekeeper import dashboard, lists
        app = QApplication.instance() or QApplication([])
        con = db.connect(self.cfg.mixxx_db, write=True)
        with mock.patch.object(db, "mixxx_running", return_value=False), db.write(con):
            for name in ("House", "Gig", "_bad rips", "~Suggested next"):
                db.add_to_crate(con, name, 1)
            con.execute("INSERT INTO Playlists (id, name, position, hidden, date_created) VALUES (5, 'Set', 1, 0, 'd'),"
                        " (6, 'Auto DJ', 0, 1, 'e')")
            con.execute("INSERT INTO PlaylistTracks (playlist_id, track_id, position) VALUES (5, 1, 1)")
        con.close()
        cid = lambda name: db.crate_id(db.connect(self.cfg.mixxx_db), name)
        self.cfg.actions_log.parent.mkdir(parents=True, exist_ok=True)
        mods.log_action(self.cfg.actions_log, "sn", f"create crate '~Suggested next' (id {cid('~Suggested next')})")
        installed = [FakeMod("sn", Owns(crate_prefixes=frozenset({"~"})), []), FakeMod("cs", Owns(other_crates=True), [])]
        crates, playlists = dashboard.ListTab(self.cfg, "crates", installed), dashboard.ListTab(self.cfg, "playlists")
        for tab in (crates, playlists):
            tab.load()
        col = lambda tab, name: {tab.table.horizontalHeaderItem(c).text(): c for c in range(tab.table.columnCount())}[name]
        cell = lambda tab, row, name: tab.table.item([r["name"] for r in tab.rows].index(row), col(tab, name)).text()
        shown = lambda tab: [r["name"] for n, r in enumerate(tab.rows) if not tab.table.isRowHidden(n)]

        def select(tab, *names):
            tab.table.clearSelection()
            for name in names:
                tab.table.selectionModel().select(tab.table.model().index([r["name"] for r in tab.rows].index(name), 0),
                                                  tab.table.selectionModel().SelectionFlag.Select |
                                                  tab.table.selectionModel().SelectionFlag.Rows)

        self.assertEqual(shown(crates), ["_bad rips", "Gig", "House", "~Suggested next"])
        self.assertEqual(shown(playlists), ["Set"])  # no Auto DJ
        self.assertEqual(cell(crates, "~Suggested next", "Who controls it"), "sn (made it)")
        self.assertEqual(cell(crates, "~Suggested next", "Protection"), "by sn")
        self.assertEqual(cell(crates, "House", "Who controls it"), "you · cs can edit")
        # Several at once; a mod's crate in the selection is left alone.
        select(crates, "Gig", "House", "~Suggested next")
        self.assertEqual(crates.count.text(), "3 selected:")
        crates.set_level("keep")
        self.assertEqual(host.protected(self.cfg), {cid("Gig"): "keep", cid("House"): "keep"})
        self.assertIn("2 crates set to keep", crates.said.text())
        self.assertIn("Left 1 managed by mods alone", crates.said.text())
        self.assertEqual(cell(crates, "House", "Protection"), "keep")
        self.assertEqual(len(crates.selected()), 3)  # the selection survives the change
        select(crates, "House")
        crates.set_level("pin")
        self.assertEqual(host.protection(self.cfg)["crates"][cid("House")], {"level": "pin", "tracks": [1]})
        # Hide: waits for the next pass, then the crate is parked but still listed.
        select(crates, "_bad rips")
        crates.set_hidden(True)
        self.assertEqual(cell(crates, "_bad rips", "Hidden"), "hides at next launch")
        with mock.patch.object(db, "mixxx_running", return_value=False):
            host.park_hidden(self.cfg, "before")
        crates.load()
        self.assertEqual(cell(crates, "_bad rips", "Hidden"), "hidden")
        switch = dashboard.ModeSwitch(self.cfg)  # maintenance shows it again at the next pass
        switch.set_mode(host.MODES.index("maintenance"))
        self.assertEqual(host.mode(self.cfg), "maintenance")
        crates.load()
        self.assertEqual(cell(crates, "_bad rips", "Hidden"), "back at next launch")
        switch.set_mode(host.MODES.index("performance"))
        crates.load()
        crates.show_only.setCurrentText("Hidden")
        self.assertEqual(shown(crates), ["_bad rips"])
        crates.show_only.setCurrentText("Protected")
        self.assertEqual(shown(crates), ["Gig", "House"])
        # A launch pass writing deleted.json reloads an open tab without restarting the dashboard.
        with mock.patch.object(crates, "isVisible", return_value=True), mock.patch.object(crates, "load") as load:
            crates.watch()
            load.assert_not_called()
            lists.write_json(self.cfg.state_dir / "deleted.json", [])
            crates.watch()
            load.assert_called_once()
        crates.show_only.setCurrentText("Managed by mods")
        self.assertEqual(shown(crates), ["~Suggested next"])
        crates.show_only.setCurrentText("All")
        crates.find.setText("hou")
        crates.select_shown()
        self.assertEqual([r["name"] for r in crates.selected()], ["House"])
        # Playlists: levels for several at once, by id and date_created.
        select(playlists, "Set")
        playlists.set_level("pin")
        self.assertEqual(host.protection(self.cfg)["playlists"][5], {"level": "pin", "tracks": [[1, 1, None]],
                                                                     "date_created": "d"})
        # Deleted waits behind a button, per kind.
        self.assertFalse(crates.deleted_btn.isEnabled())
        lists.remember_deleted(self.cfg.state_dir / "deleted.json", [
            ("playlist", 9, {"name": "Old set", "tracks": []}), ("crate", 8, {"name": "Old crate", "tracks": []})])
        crates.load()
        self.assertEqual(crates.deleted_btn.text(), "Deleted (1)")
        crates.deleted_btn.setChecked(True)
        crates.gone.setCurrentRow(0)
        crates.act(host.let_go)
        self.assertEqual([e["data"]["name"] for e in host.deleted(self.cfg)], ["Old set"])
        for tab in (crates, playlists):
            tab.close()
        app.processEvents()

    @unittest.skipIf(QApplication is None, "needs PySide6 (uv sync, dev group)")
    def test_switch_says_what_it_did(self):
        from cratekeeper import dashboard
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.live_mods = ("live-one",)
        say = lambda name, on: dashboard.switch_effect(self.cfg, name, on)
        self.assertIn("from the next launch", say("x", False))  # no launch running
        progress = host.Progress(self.cfg.state_dir / "launch.json")
        progress.step(2, "Opening Mixxx")
        self.assertEqual(say("x", False), "x is skipped when Mixxx closes.")
        self.assertIn("stops at its next live update", say("live-one", False))
        progress.state.pop("sees_switches")  # a launch from a Cratekeeper older than the switches
        progress._write()
        self.assertIn("older Cratekeeper", say("x", False))

    @unittest.skipIf(QApplication is None, "needs PySide6 (uv sync, dev group)")
    def test_dashboard_shows_launch_progress(self):
        from cratekeeper import dashboard
        app = QApplication.instance() or QApplication([])
        self.cfg.state_dir.mkdir(parents=True)  # launch_lock() makes it in a real launch
        path = self.cfg.state_dir / "launch.json"
        p = dashboard.LaunchProgress(self.cfg)
        self.assertTrue(p.isHidden())  # no launch running
        progress = host.Progress(path)
        progress.step(1, "Applying mod changes before Mixxx opens")
        progress.emit(mock.Mock(getMessage=lambda: "applied 148 of 298 changes"))
        p.refresh()
        self.assertFalse(p.isHidden())
        self.assertIn("step 1 of 3: Applying mod changes", p.label.text())
        self.assertEqual(p.detail.text(), "applied 148 of 298 changes")
        self.assertFalse(p.cancel.isHidden())  # stuck before Mixxx opens: can be cancelled
        progress.step(2, "Opening Mixxx")
        progress.state["since"] -= dashboard.MIXXX_OPENS_WITHIN
        progress._write()
        p.refresh()
        self.assertTrue(p.isHidden())  # Mixxx is up: the status line says so
        progress.state["pid"] = 2 ** 22 + 1  # above Linux's pid limit: a launcher that was killed
        progress._write()
        p.refresh()
        self.assertTrue(p.isHidden())
        p.close()
        app.processEvents()

    @unittest.skipIf(QApplication is None, "needs PySide6 (uv sync, dev group)")
    def test_dashboard_installs_a_mod_by_repo(self):
        from cratekeeper import dashboard, update
        app = QApplication.instance() or QApplication([])
        env = Path(tempfile.mkdtemp())
        (env / "pyproject.toml").write_text('[project]\nname = "cratekeeper-env"\n')
        with mock.patch.dict(os.environ, {"CRATEKEEPER_ENV": str(env)}), \
                mock.patch.object(update, "add", return_value="") as add:
            u = dashboard.Updates(self.cfg)
            u.repo.setText("https://github.com/someone/new-mod/")
            u.add.click()
            u.job.result()
            u.poll()
        add.assert_called_once_with(self.cfg, env, "someone/new-mod")
        self.assertEqual(u.repo.text(), "")
        self.assertIn("done", u.status.text())
        u.close()
        app.processEvents()

    @unittest.skipIf(QApplication is None, "needs PySide6 (uv sync, dev group)")
    def test_home_tab_rows_and_status(self):
        from cratekeeper import dashboard
        live = FakeMod("live-one", Owns(crates=frozenset({"A", "B"}), live=True), [])
        plain = FakeMod("plain", Owns(fields=frozenset({"genre"}), tracks=True), [])
        ep = lambda name: mock.Mock(dist=mock.Mock(version="9", metadata={"Summary": f"{name} does things"}))
        eps = [ep("live-one"), ep("plain"), ep("gone"), ep("broken"), ep("clash")]
        for e, n in zip(eps, ["live-one", "plain", "gone", "broken", "clash"]):
            e.name = n
        rows, general = dashboard.mod_rows([live, plain], ["skipped broken: failed to load: ImportError()",
                                                           "skipped clash: crate 'A' is also claimed by live-one",
                                                           "unrelated warning"], eps, {"gone"})
        by = {r["name"]: r for r in rows}
        self.assertEqual([r["name"] for r in rows], ["broken", "clash", "gone", "live-one", "plain"])
        self.assertEqual({n: r["state"] for n, r in by.items()},
                         {"broken": "problem", "clash": "problem", "gone": "off", "live-one": "live", "plain": "on"})
        self.assertIn("failed to load", by["broken"]["why"])
        self.assertEqual(by["gone"]["why"], "")  # switched off is not a problem
        self.assertEqual((by["live-one"]["owns"], by["live-one"]["about"]), ("2 crates", "live-one does things"))
        self.assertEqual(by["plain"]["owns"], "1 field · tracks")
        self.assertEqual(general, ["unrelated warning"])
        self.assertEqual(dashboard.tidy_summary("A cratekeeper mod that guesses cues"), "Guesses cues")
        self.assertEqual(dashboard.tidy_summary("A live crate, as a cratekeeper mod"), "A live crate")
        self.assertEqual(dashboard.status(self.cfg)[:2], ("ok", "Mixxx is closed — safe to launch"))
        with mock.patch.object(db, "mixxx_running", return_value=True):
            self.assertEqual(dashboard.status(self.cfg)[0], "warn")  # open, but not through Cratekeeper

    @unittest.skipIf(QApplication is None, "needs PySide6 (uv sync, dev group)")
    def test_dashboard_shows_mod_pages_and_survives_a_broken_one(self):
        from cratekeeper import dashboard
        app = QApplication.instance() or QApplication([])

        def broken():
            raise RuntimeError("bad page")

        ms = [FakeMod("good", Owns(crates=frozenset({"Next"})), [], page=lambda: QLabel("hello")),
              FakeMod("bad", Owns(), [], page=broken), FakeMod("plain", Owns(), [])]
        w = dashboard.Dashboard(self.cfg, ms, ["skipped x: test"])
        self.assertEqual([w.tabText(i) for i in range(w.count())], ["Cratekeeper", "Crate protection", "Playlist protection", "good", "bad"])
        home = " | ".join(l.text() for l in w.widget(0).findChildren(QLabel))
        self.assertIn("Mixxx is closed — safe to launch", home)
        self.assertIn("schema 39", home)
        self.assertIn("<b>good</b>", home)
        self.assertIn("1 crate", home)
        self.assertIn("skipped x: test", home)  # not about an installed mod: shown under the list
        self.assertIn("failed to open", w.widget(4).text())
        w.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
