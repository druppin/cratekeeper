"""The host: start Mixxx through this, and every
installed mod's changes are applied before Mixxx opens and again after it closes.

    python -m mixxx_harness launch      # back up, apply, start Mixxx, apply again on close
    python -m mixxx_harness plan        # dry run: print what each mod would change
    python -m mixxx_harness dashboard   # a window with one page per mod (needs PySide6)

Config: ~/.config/mixxx-harness/config.toml (or $MIXXX_HARNESS_CONFIG); every key optional:
    mixxx_db = "~/.mixxx/mixxxdb.sqlite"   # Linux; on Windows set it (location not verified yet)
    mixxx_cmd = "mixxx"                  # e.g. "mixxx --settings-path ~/mixxx-test"
    state_dir = "~/.local/state/mixxx-harness"   # backups/, host.log (Windows: ~/AppData/Local/mixxx-harness)
    actions_log = "<state_dir>/actions.log"
    backups_kept = 20
    live_mods = []                       # mods allowed to write their own crates while Mixxx runs

Mods switched off in the dashboard are listed in <state_dir>/disabled_mods.json (entry-point names).
"""
import contextlib
import json
import logging
import os
import shlex
import signal
import subprocess
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

from mixxx_harness import db, live, mods

log = logging.getLogger("mixxx_harness")
DEFAULT_CONFIG = "~/.config/mixxx-harness/config.toml"


@dataclass
class Config:
    mixxx_db: Path
    mixxx_cmd: list[str]
    state_dir: Path
    actions_log: Path
    backups_kept: int = 20
    live_mods: tuple[str, ...] = ()

    @property
    def backup_dir(self) -> Path:
        return self.state_dir / "backups"


def load_config(path: str | None = None) -> Config:
    path = Path(os.path.expanduser(path or os.environ.get("MIXXX_HARNESS_CONFIG", DEFAULT_CONFIG)))
    raw = tomllib.loads(path.read_text()) if path.is_file() else {}
    unknown = set(raw) - {"mixxx_db", "mixxx_cmd", "state_dir", "actions_log", "backups_kept", "live_mods"}
    if unknown:
        raise ValueError(f"{path}: unknown keys {sorted(unknown)}")
    default_state = "~/AppData/Local/mixxx-harness" if os.name == "nt" else "~/.local/state/mixxx-harness"
    state = Path(os.path.expanduser(raw.get("state_dir", default_state)))
    return Config(
        mixxx_db=Path(os.path.expanduser(raw.get("mixxx_db", "~/.mixxx/mixxxdb.sqlite"))),
        mixxx_cmd=[os.path.expanduser(a) for a in shlex.split(raw.get("mixxx_cmd", "mixxx"))],
        state_dir=state,
        actions_log=Path(os.path.expanduser(raw.get("actions_log", str(state / "actions.log")))),
        backups_kept=int(raw.get("backups_kept", 20)),
        live_mods=tuple(raw.get("live_mods", ())),
    )


def disabled(cfg: Config) -> set[str]:
    """Entry-point names of mods switched off in the dashboard. Unreadable file: none off."""
    try:
        return set(json.loads((cfg.state_dir / "disabled_mods.json").read_text()))
    except (OSError, ValueError, TypeError):
        return set()


def set_disabled(cfg: Config, name: str, off: bool) -> None:
    _save(cfg, "disabled_mods.json", disabled(cfg) - {name} | ({name} if off else set()))


def protected(cfg: Config) -> set[int]:
    """Ids of the crates you protected on the dashboard. No file: none. A damaged one raises,
    so a pass stops rather than run with protection silently off."""
    try:
        ids = json.loads((cfg.state_dir / "protected_crates.json").read_text())
    except FileNotFoundError:
        return set()
    if not (isinstance(ids, list) and all(isinstance(i, int) for i in ids)):
        raise ValueError(f"{cfg.state_dir / 'protected_crates.json'}: not a list of crate ids")
    return set(ids)


def set_protected(cfg: Config, crate_id: int, on: bool) -> None:
    _save(cfg, "protected_crates.json", protected(cfg) - {crate_id} | ({crate_id} if on else set()))


def _save(cfg: Config, name: str, values: set) -> None:
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    tmp = cfg.state_dir / (name + ".tmp")
    tmp.write_text(json.dumps(sorted(values)))
    os.replace(tmp, cfg.state_dir / name)


