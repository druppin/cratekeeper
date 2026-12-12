"""The dashboard: one tab per mod that offers a page, plus a Cratekeeper tab: whether it's safe to
launch, one row per mod (switch, what it is, what it claims, its state), and Cratekeeper updates; and
Crate and Playlist protection tabs (levels, hiding, deleted ones to restore). A mod offers a page with an optional method
`page() -> QWidget`. Needs PySide6 (`pip install cratekeeper[gui]`)."""
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from html import escape

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QProgressBar, QPushButton, QTableWidget,
                               QTableWidgetItem, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from cratekeeper import db, host, lists, mods, update

# shortcut: Mixxx doesn't say when its window is up, so step 2 counts as done after this. Use a real signal if Mixxx gains one.
MIXXX_OPENS_WITHIN = 60  # seconds; it took ~35 s on 2026-11-14


LEVELS = {"ok": "#3fb950", "busy": "#58a6ff", "warn": "#d29922", "bad": "#f85149"}  # read on light and dark


def status(cfg) -> tuple[str, str, str]:
    """(level, headline, detail) for the top of the Cratekeeper tab. The headline says it in words;
    the colour only repeats it."""
    try:
        con = db.connect(cfg.mixxx_db)
        version = db.schema_version(con)
        con.close()
    except Exception as e:  # missing or unreadable DB: show it, don't crash the window
        return "bad", "Can't read the Mixxx library", f"{cfg.mixxx_db}: {e}"
    detail = f"{cfg.mixxx_db} · schema {version}"
    if version not in db.VERIFIED_SCHEMAS:
        return "bad", f"Schema {version} isn't verified: mods won't write", detail
    s = host.read_progress(cfg.state_dir / "launch.json")
    try:
        running = db.mixxx_running()
    except Exception as e:
        return "bad", "Can't tell if Mixxx is running, so every write is refused", f"{detail} · {e}"
    if s and s.get("step") == 2 and running:
        return "busy", "Mixxx is running — live mods only; the rest run when it closes", detail
    if s:
        return "busy", "Mixxx is launching", detail
    if running:
        return "warn", "Mixxx is open, but not through Cratekeeper: mods wait until it closes", detail
    return "ok", "Mixxx is closed — safe to launch", detail


def owns_text(owns) -> tuple[str, str]:
    """A short summary of a claim ("11 crates · 4 fields") and the full one, for a tooltip."""
    short, full = [], []
    if owns.crates:
        short.append(f"{len(owns.crates)} crate{'s' * (len(owns.crates) > 1)}")
        full += [f"crate: {c}" for c in sorted(owns.crates)]
    if getattr(owns, "other_crates", False):
        short.append("other crates")
        full.append("every crate no other mod names")
    if owns.fields:
        short.append(f"{len(owns.fields)} field{'s' * (len(owns.fields) > 1)}")
        full.append("fields: " + ", ".join(sorted(owns.fields)))
    if owns.tracks:
        short.append("tracks")
        full.append("hiding and moving tracks, editing cues")
    if owns.new_cues:
        short.append("new cues")
        full.append("new hot cues, intro/outro and cue colors")
    return " · ".join(short) or "nothing", "\n".join(full) or "Changes nothing in the library"


def tidy_summary(text: str) -> str:
    """A package summary without the "a cratekeeper mod" every mod says: this list is all mods."""
    text = re.sub(r",? as an? cratekeeper mod\.?$", "", text.strip(), flags=re.I)
    rest = re.sub(r"^an? cratekeeper mod (that|which|to) ", "", text, flags=re.I)
    return rest[:1].upper() + rest[1:] if rest != text else text


