"""The host (cratesync's docs/restructure.md, step 4): start Mixxx through this, and every
installed mod's changes are applied before Mixxx opens and again after it closes.

    python -m mixxx_harness launch      # back up, apply, start Mixxx, apply again on close
    python -m mixxx_harness plan        # dry run: print what each mod would change
    python -m mixxx_harness dashboard   # a window with one page per mod (needs PySide6)

Config: ~/.config/mixxx-harness/config.toml (or $MIXXX_HARNESS_CONFIG); every key optional:
    mixxx_db = "~/.mixxx/mixxxdb.sqlite"
    mixxx_cmd = "mixxx"                  # e.g. "mixxx --settings-path ~/mixxx-test"
    state_dir = "~/.local/state/mixxx-harness"   # backups/, host.log
    actions_log = "<state_dir>/actions.log"
    backups_kept = 20
"""
import logging
import os
import shlex
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

from mixxx_harness import db, mods

log = logging.getLogger("mixxx_harness")
DEFAULT_CONFIG = "~/.config/mixxx-harness/config.toml"


@dataclass
class Config:
    mixxx_db: Path
    mixxx_cmd: list[str]
    state_dir: Path
    actions_log: Path
    backups_kept: int = 20

    @property
    def backup_dir(self) -> Path:
        return self.state_dir / "backups"


def load_config(path: str | None = None) -> Config:
    path = Path(os.path.expanduser(path or os.environ.get("MIXXX_HARNESS_CONFIG", DEFAULT_CONFIG)))
    raw = tomllib.loads(path.read_text()) if path.is_file() else {}
    unknown = set(raw) - {"mixxx_db", "mixxx_cmd", "state_dir", "actions_log", "backups_kept"}
    if unknown:
        raise ValueError(f"{path}: unknown keys {sorted(unknown)}")
    state = Path(os.path.expanduser(raw.get("state_dir", "~/.local/state/mixxx-harness")))
    return Config(
        mixxx_db=Path(os.path.expanduser(raw.get("mixxx_db", "~/.mixxx/mixxxdb.sqlite"))),
        mixxx_cmd=[os.path.expanduser(a) for a in shlex.split(raw.get("mixxx_cmd", "mixxx"))],
        state_dir=state,
        actions_log=Path(os.path.expanduser(raw.get("actions_log", str(state / "actions.log")))),
        backups_kept=int(raw.get("backups_kept", 20)),
    )


def notify(message: str) -> None:
    """A desktop notification: the host runs from the app menu, with no terminal."""
    try:
        subprocess.run(["notify-send", "-a", "mixxx-harness", "Mixxx", message], timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass  # no notification daemon: the log still has it


def apply_mods(cfg: Config, when: str) -> None:
    """Apply every mod's plan. Never raises: Mixxx must start whatever a mod does."""
    try:
        installed, warnings = mods.load()
        planned, more = mods.run(cfg.mixxx_db, installed, cfg.backup_dir, cfg.actions_log, dry_run=False)
    except Exception:
        log.exception("%s: applying mods failed; nothing from this round was written", when)
        notify("Mod changes failed; see the harness log.")
        return
    for w in warnings + more:
        log.warning("%s: %s", when, w)
    if warnings or more:
        notify(f"{len(warnings + more)} mod(s) skipped; see the harness log.")
    for name, changes in planned.items():
        log.info("%s: %s applied %d change(s)", when, name, len(changes))


def launch(cfg: Config) -> int:
    if db.mixxx_running():
        log.error("Mixxx is already running; close it and launch again")
        notify("Mixxx is already open, so mod changes weren't applied. Close it and open it again.")
        return 1
    log.info("backup: %s", db.backup_kept(cfg.mixxx_db, cfg.backup_dir, "before", cfg.backups_kept))
    apply_mods(cfg, "before Mixxx")
    code = subprocess.run(cfg.mixxx_cmd).returncode
    log.info("Mixxx exited with %s", code)
    apply_mods(cfg, "after Mixxx")
    return 0


def plan(cfg: Config) -> int:
    installed, warnings = mods.load()
    planned, more = mods.run(cfg.mixxx_db, installed, cfg.backup_dir, cfg.actions_log, dry_run=True)
    for w in warnings + more:
        print(w)
    if not installed:
        print("no mods installed")
    for name, changes in planned.items():
        print(f"{name}: {len(changes)} change(s)")
        for ch in changes:
            print("  " + mods.describe(ch))
    return 0
