"""The dashboard: one tab per mod that offers a page, plus a Harness tab listing installed
mods, what each owns, and any warnings. A mod offers a page with an optional method
`page() -> QWidget`. Needs PySide6 (`pip install mixxx-harness[gui]`)."""
import sys
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QLabel, QProgressBar, QTabWidget, QVBoxLayout, QWidget

from mixxx_harness import db, host, mods

# shortcut: Mixxx doesn't say when its window is up, so step 2 counts as done after this. Use a real signal if Mixxx gains one.
MIXXX_OPENS_WITHIN = 60  # seconds; it took ~35 s on 2026-11-14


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


class LaunchProgress(QWidget):
    """While a launch runs: its step, a busy bar, seconds elapsed and its latest log line."""

    def __init__(self, path):
        super().__init__()
        self.path = path
        self.label, self.bar, self.detail = QLabel(), QProgressBar(), QLabel()
        self.bar.setRange(0, 0)  # busy: mods can't say how far along they are
        self.detail.setWordWrap(True)
        layout = QVBoxLayout(self)
        for w in (self.label, self.bar, self.detail):
            layout.addWidget(w)
        self.timer = QTimer(self, interval=1000, timeout=self.refresh)
        self.timer.start()
        self.refresh()

    def refresh(self):
        s = host.read_progress(self.path)
        if not s:
            self.hide()
            return
        elapsed = int(time.time() - s["since"])
        running = s["step"] == 2 and elapsed >= MIXXX_OPENS_WITHIN
        self.label.setText("Mixxx is running." if running else
                           f"Launching Mixxx, step {s['step']} of {host.STEPS}: {s['text']} ({elapsed} s)")
        self.bar.setVisible(not running)
        self.detail.setText("" if running else s.get("detail", ""))
        self.show()


class Dashboard(QTabWidget):
    def __init__(self, cfg, installed, warnings):
        super().__init__()
        self.setWindowTitle("Mixxx harness")
        self.resize(1000, 700)
        home = QWidget()
        label = QLabel(summary(cfg, installed, warnings))
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setWordWrap(True)  # a long "owns" line wraps instead of widening the window
        layout = QVBoxLayout(home)
        layout.addWidget(label)
        layout.addWidget(LaunchProgress(cfg.state_dir / "launch.json"))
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
    app.setDesktopFileName("mixxx-harness-dashboard")  # KDE takes the window's icon from that menu entry
    installed, warnings = mods.load()
    window = Dashboard(cfg, installed, warnings)
    window.show()
    return app.exec()