def mod_rows(installed, warnings, eps, off) -> tuple[list[dict], list[str]]:
    """One row per mod, installed or switched off, with its state; and the warnings that
    aren't about any one of them."""
    loaded = {m.name: m for m in installed}
    dists = {ep.name: getattr(ep, "dist", None) for ep in eps}
    why, general = {}, []
    for w in warnings:
        name = w.split(":")[0].removeprefix("skipped ").removesuffix(" stopped") if ":" in w else None
        (why.setdefault(name, []) if name in loaded or name in dists else general).append(w)
    rows = []
    for name in sorted(set(loaded) | set(dists)):
        m, dist = loaded.get(name), dists.get(name)
        about = tidy_summary(dist.metadata["Summary"] or "") if dist else ""
        owns, owns_full = owns_text(m.owns) if m else ("", "")
        state = "off" if name in off else "problem" if name in why or not m else \
            "live" if getattr(m.owns, "live", False) else "on"
        rows.append(dict(name=name, version=m.version if m else (dist.version if dist else ""), about=about,
                         owns=owns, owns_full=owns_full, state=state,
                         why="\n".join(why.get(name, [])) or ("" if m or name in off else "didn't load")))
    return rows, general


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
        for w in (self.label, self.bar, self.detail):
            layout.addWidget(w)
        layout.addWidget(self.cancel, 0, Qt.AlignmentFlag.AlignLeft)
        self.timer = QTimer(self, interval=1000, timeout=self.refresh)
        self.timer.start()
        self.refresh()

    def refresh(self):
        s = host.read_progress(self.path)
        if not s:
            self.hide()
            return
        elapsed = int(time.time() - s["since"])
        if s["step"] == 2 and elapsed >= MIXXX_OPENS_WITHIN:  # Mixxx is up: the status line says so
            self.hide()
            return
        self.label.setText(f"Launching Mixxx, step {s['step']} of {host.STEPS}: {s['text']} ({elapsed} s)")
        self.detail.setText(s.get("detail", ""))
        self.cancel.setVisible(s["step"] == 1)  # only before Mixxx opens: after that, cancelling would lose the after pass
        self.show()


class StatusLine(QWidget):
    """The top of the Cratekeeper tab: is it safe to launch, and the log one click away."""

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.dot, self.headline, self.detail = QLabel("●"), QLabel(), QLabel()
        self.headline.setStyleSheet("font-size: 15pt; font-weight: 600;")
        self.detail.setStyleSheet("color: palette(placeholder-text);")
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        log = QPushButton("Open log")
        log.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(cfg.state_dir / "host.log"))))
        text = QVBoxLayout()
        text.addWidget(self.headline)
        text.addWidget(self.detail)
        row = QHBoxLayout(self)
        row.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignTop)
        row.addLayout(text, 1)
        row.addWidget(log, 0, Qt.AlignmentFlag.AlignTop)
        self.timer = QTimer(self, interval=2000, timeout=self.refresh)
        self.timer.start()
        self.refresh()

    def refresh(self):
        self.level, headline, detail = status(self.cfg)
        self.dot.setStyleSheet(f"color: {LEVELS[self.level]}; font-size: 22pt;")
        self.headline.setText(headline)
        self.detail.setText(detail)


class ModeSwitch(QWidget):
    """Performance or maintenance mode (host.mode), like a DJ app's modes."""

    ABOUT = {"performance": "Crates you hid, and crates and playlists mods ask to hide, are out of Mixxx.",
             "maintenance": "Mixxx shows everything: nothing is hidden."}

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.pick = QComboBox()
        self.pick.setAccessibleName("Mode")
        self.pick.addItems([m.capitalize() for m in host.MODES])
        self.pick.setCurrentIndex(host.MODES.index(host.mode(cfg)))
        self.pick.activated.connect(self.set_mode)
        self.said = plain(self.ABOUT[host.mode(cfg)])
        self.said.setWordWrap(True)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel("Mode:"))
        row.addWidget(self.pick)
        row.addWidget(self.said, 1)

    def set_mode(self, n):
        m = host.MODES[n]
        try:
            host.set_mode(self.cfg, m)
        except Exception as e:
            self.said.setText(f"Couldn't save: {e}")
            return
        self.said.setText(f"{self.ABOUT[m]} From when Mixxx next opens, or closes if it's open now.")


