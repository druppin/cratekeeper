"""Updating the Cratekeeper the menu runs, and the mods in it: a uv project named "cratekeeper-env"
whose pyproject.toml pins Cratekeeper, and any mod installed from GitHub, to a release tag
(`name = { git = "https://github.com/owner/repo", tag = "v1.2.0" }` in [tool.uv.sources]).
Mods installed from a local path aren't checked: they run whatever is checked out there.

Install swaps the tags and runs `uv sync` once; the previous pyproject.toml and uv.lock are kept
as *.previous, put back automatically if the sync fails, and by rollback() on request.
Refused while Mixxx or a launch runs: they're using these files.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.request
from pathlib import Path

from cratekeeper import db, host

PACKAGE = "cratekeeper"
FILES = ("pyproject.toml", "uv.lock")
VERSION = r"v\d+(?:\.\d+)*"


class Busy(RuntimeError):
    pass


def env_dir() -> Path | None:
    """The menu's Cratekeeper environment, if that's what this Python runs from; else None (a dev checkout).
    $CRATEKEEPER_ENV names another one instead: a dev dashboard testing updates on a staging copy."""
    named = os.environ.get("CRATEKEEPER_ENV") or os.environ.get("MIXXX_HARNESS_ENV")  # the old name too
    project = Path(os.path.expanduser(named)) if named else Path(sys.prefix).parent
    try:
        text = (project / "pyproject.toml").read_text()
    except OSError:
        return None
    return project if re.search(r'^name = "(cratekeeper|mixxx-harness)-env"', text, re.M) else None


def _tag_re(package: str) -> re.Pattern:
    """Where `package`'s tag sits: its [tool.uv.sources] line, and a `pkg @ git+...@tag` pin (the override)."""
    p = re.escape(package)
    return re.compile(rf'(^{p}\s*=\s*\{{[^}}\n]*\btag\s*=\s*"|"{p} @ git\+[^"@]+@)({VERSION})', re.M)


def _tag(text: str, package: str) -> str | None:
    m = _tag_re(package).search(text)
    return m.group(2) if m else None


def pinned(env: Path) -> dict[str, str]:
    """Each package the environment pins to a GitHub tag, {name: "owner/repo"}, Cratekeeper first."""
    sources = tomllib.loads((env / "pyproject.toml").read_text()).get("tool", {}).get("uv", {}).get("sources", {})
    out = {}
    for name, s in sources.items():
        m = re.fullmatch(r"https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?", s.get("git", "")) \
            if isinstance(s, dict) and "tag" in s else None
        if m:
            out[name] = m.group(1)
    return dict(sorted(out.items(), key=lambda kv: kv[0] != PACKAGE))


def current_tag(env: Path, package: str = PACKAGE) -> str | None:
    return _tag((env / "pyproject.toml").read_text(), package)


def newer(tag: str, than: str) -> bool:
    return tuple(map(int, tag[1:].split("."))) > tuple(map(int, than[1:].split(".")))


def latest(repo: str = "druppin/cratekeeper") -> dict:
    """A repo's newest GitHub release: {"tag", "name", "notes" (Markdown), "url"}. Raises on no network."""
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "cratekeeper"})
    with urllib.request.urlopen(req, timeout=15) as r:
        rel = json.load(r)
    return {"tag": rel["tag_name"], "name": rel.get("name") or rel["tag_name"],
            "notes": rel.get("body") or "", "url": rel["html_url"]}


def check(env: Path) -> tuple[dict, dict]:
    """({package: newer release}, {package: why it couldn't be checked}) over everything pinned."""
    found, failed = {}, {}
    for package, repo in pinned(env).items():
        try:
            rel, now = latest(repo), current_tag(env, package)
            if re.fullmatch(VERSION, rel["tag"]) and now and newer(rel["tag"], now):
                found[package] = rel
        except Exception as e:  # no releases yet (404), no network: say so, check the rest
            failed[package] = str(e)
    return found, failed


def _uv() -> str:
    return os.environ.get("UV") or shutil.which("uv") or os.path.expanduser("~/.local/bin/uv")  # uv run sets UV


def _check_idle(cfg) -> None:
    if db.mixxx_running() or host.read_progress(cfg.state_dir / "launch.json"):
        raise Busy("Mixxx or a launch is running; close Mixxx first")


def _sync(env: Path) -> subprocess.CompletedProcess:
    return subprocess.run([_uv(), "sync", "--project", str(env)], capture_output=True, text=True, timeout=600)


def install(cfg, env: Path, tags: dict[str, str]) -> str:
    """Pin each {package: tag} and sync once. On failure the old files come back and the error is raised."""
    for tag in tags.values():
        if not re.fullmatch(VERSION, tag):  # it came from the network
            raise ValueError(f"not a release tag: {tag!r}")
    _check_idle(cfg)
    for f in FILES:
        if (env / f).exists():
            shutil.copy2(env / f, env / f"{f}.previous")
    py = env / "pyproject.toml"
    text = py.read_text()
    for package, tag in tags.items():
        text = _tag_re(package).sub(lambda m: m.group(1) + tag, text)
    py.write_text(text)
    done = _sync(env)
    if done.returncode != 0:
        _restore(env)
        _sync(env)
        raise RuntimeError(f"uv sync failed, so nothing changed:\n{done.stderr[-2000:]}")
    return done.stderr


def can_roll_back(env: Path) -> str | None:
    """What rollback() would go back to, like "cratekeeper v0.5.0, cue-guess v0.1.0", or None."""
    prev = env / "pyproject.toml.previous"
    if not prev.exists():
        return None
    old, now = prev.read_text(), (env / "pyproject.toml").read_text()
    back = [f"{p} {t}" for p in pinned(env) if (t := _tag(old, p)) and t != _tag(now, p)]
    return ", ".join(back) or None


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
