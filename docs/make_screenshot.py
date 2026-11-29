"""Renders docs/dashboard.png from made-up data (no real paths or private mods):
    QT_QPA_PLATFORM=offscreen uv run python docs/make_screenshot.py docs/dashboard.png"""
import sys, tempfile
from pathlib import Path
from unittest import mock
from PySide6.QtWidgets import QApplication, QLabel
from PySide6.QtGui import QPalette, QColor
from mixxx_harness import dashboard, host, mods, update, db
from mixxx_harness.mods import Owns
from mixxx_harness.testing import make_db

a = QApplication([]); a.setStyle("Fusion"); p = QPalette()
for role, c in [(QPalette.Window, "#202124"), (QPalette.WindowText, "#e8eaed"), (QPalette.Base, "#2a2b2e"),
                (QPalette.Text, "#e8eaed"), (QPalette.Button, "#303134"), (QPalette.ButtonText, "#e8eaed"),
                (QPalette.PlaceholderText, "#9aa0a6"), (QPalette.Highlight, "#58a6ff")]:
    p.setColor(role, QColor(c))
a.setPalette(p)

tmp = Path(tempfile.mkdtemp())
make_db(tmp / "mixxxdb.sqlite", [("/music/a.mp3", 0)], "/music")
env = tmp / "env"; env.mkdir()
(env / "pyproject.toml").write_text('name = "mixxx-harness-env"\n"mixxx-harness @ git+https://github.com/druppin/mixxx-harness@v0.6.0"\n')
(env / "pyproject.toml.previous").write_text('"mixxx-harness @ git+https://github.com/druppin/mixxx-harness@v0.5.0"\n')
cfg = host.Config(mixxx_db=tmp / "mixxxdb.sqlite", mixxx_cmd=["mixxx"], state_dir=tmp / "state", actions_log=tmp / "a.log")

class M:
    def __init__(s, name, version, owns): s.name, s.version, s.owns = name, version, owns
    def page(s): return QLabel()
ms = [M("cue-guess", "0.2.0", Owns(crates=frozenset({"Cues: review"}), new_cues=True)),
      M("example-live-crate", "1.0.0", Owns(crates=frozenset({f"Next {i}" for i in range(4)}), live=True))]
def ep(name, version, summary):
    e = mock.Mock(dist=mock.Mock(version=version, metadata={"Summary": summary})); e.name = name; return e
eps = [ep("cue-guess", "0.2.0", "A mixxx-harness mod that guesses where you'd put hot cues, from the ones you've already set"),
       ep("example-live-crate", "1.0.0", "Example: keeps a few crates up to date while Mixxx runs"),
       ep("example-tagger", "0.3.0", "Example: fills in genres from your folders")]
real_status = dashboard.status
with mock.patch.object(db, "mixxx_running", return_value=False), \
        mock.patch.object(mods, "entry_points", return_value=eps), \
        mock.patch.object(host, "disabled", return_value={"example-tagger"}), \
        mock.patch.object(update, "env_dir", return_value=env), \
        mock.patch.object(dashboard, "status", lambda cfg: (lambda s: (s[0], s[1], "/home/you/.mixxx/mixxxdb.sqlite · schema 39"))(real_status(cfg))):
    d = dashboard.Dashboard(cfg, ms, [])
    d.resize(960, 330); d.show(); a.processEvents()
    d.grab().save(sys.argv[1])
print("saved", sys.argv[1])