class ModList(QGroupBox):
    """One row per mod: its switch, name and version, what it is, what it claims, its state.
    Unticking one stops Cratekeeper loading it; the line below says what that did right now."""

    BADGES = {"on": ("on", "ok"), "live": ("live", "busy"), "off": ("off", None), "problem": ("problem", "bad")}

    def __init__(self, cfg, installed, warnings):
        super().__init__("Mods")
        self.cfg = cfg
        off = host.disabled(cfg)
        rows, general = mod_rows(installed, warnings, mods.entry_points(group=mods.GROUP), off)
        grid = QGridLayout()
        grid.setColumnStretch(2, 1)
        grid.setHorizontalSpacing(14)
        for i, r in enumerate(rows):
            box = QCheckBox(checked=r["name"] not in off)
            box.setToolTip(f"Switch {r['name']} on or off")
            box.toggled.connect(lambda on, name=r["name"]: self.switch(name, on))
            name = QLabel(f"<b>{escape(r['name'])}</b> <span style='color: palette(placeholder-text)'>"
                          f"{escape(r['version'])}</span>")
            about, owns = plain(r["about"]), plain(r["owns"])
            about.setWordWrap(True)
            owns.setToolTip(r["owns_full"])
            text, level = self.BADGES[r["state"]]
            badge = plain(text)
            badge.setStyleSheet(f"color: {LEVELS[level]}; font-weight: 600;" if level else "color: palette(placeholder-text);")
            badge.setToolTip(r["why"])
            for col, w in enumerate((box, name, about, owns, badge)):
                grid.addWidget(w, 2 * i, col)
            if r["why"]:  # a problem shows on its own mod's row, not in a list further down
                why = plain(r["why"])
                why.setWordWrap(True)
                why.setStyleSheet(f"color: {LEVELS['bad']};")
                grid.addWidget(why, 2 * i + 1, 1, 1, 4)
        layout = QVBoxLayout(self)
        layout.addLayout(grid)
        if not rows:
            layout.addWidget(QLabel("No mods installed. MODS.md in the Cratekeeper repo lists known ones."))
        for w in general:
            warn = plain(w)
            warn.setWordWrap(True)
            warn.setStyleSheet(f"color: {LEVELS['warn']};")
            layout.addWidget(warn)
        self.said = plain("")
        self.said.setWordWrap(True)
        self.said.hide()
        layout.addWidget(self.said)

    def switch(self, name, on):
        host.set_disabled(self.cfg, name, not on)
        self.said.setText(switch_effect(self.cfg, name, on))
        self.said.show()


