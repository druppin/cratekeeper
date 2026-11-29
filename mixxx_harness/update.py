"""Updating the harness the menu runs: a uv project named "mixxx-harness-env" whose
pyproject.toml pins the harness to a release tag (see the dashboard's Harness tab).

Install swaps the tag and runs `uv sync`; the previous pyproject.toml and uv.lock are kept
as *.previous, put back automatically if the sync fails, and by rollback() on request.
Refused while Mixxx or a launch runs: they're using these files.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

from mixxx_harness import db, host

LATEST = "https://api.github.com/repos/druppin/mixxx-harness/releases/latest"
FILES = ("pyproject.toml", "uv.lock")
TAG = re.compile(r'(mixxx-harness@|tag = ")(v\d+(?:\.\d+)*)')


class Busy(RuntimeError):
    pass


def env_dir() -> Path | None:
    """The menu's harness environment, if that's what this Python runs from; else None (a dev checkout).
    $MIXXX_HARNESS_ENV names another one instead: a dev dashboard testing updates on a staging copy."""
    project = Path(os.path.expanduser(os.environ["MIXXX_HARNESS_ENV"])) if os.environ.get("MIXXX_HARNESS_ENV") \
        else Path(sys.prefix).parent
    try:
        text = (project / "pyproject.toml").read_text()
    except OSError:
        return None
    return project if re.search(r'^name = "mixxx-harness-env"', text, re.M) else None


def current_tag(env: Path) -> str | None:
    m = TAG.search((env / "pyproject.toml").read_text())
    return m.group(2) if m else None


def newer(tag: str, than: str) -> bool:
    return tuple(map(int, tag[1:].split("."))) > tuple(map(int, than[1:].split(".")))


def latest() -> dict:
    """The newest GitHub release: {"tag", "name", "notes" (Markdown), "url"}. Raises on no network."""
    req = urllib.request.Request(LATEST, headers={"Accept": "application/vnd.github+json",
                                                  "User-Agent": "mixxx-harness"})
    with urllib.request.urlopen(req, timeout=15) as r:
        rel = json.load(r)
    return {"tag": rel["tag_name"], "name": rel.get("name") or rel["tag_name"],
            "notes": rel.get("body") or "", "url": rel["html_url"]}


def _uv() -> str:
    return os.environ.get("UV") or shutil.which("uv") or os.path.expanduser("~/.local/bin/uv")  # uv run sets UV


def _check_idle(cfg) -> None:
    if db.mixxx_running() or host.read_progress(cfg.state_dir / "launch.json"):
        raise Busy("Mixxx or a launch is running; close Mixxx first")


def _sync(env: Path) -> subprocess.CompletedProcess:
    return subprocess.run([_uv(), "sync", "--project", str(env)], capture_output=True, text=True, timeout=600)


def install(cfg, env: Path, tag: str) -> str:
    """Pin `tag` and sync. On failure the old files come back and the error is raised."""
    if not re.fullmatch(r"v\d+(?:\.\d+)*", tag):  # it came from the network
        raise ValueError(f"not a release tag: {tag!r}")
    _check_idle(cfg)
    for f in FILES:
        if (env / f).exists():
            shutil.copy2(env / f, env / f"{f}.previous")
    py = env / "pyproject.toml"
    py.write_text(TAG.sub(lambda m: m.group(1) + tag, py.read_text()))
    done = _sync(env)
    if done.returncode != 0:
        _restore(env)
        _sync(env)
        raise RuntimeError(f"uv sync failed, so {current_tag(env)} is still installed:\n{done.stderr[-2000:]}")
    return done.stderr


def can_roll_back(env: Path) -> str | None:
    """The tag rollback() would go back to, or None."""
    m = TAG.search((env / "pyproject.toml.previous").read_text()) if (env / "pyproject.toml.previous").exists() else None
    return m.group(2) if m else None


def rollback(cfg, env: Path) -> str:
    _check_idle(cfg)
    _restore(env)
    done = _sync(env)
    if done.returncode != 0:
        raise RuntimeError(f"uv sync failed after rolling back:\n{done.stderr[-2000:]}")
    return done.stderr


def _restore(env: Path) -> None:
    for f in FILES:
        if (env / f"{f}.previous").exists():
            os.replace(env / f"{f}.previous", env / f)
