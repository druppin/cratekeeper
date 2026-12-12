import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cratekeeper import db, host, update

PYPROJECT = '''[project]
name = "cratekeeper-env"
dependencies = ["cratekeeper"]
[tool.uv]
override-dependencies = ["cratekeeper @ git+https://github.com/druppin/cratekeeper@v0.3.0"]
[tool.uv.sources]
cratekeeper = { git = "https://github.com/druppin/cratekeeper", tag = "v0.3.0" }
cue-guess = { git = "https://github.com/someone/mixxx-cue-guess.git", tag = "v0.1.0" }
local-mod = { path = "../local-mod", editable = true }
'''


def synced(code=0):
    return mock.patch.object(update, "_sync", return_value=subprocess.CompletedProcess([], code, "", "uv says no"))


class Update(unittest.TestCase):
    def setUp(self):
        self.env = Path(tempfile.mkdtemp())
        (self.env / "pyproject.toml").write_text(PYPROJECT)
        (self.env / "uv.lock").write_text("old lock")
        self.cfg = host.Config(mixxx_db=self.env / "x.sqlite", mixxx_cmd=["true"], state_dir=self.env / "state",
                               actions_log=self.env / "a.log")
        patcher = mock.patch.object(db, "mixxx_running", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_finds_only_the_menu_env(self):
        with mock.patch.object(update.sys, "prefix", str(self.env / ".venv")):
            self.assertEqual(update.env_dir(), self.env)
        with mock.patch.object(update.sys, "prefix", str(Path(tempfile.mkdtemp()) / ".venv")):
            self.assertIsNone(update.env_dir())
            with mock.patch.dict(update.os.environ, {"CRATEKEEPER_ENV": str(self.env)}):
                self.assertEqual(update.env_dir(), self.env)  # a staging copy, named from a dev dashboard

    def test_install_pins_both_places_and_can_roll_back(self):
        with synced():
            update.install(self.cfg, self.env, {"cratekeeper": "v0.10.0"})
        text = (self.env / "pyproject.toml").read_text()
        self.assertEqual(text.count("v0.10.0"), 2)
        self.assertNotIn("v0.3.0", text)
        self.assertEqual(update.current_tag(self.env), "v0.10.0")
        self.assertEqual(update.can_roll_back(self.env), "cratekeeper v0.3.0")
        with synced():
            update.rollback(self.cfg, self.env)
        self.assertEqual((self.env / "pyproject.toml").read_text(), PYPROJECT)
        self.assertEqual((self.env / "uv.lock").read_text(), "old lock")
        self.assertIsNone(update.can_roll_back(self.env))

    def test_failed_sync_puts_the_old_version_back(self):
        with synced(1), self.assertRaises(RuntimeError) as e:
            update.install(self.cfg, self.env, {"cratekeeper": "v0.5.0"})
        self.assertIn("nothing changed", str(e.exception))
        self.assertEqual((self.env / "pyproject.toml").read_text(), PYPROJECT)

    def test_refused_while_mixxx_runs_or_bad_tag(self):
        with mock.patch.object(db, "mixxx_running", return_value=True), synced() as sync, \
                self.assertRaises(update.Busy):
            update.install(self.cfg, self.env, {"cratekeeper": "v0.5.0"})
        sync.assert_not_called()
        with self.assertRaises(ValueError):
            update.install(self.cfg, self.env, {"cue-guess": 'v1"; evil'})
        self.assertEqual((self.env / "pyproject.toml").read_text(), PYPROJECT)

    def test_newer_and_latest(self):
        self.assertTrue(update.newer("v0.10.0", "v0.9.0"))
        self.assertFalse(update.newer("v0.4.0", "v0.4.0"))
        body = json.dumps({"tag_name": "v0.5.0", "name": "v0.5.0", "body": "* notes", "html_url": "u"}).encode()
        with mock.patch.object(update.urllib.request, "urlopen", return_value=io.BytesIO(body)):
            self.assertEqual(update.latest(), {"tag": "v0.5.0", "name": "v0.5.0", "notes": "* notes", "url": "u"})

    def test_mods_pinned_to_github_are_checked_and_updated_with_cratekeeper(self):
        self.assertEqual(update.pinned(self.env), {"cratekeeper": "druppin/cratekeeper",
                                                   "cue-guess": "someone/mixxx-cue-guess"})  # not the local one
        releases = {"druppin/cratekeeper": {"tag": "v0.3.0"}, "someone/mixxx-cue-guess": {"tag": "v0.2.0"}}
        with mock.patch.object(update, "latest", side_effect=lambda repo: releases[repo]):
            self.assertEqual(update.check(self.env), ({"cue-guess": {"tag": "v0.2.0"}}, {}))
        with mock.patch.object(update, "latest", side_effect=OSError("404")):
            self.assertEqual(update.check(self.env), ({}, {"cratekeeper": "404", "cue-guess": "404"}))
        with synced():
            update.install(self.cfg, self.env, {"cue-guess": "v0.2.0"})
        self.assertEqual(update.current_tag(self.env, "cue-guess"), "v0.2.0")
        self.assertEqual(update.current_tag(self.env), "v0.3.0")  # Cratekeeper untouched
        self.assertEqual(update.can_roll_back(self.env), "cue-guess v0.1.0")

    def test_add_and_remove_run_uv_and_roll_back_on_failure(self):
        ok, bad = subprocess.CompletedProcess([], 0, "", "added"), subprocess.CompletedProcess([], 1, "", "uv says no")
        last = PYPROJECT.replace("v0.1.0", "v0.0.9")  # from the last update
        (self.env / "pyproject.toml.previous").write_text(last)
        with mock.patch.object(update, "latest", return_value={"tag": "v0.2.0"}), \
                mock.patch.object(update.subprocess, "run", return_value=ok) as run, \
                self.assertRaisesRegex(RuntimeError, "already installed"):
            update.add(self.cfg, self.env, "someone/new-mod")  # uv changed nothing: an earlier add did it
        self.assertEqual((self.env / "pyproject.toml.previous").read_text(), last)
        (self.env / "pyproject.toml.previous").write_text(PYPROJECT)
        self.assertEqual(run.call_args.args[0][1:5], ["add", "git+https://github.com/someone/new-mod", "--tag", "v0.2.0"])
        added = PYPROJECT + 'new-mod = { git = "x", tag = "v0.2.0" }\n'  # as uv would
        (self.env / "pyproject.toml").write_text(added)
        self.assertEqual(update.can_roll_back(self.env), "the mods before the last add or remove")
        with mock.patch.object(update.subprocess, "run", return_value=bad), synced(), \
                self.assertRaises(RuntimeError):
            update.remove(self.cfg, self.env, "cue-guess")
        self.assertEqual((self.env / "pyproject.toml").read_text(), added)
        for args in [("add", "not a repo"), ("remove", "cratekeeper")]:
            with self.assertRaises(ValueError):
                getattr(update, args[0])(self.cfg, self.env, args[1])
        with mock.patch.object(update, "latest", return_value={"tag": 'v1"; evil'}), self.assertRaises(ValueError):
            update.add(self.cfg, self.env, "someone/new-mod")
        with mock.patch.object(db, "mixxx_running", return_value=True), self.assertRaises(update.Busy):
            update.remove(self.cfg, self.env, "cue-guess")


if __name__ == "__main__":
    unittest.main()