def plain(text) -> QLabel:
    """A label that never reads its text as HTML (mod names and warnings come from mods)."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def switch_effect(cfg, name, on) -> str:
    """What switching `name` on or off does, given the launch running now (if any)."""
    s = host.read_progress(cfg.state_dir / "launch.json")
    if s and not s.get("sees_switches"):
        return (f"{name} switched {'on' if on else 'off'}. This Mixxx session was started by an older Cratekeeper, "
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


class Updates(QWidget):
    """One row: the installed Cratekeeper and GitHub-pinned mods, Check for updates, and a quiet roll back
    link. Newer releases' notes and one Install for all of them appear below it; under that, a box to
    install a new mod by its GitHub owner/repo (update.add). Only in the menu's
    Cratekeeper environment (update.env_dir()); a dev checkout says so."""

    def __init__(self, cfg):
        super().__init__()
        self.cfg, self.env, self.pool, self.job = cfg, update.env_dir(), ThreadPoolExecutor(1), None
        self.status, self.notes = QLabel(), QTextBrowser(openExternalLinks=True)
        self.status.setWordWrap(True)
        self.check, self.install = QPushButton("Check for updates"), QPushButton()
        self.back = QPushButton(flat=True)
        self.back.setStyleSheet("color: palette(placeholder-text); text-decoration: underline;")
        self.back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.repo = QLineEdit(placeholderText="New mod: GitHub owner/repo, as listed in MODS.md")
        self.add = QPushButton("Install mod")
        add_row = QHBoxLayout()
        add_row.addWidget(self.repo, 1)
        add_row.addWidget(self.add)
        row = QHBoxLayout()
        row.addWidget(self.status, 1)
        row.addWidget(self.check)
        row.addWidget(self.back)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(row)
        layout.addWidget(self.notes)
        layout.addWidget(self.install, 0, Qt.AlignmentFlag.AlignRight)
        layout.addLayout(add_row)
        self.notes.hide()
        self.install.hide()
        self.check.clicked.connect(lambda: self.run(lambda: update.check(self.env), self.checked))
        self.install.clicked.connect(lambda: self.run(
            lambda: update.install(self.cfg, self.env, {p: r["tag"] for p, r in self.found.items()}),
            self.installed, "Installing updates…"))
        self.back.clicked.connect(lambda: self.run(lambda: update.rollback(self.cfg, self.env), self.installed,
                                                   "Rolling back…"))
        self.add.clicked.connect(self.add_mod)
        self.repo.returnPressed.connect(self.add_mod)
        self.timer = QTimer(self, interval=200, timeout=self.poll)
        self.show_installed()

    def show_installed(self):
        if not self.env:
            self.status.setText("This isn't the menu's Cratekeeper environment (a development copy?), so updates are off here.")
            for w in (self.check, self.back, self.repo, self.add):
                w.hide()
            return
        self.staging = bool(os.environ.get("CRATEKEEPER_ENV"))
        mods = [f"{p} {update.current_tag(self.env, p)}" for p in update.pinned(self.env) if p != update.PACKAGE]
        self.status.setText((f"STAGING TEST ({self.env}): " if self.staging else "") +
                            f"Cratekeeper {update.current_tag(self.env)}" + (f" · mods: {', '.join(mods)}" if mods else ""))
        prev = update.can_roll_back(self.env)
        self.back.setText(f"roll back to {prev}")
        self.back.setVisible(bool(prev))

    def add_mod(self):
        repo = self.repo.text().strip().removeprefix("https://github.com/").strip("/")
        if repo:
            self.run(lambda: update.add(self.cfg, self.env, repo), self.installed, f"Installing {repo}…")

    def run(self, work, then, busy="Checking GitHub…"):
        if self.job:
            return
        for b in (self.check, self.install, self.back, self.add):
            b.setEnabled(False)
        self.status.setText(busy)
        self.job, self.then = self.pool.submit(work), then
        self.timer.start()

    def poll(self):
        if not self.job.done():
            return
        self.timer.stop()
        job, self.job = self.job, None
        for b in (self.check, self.install, self.back, self.add):
            b.setEnabled(True)
        try:
            result = job.result()
        except Exception as e:  # no network, Mixxx running, a failed sync: say so, keep the window
            self.show_installed()
            self.status.setText(f"{self.status.text()}\n{e}")
            return
        self.then(result)

    def checked(self, result):
        self.found, failed = result
        self.show_installed()
        self.notes.setMarkdown("\n\n".join(f"## {p}: {r['name']}\n\n{r['notes']}\n\n[On GitHub]({r['url']})"
                                           for p, r in self.found.items()))
        self.notes.setVisible(bool(self.found))
        self.install.setVisible(bool(self.found))
        if self.found:
            self.status.setText(f"{self.status.text()} · available: " +
                                ", ".join(f"{p} {r['tag']}" for p, r in self.found.items()))
            self.install.setText("Install updates (Mixxx must be closed)")
        else:
            self.status.setText(f"{self.status.text()} · " + ("nothing newer found" if failed else "everything is up to date"))
        for p, why in failed.items():
            self.status.setText(f"{self.status.text()}\ncouldn't check {p}: {why}")

    def installed(self, _):
        self.repo.clear()
        self.install.hide()
        self.notes.hide()
        self.show_installed()
        self.status.setText(f"{self.status.text()} · done: " + ("only the staging environment changed; nothing you run uses it."
                            if self.staging else "close and reopen this window; Mixxx uses it from its next launch."))


LEVEL_HELP = {
    "crates": {
        "off": "Not protected. If it's deleted, it waits under Deleted for 30 days.",
        "restore": "Brought back automatically if it's deleted. Mods may still change it.",
        "stay": "Restore, and no mod may delete it. Tracks can still be added and removed.",
        "keep": "Stay, and mods may only add tracks: no removing or live rewriting.",
        "freeze": "Keep, and mods may not add tracks either: no mod touches it.",
        "pin": "Freeze, and its track list as it is now is put back every time Mixxx opens or closes, "
               "even tracks you removed yourself. Set a lower level to change its tracks.",
    },
    "playlists": {  # mods can't write playlists, so only what Mixxx itself might lose
        "off": "Not protected. If it's deleted, it waits under Deleted for 30 days.",
        "restore": "Brought back automatically, with its tracks in order, if it's deleted.",
        "pin": "Restore, and its tracks as they are now, in order, are put back every time Mixxx opens or "
               "closes, even ones you removed or moved yourself. Set restore or off to change it.",
    },
}
ABOUT = {
    "crates": "Protection: <b>restore</b> brings it back if deleted · <b>stay</b> no mod may delete it · "
              "<b>keep</b> mods may only add tracks · <b>freeze</b> no mod touches it · "
              "<b>pin</b> puts its exact track list back every time. Each level includes the ones before it.",
    "playlists": "Protection: <b>restore</b> brings it back if deleted · <b>pin</b> also puts its exact "
                 "tracks and order back every time. Mods never change playlists. Auto DJ and history "
                 "playlists aren't listed: Mixxx manages those.",
}


class ListTab(QWidget):
    """One kind ("crates" or "playlists"): every one with who controls it, its protection level
    and (crates) whether it's hidden; select any number and change them at once. Deleted ones
    wait behind a button. Saved as you change them (host.set_protection, host.set_hidden), by id,
    so renaming in Mixxx keeps them. A crate a mod manages is the mod's: its row can't be
    changed here. Re-read each time the tab is shown."""

    FILTERS = {"crates": ["All", "Yours", "Managed by mods", "Protected", "Hidden"],
               "playlists": ["All", "Protected", "Hidden"]}

    def __init__(self, cfg, kind, installed=()):
        super().__init__()
        self.cfg, self.kind, self.installed = cfg, kind, installed
        crates = kind == "crates"
        title = QLabel(f"{kind[:-1].capitalize()} protection")
        title.setStyleSheet("font-size: 15pt; font-weight: 600;")
        guards = "every mod, and from deletions in Mixxx" if crates else "deletions in Mixxx"
        built_in = plain(f"Built into Cratekeeper, not a mod: it keeps your {kind} safe from {guards}, "
                         "whichever mods you install.")
        built_in.setStyleSheet("color: palette(placeholder-text);")
        about = QLabel(ABOUT[kind] + (" <b>Hide</b> takes a crate out of Mixxx until you show it again, and "
                                      "keeps its tracks out of every mod's crates (Suggested next too)."
                                      if crates else "") +
                      " In performance mode (Cratekeeper tab), mods may hide some from Mixxx; maintenance mode shows all.")
        about.setWordWrap(True)
        self.find = QLineEdit(placeholderText=f"Find a {kind[:-1]}", clearButtonEnabled=True)
        self.find.textChanged.connect(self.filter)
        self.show_only = QComboBox()
        self.show_only.setAccessibleName("Show")
        self.show_only.addItems(self.FILTERS[kind])
        self.show_only.currentTextChanged.connect(self.filter)
        self.deleted_btn = QPushButton(checkable=True)
        self.deleted_btn.toggled.connect(lambda on: self.gone_box.setVisible(on))
        top = QHBoxLayout()
        top.addWidget(self.find, 1)
        top.addWidget(QLabel("Show:"))
        top.addWidget(self.show_only)
        top.addWidget(self.deleted_btn)

        self.gone_box = QGroupBox("Deleted")
        self.gone = QListWidget()
        self.gone.setAccessibleName(f"Deleted {kind}")
        self.gone.setMaximumHeight(110)
        restore, let_go = QPushButton("Restore"), QPushButton("Let go")
        restore.clicked.connect(lambda: self.act(host.restore_deleted))
        let_go.clicked.connect(lambda: self.act(host.let_go))
        buttons = QHBoxLayout()
        buttons.addWidget(plain(f"{kind.capitalize()} deleted while unprotected, kept 30 days. Restore needs Mixxx closed."), 1)
        buttons.addWidget(let_go)
        buttons.addWidget(restore)
        box = QVBoxLayout(self.gone_box)
        box.addWidget(self.gone)
        box.addLayout(buttons)
        self.gone_box.hide()

        self.columns = ["Name", "Tracks"] + (["Who controls it"] if crates else []) + ["Protection", "Hidden"]
        self.table = QTableWidget(0, len(self.columns))
        self.table.setHorizontalHeaderLabels(self.columns)
        self.table.setAccessibleName(kind.capitalize())
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.itemSelectionChanged.connect(self.selected_changed)

        self.count = QLabel()
        self.level = QComboBox()
        self.level.setAccessibleName("Set protection for the selected")
        self.level.addItem("Set protection…")
        for level in lists.LEVELS if crates else lists.PLAYLIST_LEVELS:
            self.level.addItem(level)
            self.level.setItemData(self.level.count() - 1, LEVEL_HELP[kind][level], Qt.ItemDataRole.ToolTipRole)
        self.level.activated.connect(lambda n: n and self.set_level(self.level.itemText(n)))
        self.hide_btn, self.show_btn = QPushButton("Hide"), QPushButton("Show")
        self.hide_btn.clicked.connect(lambda: self.set_hidden(True))
        self.show_btn.clicked.connect(lambda: self.set_hidden(False))
        select_all = QPushButton("Select all shown")
        select_all.clicked.connect(self.select_shown)
        bar = QHBoxLayout()
        bar.addWidget(self.count)
        bar.addWidget(self.level)
        if crates:
            bar.addWidget(self.hide_btn)
            bar.addWidget(self.show_btn)
        bar.addStretch()
        bar.addWidget(select_all)

        self.said = plain("")
        self.said.setWordWrap(True)
        layout = QVBoxLayout(self)
        for w in (title, built_in, about):
            layout.addWidget(w)
        layout.addLayout(top)
        layout.addWidget(self.gone_box)
        layout.addWidget(self.table, 1)
        layout.addLayout(bar)
        layout.addWidget(self.said)
        self.rows = []
        # Each launch pass rewrites the snapshot (and deleted.json), so reload when they change.
        self.seen = self.stamp()
        self.timer = QTimer(self, interval=2000, timeout=self.watch)
        self.timer.start()

    def stamp(self):
        def mtime(name):
            try:
                return os.stat(self.cfg.state_dir / name).st_mtime_ns
            except OSError:
                return None
        return mtime("lists.json"), mtime("deleted.json")

    def watch(self):
        if (now := self.stamp()) != self.seen:
            self.seen = now
            if self.isVisible():
                self.reload_keeping_selection()

    def showEvent(self, event):
        self.seen = self.stamp()
        self.load()
        super().showEvent(event)

    # --- what's in the library, and who controls each ---------------------------------------

    def control(self, name: str, records: dict) -> tuple[list[str], str]:
        """(mods that manage the crate, the "Who controls it" text)."""
        managers = [m.name for m in self.installed if name in m.owns.crates or name.startswith(tuple(m.owns.crate_prefixes))]
        made = records.get(name, (None,))[0]
        if managers:
            return managers, ", ".join(f"{n} (made it)" if n == made else n for n in managers)
        editors = [m.name for m in self.installed if m.owns.other_crates]
        return [], "you" + (f" · made by {made}" if made else "") + (f" · {', '.join(editors)} can edit" if editors else "")

    def load(self):
        crates = self.kind == "crates"
        try:
            prot, waiting = host.protection(self.cfg)[self.kind], host.deleted(self.cfg)
            hid, perf = host.hidden(self.cfg), host.mode(self.cfg) == "performance"
            records = mods.crate_records(self.cfg.actions_log) if crates else {}
            con = db.connect(self.cfg.mixxx_db)
            try:
                found = [(cid, name, count) for cid, name, _, count in db.crates(con)] if crates else \
                    [tuple(r) for r in con.execute(
                        "SELECT p.id, p.name, (SELECT count(*) FROM PlaylistTracks t WHERE t.playlist_id = p.id) "
                        "FROM Playlists p WHERE p.hidden = 0 ORDER BY p.name COLLATE NOCASE")]
            finally:
                con.close()
        except Exception as e:  # unreadable library or settings: say so, keep the window
            self.said.setText(f"Can't show {self.kind}: {e}")
            prot, waiting, records, found, perf = {}, [], {}, [], True
            hid = {"want": set(), "parked": {}, "playlists_parked": {}, "by_mods": {"crates": {}, "playlists": {}}}
        present = {i for i, *_ in found}
        parked_now = hid["parked" if crates else "playlists_parked"]
        by = hid["by_mods"][self.kind]
        found += [(i, d["name"], len(d["tracks"])) for i, d in parked_now.items() if i not in present]
        found.sort(key=lambda r: r[1].casefold())
        self.rows = []
        for i, name, count in found:
            managers, who = self.control(name, records) if crates else ([], "")
            parked, want = i in parked_now and i not in present, crates and i in hid["want"]
            hides = perf and (want or i in by)
            state = ("hidden" if hides else "back at next launch") if parked else \
                ("hides at next launch" if hides else "hidden in performance mode" if want else "")
            if hides and i in by:
                state += f" (asked by {by[i]})"
            level = prot.get(i, {}).get("level", "off")
            self.rows.append({"id": i, "name": name, "count": count, "managers": managers, "who": who,
                              "level": f"by {', '.join(managers)}" if managers else level, "hidden": state})
        self.table.setRowCount(len(self.rows))
        for r, row in enumerate(self.rows):
            cells = [row["name"], str(row["count"])] + ([row["who"]] if crates else []) + [row["level"], row["hidden"]]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if row["managers"]:
                    item.setToolTip(f"Managed by {', '.join(row['managers'])}: the mod looks after it, so it "
                                    "can't be changed here. Only that mod can write to it.")
                self.table.setItem(r, c, item)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.gone.clear()
        for n, e in enumerate(waiting):
            if e["kind"] + "s" == self.kind:
                item = QListWidgetItem(f"{e['data']['name']}  ({len(e['data']['tracks'])} tracks) · "
                                       f"noticed {e['noticed'].replace('T', ' ')[:16]}")
                item.setData(Qt.ItemDataRole.UserRole, n)  # its place in host.deleted(), both kinds
                self.gone.addItem(item)
        self.deleted_btn.setText(f"Deleted ({self.gone.count()})")
        self.deleted_btn.setEnabled(self.gone.count() > 0)
        if not self.gone.count():
            self.deleted_btn.setChecked(False)
        self.filter()
        self.selected_changed()

    def filter(self):
        text, only = self.find.text().casefold(), self.show_only.currentText()
        for r, row in enumerate(self.rows):
            keep = {"All": True, "Yours": not row["managers"], "Managed by mods": bool(row["managers"]),
                    "Protected": not row["managers"] and row["level"] != "off",
                    "Hidden": bool(row["hidden"])}[only]
            self.table.setRowHidden(r, text not in row["name"].casefold() or not keep)

    # --- changing the selected ------------------------------------------------------------------

    def selected(self) -> list[dict]:
        return [self.rows[i.row()] for i in self.table.selectionModel().selectedRows()]

    def selected_changed(self):
        n = len(self.selected())
        self.count.setText(f"{n} selected:" if n else "Select rows to change them (Ctrl or Shift for several):")
        for w in (self.level, self.hide_btn, self.show_btn):
            w.setEnabled(n > 0)

    def select_rows(self, rows):
        self.table.clearSelection()
        model = self.table.selectionModel()
        for r in rows:
            model.select(self.table.model().index(r, 0), model.SelectionFlag.Select | model.SelectionFlag.Rows)

    def select_shown(self):
        self.select_rows(r for r in range(self.table.rowCount()) if not self.table.isRowHidden(r))

    def _yours(self, rows) -> tuple[list[dict], str]:
        mine = [r for r in rows if not r["managers"]]
        skipped = len(rows) - len(mine)
        return mine, f" Left {skipped} managed by mods alone." if skipped else ""

    def set_level(self, level):
        rows, note = self._yours(self.selected())
        self.level.setCurrentIndex(0)
        try:
            h = host.hidden(self.cfg)["parked" if self.kind == "crates" else "playlists_parked"]
            con = db.connect(self.cfg.mixxx_db)
            try:
                for row in rows:  # pin keeps each one's track list as it is now
                    i, crates = row["id"], self.kind == "crates"
                    tracks = None if level != "pin" else h[i]["tracks"] if i in h else \
                        lists.crate_tracks(con, i) if crates else lists.playlist_tracks(con, i)
                    created = None if crates else h[i]["date_created"] if i in h else \
                        con.execute("SELECT date_created FROM Playlists WHERE id = ?", (i,)).fetchone()[0]
                    host.set_protection(self.cfg, self.kind, i, level, tracks, created)
            finally:
                con.close()
        except Exception as e:
            self.said.setText(f"Couldn't save: {e}")
            return
        when = "Live mods see it at once; the rest when Mixxx next opens or closes." if self.kind == "crates" \
            else "It counts from when Mixxx next opens or closes."
        self.said.setText(f"{len(rows)} {self.kind if len(rows) != 1 else self.kind[:-1]} set to {level}. "
                          f"{LEVEL_HELP[self.kind][level]} {when}{note}")
        self.reload_keeping_selection()

    def set_hidden(self, on):
        rows, note = self._yours(self.selected())
        try:
            host.set_hidden(self.cfg, [r["id"] for r in rows], on)
        except Exception as e:
            self.said.setText(f"Couldn't save: {e}")
            return
        n = f"{len(rows)} crate{'' if len(rows) == 1 else 's'}"
        self.said.setText((f"{n} hidden from when Mixxx next opens or closes. Their tracks stay out of every mod's "
                           "crates from now on." if on else f"{n} shown again from when Mixxx next opens or closes.")
                          + note)
        self.reload_keeping_selection()

    def reload_keeping_selection(self):
        ids = {r["id"] for r in self.selected()}
        self.load()
        self.select_rows(r for r, row in enumerate(self.rows) if row["id"] in ids)

    def act(self, fn):
        item = self.gone.currentItem()
        if item is None:
            self.said.setText(f"Pick a deleted {self.kind[:-1]} first.")
            return
        try:
            result = fn(self.cfg, item.data(Qt.ItemDataRole.UserRole))
        except Exception as e:  # Mixxx running, say
            self.said.setText(str(e))
            return
        self.said.setText(f"Done: {result}." if result else "Let go.")
        self.load()


class Dashboard(QTabWidget):
    def __init__(self, cfg, installed, warnings):
        super().__init__()
        self.setWindowTitle("Cratekeeper")
        self.resize(1000, 700)
        home = QWidget()
        layout = QVBoxLayout(home)
        layout.setSpacing(12)
        layout.addWidget(StatusLine(cfg))
        layout.addWidget(ModeSwitch(cfg))
        layout.addWidget(LaunchProgress(cfg))
        layout.addWidget(ModList(cfg, installed, warnings))
        layout.addStretch()
        layout.addWidget(Updates(cfg))
        self.addTab(home, "Cratekeeper")
        for kind, tab in (("crates", ListTab(cfg, "crates", installed)), ("playlists", ListTab(cfg, "playlists"))):
            self.addTab(tab, f"{kind[:-1].capitalize()} protection")
            self.setTabToolTip(self.count() - 1, f"Part of Cratekeeper: protection levels for your {kind}, "
                                                 "and deleted ones to restore")
        for m in installed:
            if hasattr(m, "page"):
                try:
                    self.addTab(m.page(), m.name)
                except Exception as e:  # a broken page mustn't take the dashboard down
                    self.addTab(QLabel(f"{m.name}'s page failed to open: {e!r}"), m.name)


def main(cfg) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Cratekeeper")
    app.setDesktopFileName("cratekeeper-dashboard")  # KDE takes the window's icon from that menu entry
    installed, warnings = mods.load(host.disabled(cfg))
    window = Dashboard(cfg, installed, warnings)
    window.show()
    return app.exec()
