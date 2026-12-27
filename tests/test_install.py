"""scripts/install.sh in a throwaway home, with uv, curl and pgrep stubbed."""
import os
import re
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/install.sh"


@unittest.skipUnless(os.uname().sysname == "Linux" and os.getuid() != 0, "Linux, not root")
class Install(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home, self.bin = Path(tmp.name) / "a home", Path(tmp.name) / "bin"
        (self.home / ".mixxx").mkdir(parents=True)
        (self.home / ".mixxx/mixxxdb.sqlite").touch()
        self.bin.mkdir()
        for name, code in (("uv", 0), ("curl", 0), ("pgrep", 1)):
            self.stub(name, code)
        self.system = Path(tmp.name) / "org.mixxx.Mixxx.desktop"
        self.system.write_text("[Desktop Entry]\nName=Mixxx\nExec=sh -c \"mixxx\"\nIcon=mixxx\n")
        self.env = self.home / ".local/share/cratekeeper-env/pyproject.toml"
        self.apps = self.home / ".local/share/applications"

    def stub(self, name, code):
        (self.bin / name).write_text(f"#!/bin/sh\nexit {code}\n")
        (self.bin / name).chmod(0o755)

    def run_it(self):
        return subprocess.run(["sh", SCRIPT], capture_output=True, text=True, env={
            "HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "MIXXX_DESKTOP": str(self.system)})

    def test_fresh(self):
        done = self.run_it()
        self.assertEqual(done.returncode, 0, done.stderr)
        tag = "v" + tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
        env = tomllib.loads(self.env.read_text())["tool"]["uv"]
        self.assertEqual(env["sources"]["cratekeeper"]["tag"], tag)  # release.sh bumped it
        self.assertTrue(env["override-dependencies"][0].endswith("@" + tag))
        run = f'Exec="{self.bin}/uv" run --frozen --project "{self.env.parent}" python -m cratekeeper'
        mixxx = (self.apps / "org.mixxx.Mixxx.desktop").read_text()
        self.assertEqual(mixxx, re.sub("Exec=.*", lambda _: run + " launch", self.system.read_text()))
        self.assertIn(run + " dashboard\n", (self.apps / "cratekeeper-dashboard.desktop").read_text())

    def test_keeps_what_is_there(self):
        files = [self.env, self.apps / "org.mixxx.Mixxx.desktop", self.apps / "cratekeeper-dashboard.desktop"]
        for f in files:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("mine\n")
        done = self.run_it()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([f.read_text() for f in files], ["mine\n"] * 3)
        self.assertIn("cratekeeper launch", done.stdout)  # told what to change by hand

    def test_refuses_while_mixxx_runs(self):
        self.stub("pgrep", 0)
        self.assertNotEqual(self.run_it().returncode, 0)
        self.assertFalse((self.home / ".local").exists())

    def test_failed_sync_leaves_the_menu(self):
        self.stub("uv", 1)
        self.assertNotEqual(self.run_it().returncode, 0)
        self.assertEqual(list(self.apps.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
