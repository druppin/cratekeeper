"""The dashboard: one tab per mod that offers a page, plus a Harness tab listing installed
mods, what each owns, and any warnings. A mod offers a page with an optional method
`page() -> QWidget`. Needs PySide6 (`pip install mixxx-harness[gui]`)."""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QCheckBox, QGroupBox, QLabel, QProgressBar, QPushButton, QTextBrowser, QTabWidget, QVBoxLayout, QWidget

from mixxx_harness import db, host, mods, update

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

    def __init__(self, cfg):
        super().__init__()
        self.cfg, self.path = cfg, cfg.state_dir / "launch.json"
        self.label, self.bar, self.detail = QLabel(), QProgressBar(), QLabel()
        self.cancel = QPushButton("Cancel launch (then untick the stuck mod and open Mixxx again)")
        self.cancel.clicked.connect(lambda: host.cancel_launch(self.cfg) and self.refresh())
        self.bar.setRange(0, 0)  # busy: mods can't say how far along they are
        self.detail.setWordWrap(True)
        layout = QVBoxLayout(self)
        for w in (self.label, self.bar, self.detail, self.cancel):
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
        self.cancel.setVisible(s["step"] == 1)  # only before Mixxx opens: after that, cancelling would lose the after pass
        self.show()


class ModSwitches(QGroupBox):
    """One checkbox per installed mod; unticking one stops the harness from loading it.
    The line under them says what a switch just did, given the launch running right now."""

    def __init__(self, cfg):
        super().__init__("Mods on/off")
        self.cfg = cfg
        layout = QVBoxLayout(self)
        off = host.disabled(cfg)
        names = sorted({ep.name for ep in mods.entry_points(group=mods.GROUP)})
        for name in names:
            box = QCheckBox(name, checked=name not in off)
            box.toggled.connect(lambda on, name=name: self.switch(name, on))
            layout.addWidget(box)
        self.said = QLabel("" if names else "No mods installed.")
        self.said.setWordWrap(True)
        layout.addWidget(self.said)

    def switch(self, name, on):
        host.set_disabled(self.cfg, name, not on)
        self.said.setText(switch_effect(self.cfg, name, on))


def switch_effect(cfg, name, on) -> str:
    """What switching `name` on or off does, given the launch running now (if any)."""
    s = host.read_progress(cfg.state_dir / "launch.json")
    if s and not s.get("sees_switches"):
        return (f"{name} switched {'on' if on else 'off'}. This Mixxx session was started by an older harness, "
                "which doesn't see switches: it applies from the next launch.")
    if not s:
        return f"{name} {'loads' if on else 'won’t load'} from the next launch."
    if s.get("step") == 1:
        return (f"{name} switched {'on' if on else 'off'}; the pass under way keeps the mods it started with. "
                f"{'' if on else 'If it is stuck, cancel the launch below. '}It counts from the pass after Mixxx closes.")
    live = name in cfg.live_mods
    if on:
        return f"{name} runs when Mixxx closes{'; its live updates start again at the next launch' if live else ''}."
    return f"{name} {'stops at its next live update, and ' if live else ''}is skipped when Mixxx closes."


class Updates(QGroupBox):
    """Check GitHub for a newer harness release, read its notes, install it or roll back.
    Only in the menu's harness environment (update.env_dir()); a dev checkout says so."""

    def __init__(self, cfg):
        super().__init__("Harness updates")
        self.cfg, self.env, self.pool, self.job = cfg, update.env_dir(), ThreadPoolExecutor(1), None
        self.status, self.notes = QLabel(), QTextBrowser(openExternalLinks=True)
        self.status.setWordWrap(True)
        self.check, self.install, self.back = QPushButton("Check for updates"), QPushButton(), QPushButton()
        layout = QVBoxLayout(self)
        for w in (self.status, self.check, self.notes, self.install, self.back):
            layout.addWidget(w)
        self.notes.hide()
        self.install.hide()
        self.check.clicked.connect(lambda: self.run(update.latest, self.checked))
        self.install.clicked.connect(lambda: self.run(lambda: update.install(self.cfg, self.env, self.release["tag"]),
                                                      self.installed, f"Installing {self.release['tag']}…"))
        self.back.clicked.connect(lambda: self.run(lambda: update.rollback(self.cfg, self.env), self.installed,
                                                   "Rolling back…"))
        self.timer = QTimer(self, interval=200, timeout=self.poll)
        self.show_installed()

    def show_installed(self):
        if not self.env:
            self.status.setText("This isn't the menu's harness environment (a development copy?), so updates are off here.")
            self.check.hide()
            self.back.hide()
            return
        self.staging = bool(os.environ.get("MIXXX_HARNESS_ENV"))
        self.setTitle(f"Harness updates (STAGING TEST: {self.env})" if self.staging else "Harness updates")
        self.status.setText(f"Installed: {update.current_tag(self.env)}")
        prev = update.can_roll_back(self.env)
        self.back.setText(f"Roll back to {prev}")
        self.back.setVisible(bool(prev))

    def run(self, work, then, busy="Checking GitHub…"):
        if self.job:
            return
        for b in (self.check, self.install, self.back):
            b.setEnabled(False)
        self.status.setText(busy)
        self.job, self.then = self.pool.submit(work), then
        self.timer.start()

    def poll(self):
        if not self.job.done():
            return
        self.timer.stop()
        job, self.job = self.job, None
        for b in (self.check, self.install, self.back):
            b.setEnabled(True)
        try:
            result = job.result()
        except Exception as e:  # no network, Mixxx running, a failed sync: say so, keep the window
            self.show_installed()
            self.status.setText(f"{self.status.text()}\n{e}")
            return
        self.then(result)

    def checked(self, release):
        self.release, now = release, update.current_tag(self.env)
        self.show_installed()
        self.notes.setMarkdown(f"## {release['name']}\n\n{release['notes']}\n\n[On GitHub]({release['url']})")
        self.notes.show()
        if now and update.newer(release["tag"], now):
            self.status.setText(f"Installed: {now}. {release['tag']} is available.")
            self.install.setText(f"Install {release['tag']} (Mixxx must be closed)")
            self.install.show()
        else:
            self.status.setText(f"Installed: {now}. That's the newest release.")
            self.install.hide()

    def installed(self, _):
        self.install.hide()
        self.notes.hide()
        self.show_installed()
        self.status.setText(f"{self.status.text()}. Done: " + ("only the staging environment changed; nothing you run uses it."
                            if self.staging else "close and reopen this window; Mixxx uses it from its next launch."))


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
        layout.addWidget(ModSwitches(cfg))
        layout.addWidget(Updates(cfg))
        layout.addWidget(LaunchProgress(cfg))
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
    installed, warnings = mods.load(host.disabled(cfg))
    window = Dashboard(cfg, installed, warnings)
    window.show()
    return app.exec()