def notify(message: str) -> None:
    """A desktop notification: the host runs from the app menu, with no terminal."""
    if os.name == "nt":
        return  # shortcut: no notifications on Windows; the log still has it. Add a toast if it's ever launched from there.
    try:
        subprocess.run(["notify-send", "-a", "mixxx-harness", "Mixxx", message], timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass  # no notification daemon: the log still has it


def apply_mods(cfg: Config, when: str) -> None:  # when: "before" or "after" Mixxx
    """Apply every mod's plan. Never raises: Mixxx must start whatever a mod does."""
    try:
        installed, warnings = mods.load(disabled(cfg))
        planned, more = mods.run(cfg.mixxx_db, installed, cfg.backup_dir, cfg.actions_log, dry_run=False,
                                 when=when, keep=cfg.backups_kept, protected=protected(cfg))
    except Exception:
        log.exception("%s Mixxx: applying mods failed", when)
        notify("Mod changes failed; see the harness log.")
        return
    for w in warnings + more:
        log.warning("%s Mixxx: %s", when, w)
    if warnings or more:
        notify(f"{len(warnings + more)} mod(s) skipped; see the harness log.")
    for name, changes in planned.items():
        log.info("%s Mixxx: %s made %d change(s)", when, name, len(changes))


def start_live(cfg: Config):
    """Mods you allowed (live_mods) that ask for live writes get their crates now, while
    Mixxx is still closed, and a live() thread while it runs. Never raises."""
    import threading
    try:
        installed, _ = mods.load(disabled(cfg))
        live.ensure_crates(cfg.mixxx_db, installed, cfg.live_mods, cfg.actions_log)
        stop, threads = live.start(cfg.mixxx_db, installed, cfg.live_mods, lambda: disabled(cfg), lambda: protected(cfg))
        for t in threads:
            log.info("live: started %s", t.name.removeprefix("live-"))
        return stop, threads
    except Exception:
        log.exception("live mods failed to start; Mixxx starts without them")
        return threading.Event(), []


@contextlib.contextmanager
def launch_lock(path: Path):
    """Yields False if another launcher holds it. The OS drops it when the holder exits, so it's never stale."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as f:
        try:
            if os.name == "nt":
                import msvcrt  # Not yet checked on a Windows install.
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def launch(cfg: Config) -> int:
    # Held until Mixxx closes: mixxx_running() alone misses a launcher still in its "before" step.
    with launch_lock(cfg.state_dir / "launch.lock") as got:
        if not got:
            other = read_progress(cfg.state_dir / "launch.json") or {}
            log.error("another launch is already in progress (step %s)", other.get("step", "?"))
            if other.get("step") == STEPS:
                notify("Mixxx is still saving changes from your last session; open it again in a minute.")
            elif other.get("step") == 2:
                notify("Mixxx is already open or opening.")
            else:
                notify("Mixxx is already starting; give it a moment.")
            return 1
        return _launch(cfg)


def _launch(cfg: Config) -> int:
    if db.mixxx_running():
        log.error("Mixxx is already running; close it and launch again")
        notify("Mixxx is already open, so mod changes weren't applied. Close it and open it again.")
        return 1
    progress = Progress(cfg.state_dir / "launch.json")
    logging.getLogger().addHandler(progress)
    try:
        progress.step(1, "Applying mod changes before Mixxx opens")
        apply_mods(cfg, "before")  # backs up first whenever a mod may write
        progress.step(2, "Opening Mixxx")
        stop, threads = start_live(cfg)
        try:
            code = subprocess.run(cfg.mixxx_cmd).returncode
        finally:
            stop.set()
            for t in threads:
                t.join(timeout=10)
        log.info("Mixxx exited with %s", code)
        progress.step(3, "Applying mod changes after Mixxx closed")
        apply_mods(cfg, "after")
    finally:
        logging.getLogger().removeHandler(progress)
        progress.path.unlink(missing_ok=True)
    return 0


STEPS = 3


class Progress(logging.Handler):
    """The launch's current step for the dashboard, in a small JSON file. Each log line
    becomes its detail ("applied 148 of 298 changes"). Cosmetic: a failed write is ignored."""

    def __init__(self, path: Path):
        super().__init__(logging.INFO)
        self.path = path
        # sees_switches: this launcher reads the dashboard's on/off switches (v0.5.0+); older ones don't write it
        self.state = {"pid": os.getpid(), "sees_switches": True}

    def step(self, n: int, text: str) -> None:
        self.state.update(step=n, text=text, since=time.time(), detail="")
        self._write()

    def emit(self, record: logging.LogRecord) -> None:
        self.state["detail"] = record.getMessage().splitlines()[0][:200]
        self._write()

    def _write(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self.state))
            os.replace(tmp, self.path)
        except OSError:
            pass


def read_progress(path: Path) -> dict | None:
    """The running launch's progress, or None if none is running (a killed launcher's file is ignored)."""
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    # shortcut: the liveness check is Linux-only; elsewhere a killed launcher's file shows until the next launch.
    if os.name != "nt" and not Path(f"/proc/{state.get('pid')}").exists():
        return None
    return state


def cancel_launch(cfg: Config) -> bool:
    """Kill a launch stuck applying mods before Mixxx opens. Safe for the database: an
    unfinished transaction rolls back. Refused (False) once Mixxx is opening."""
    s = read_progress(cfg.state_dir / "launch.json")
    if not s or s.get("step") != 1:
        return False
    # shortcut: a launch moving to step 2 in the instant between the read and the kill is still killed (Mixxx, not yet started, then doesn't open). Needs a signal handler in the launcher to close.
    os.kill(s["pid"], signal.SIGTERM)
    return True


def plan(cfg: Config) -> int:
    installed, warnings = mods.load(disabled(cfg))
    planned, more = mods.run(cfg.mixxx_db, installed, cfg.backup_dir, cfg.actions_log, dry_run=True,
                             protected=protected(cfg))
    for w in warnings + more:
        print(w)
    if not installed:
        print("no mods installed")
    for name, changes in planned.items():
        print(f"{name}: {len(changes)} change(s)")
        for line in changes:
            print("  " + line)
    return 0
