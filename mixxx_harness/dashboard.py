"""The dashboard: one tab per mod that offers a page, plus a Harness tab listing installed
mods, what each owns, and any warnings. A mod offers a page with an optional method
`page() -> QWidget`. Needs PySide6 (`pip install mixxx-harness[gui]`)."""
import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QTabWidget, QVBoxLayout, QWidget

from mixxx_harness import db, mods


def summary(cfg, installed, warnings) -> str:
    lines = [f"Database: {cfg.mixxx_db}"]
    try:
        con = db.connect(cfg.mixxx_db)
        version = db.schema_version(con)
        con.close()
        ok = "verified" if version in db.VERIFIED_SCHEMAS else "NOT verified: no writes"
        lines.append(f"Schema version: {version} ({ok})")
    except Exception as e:  # missing or unreadable DB: show it, don't crash the window
        lines.append(f"Can't read the database: {e}")
    try:
        lines.append(f"Mixxx running: {'yes (writes wait until it closes)' if db.mixxx_running() else 'no'}")
    except Exception as e:
        lines.append(f"Can't tell if Mixxx is running (writes are refused): {e}")
    lines.append("")
    lines.append("Mods:" if installed else "No mods installed.")
    for m in installed:
        owns = [f"crates {sorted(m.owns.crates)}"] if m.owns.crates else []
        owns += [f"fields {sorted(m.owns.fields)}"] if m.owns.fields else []
        owns += ["track hiding"] if m.owns.tracks else []
        owns += ["new hot cues, intro/outro and cue colors"] if m.owns.new_cues else []
        lines.append(f"  {m.name} {m.version}: owns {', '.join(owns) or 'nothing'}")
    lines += [""] + [f"Warning: {w}" for w in warnings] if warnings else []
    return "\n".join(lines)


class Dashboard(QTabWidget):
    def __init__(self, cfg, installed, warnings):
        super().__init__()
        self.setWindowTitle("Mixxx harness")
        self.resize(1000, 700)
        home = QWidget()
        label = QLabel(summary(cfg, installed, warnings))
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout = QVBoxLayout(home)
        layout.addWidget(label)
        layout.addStretch()
        self.addTab(home, "Harness")
        for m in installed:
            if hasattr(m, "page"):
                try:
                    self.addTab(m.page(), m.name)
                except Exception as e:  # a broken page mustn't take the dashboard down
                    self.addTab(QLabel(f"{m.name}'s page failed to open: {e!r}"), m.name)


def main(cfg) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Mixxx harness")
    installed, warnings = mods.load()
    window = Dashboard(cfg, installed, warnings)
    window.show()
    return app.exec()
