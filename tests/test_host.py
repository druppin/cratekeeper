import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mixxx_harness import db, host, mods
from mixxx_harness.mods import Change, Owns
from mixxx_harness.testing import make_db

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
        with mock.patch.dict(os.environ, {"MIXXX_HARNESS_CONFIG": str(self.tmp / "none.toml")}):
            cfg = host.load_config()
        self.assertEqual(cfg.mixxx_db, Path.home() / ".mixxx/mixxxdb.sqlite")
        self.assertEqual(cfg.mixxx_cmd, ["mixxx"])
        self.assertEqual(cfg.actions_log, cfg.state_dir / "actions.log")
        bad = self.tmp / "bad.toml"
        bad.write_text('mixx_db = "typo"\n')
        with self.assertRaises(ValueError):
            host.load_config(str(bad))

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

    @unittest.skipIf(QApplication is None, "needs PySide6 (uv sync, dev group)")
    def test_dashboard_shows_launch_progress(self):
        from mixxx_harness import dashboard
        app = QApplication.instance() or QApplication([])
        self.cfg.state_dir.mkdir(parents=True)  # launch_lock() makes it in a real launch
        path = self.cfg.state_dir / "launch.json"
        p = dashboard.LaunchProgress(path)
        self.assertTrue(p.isHidden())  # no launch running
        progress = host.Progress(path)
        progress.step(1, "Applying mod changes before Mixxx opens")
        progress.emit(mock.Mock(getMessage=lambda: "applied 148 of 298 changes"))
        p.refresh()
        self.assertFalse(p.isHidden())
        self.assertIn("step 1 of 3: Applying mod changes", p.label.text())
        self.assertEqual(p.detail.text(), "applied 148 of 298 changes")
        progress.step(2, "Opening Mixxx")
        progress.state["since"] -= dashboard.MIXXX_OPENS_WITHIN
        progress._write()
        p.refresh()
        self.assertEqual(p.label.text(), "Mixxx is running.")
        self.assertTrue(p.bar.isHidden())
        progress.state["pid"] = 2 ** 22 + 1  # above Linux's pid limit: a launcher that was killed
        progress._write()
        p.refresh()
        self.assertTrue(p.isHidden())
        p.close()
        app.processEvents()

    @unittest.skipIf(QApplication is None, "needs PySide6 (uv sync, dev group)")
    def test_dashboard_shows_mod_pages_and_survives_a_broken_one(self):
        from mixxx_harness import dashboard
        app = QApplication.instance() or QApplication([])

        def broken():
            raise RuntimeError("bad page")

        ms = [FakeMod("good", Owns(crates=frozenset({"Next"})), [], page=lambda: QLabel("hello")),
              FakeMod("bad", Owns(), [], page=broken), FakeMod("plain", Owns(), [])]
        w = dashboard.Dashboard(self.cfg, ms, ["skipped x: test"])
        self.assertEqual([w.tabText(i) for i in range(w.count())], ["Harness", "good", "bad"])
        home = w.widget(0).findChild(QLabel).text()
        self.assertIn("Schema version: 39 (verified)", home)
        self.assertIn("good 0: owns crates ['Next']", home)
        self.assertIn("Warning: skipped x: test", home)
        self.assertIn("failed to open", w.widget(2).text())
        w.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
