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
    project = Path(os.path.expanduser(os.environ["CRATEKEEPER_ENV"])) if os.environ.get("CRATEKEEPER_ENV") \
        else Path(sys.prefix).parent
    try:
        text = (project / "pyproject.toml").read_text()
    except OSError:
        return None
    return project if re.search(r'^name = "cratekeeper-env"', text, re.M) else None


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


def _change(cfg, env: Path, cmd: list[str]) -> str:
    """Run a uv command that edits and syncs the env, keeping the old files for rollback(); put back on failure."""
    _check_idle(cfg)
    kept = {f: (env / f"{f}.previous").read_bytes() for f in FILES if (env / f"{f}.previous").exists()}
    for f in FILES:
        if (env / f).exists():
            shutil.copy2(env / f, env / f"{f}.previous")
    done = subprocess.run([_uv(), *cmd, "--project", str(env)], capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        _restore(env)
        _sync(env)
        raise RuntimeError(f"uv {cmd[0]} failed, so nothing changed:\n{done.stderr[-2000:]}")
    if (env / "pyproject.toml").read_bytes() == (env / "pyproject.toml.previous").read_bytes():
        for f, b in kept.items():  # nothing changed: keep what rollback() went back to before
            (env / f"{f}.previous").write_bytes(b)
        raise RuntimeError("already installed at its newest release; nothing changed")
    return done.stderr


def add(cfg, env: Path, repo: str) -> str:
    """Install the mod on GitHub at "owner/repo", pinned to its newest release like the rest."""
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise ValueError(f"not owner/repo: {repo!r}")
    tag = latest(repo)["tag"]
    if not re.fullmatch(VERSION, tag):  # it came from the network
        raise ValueError(f"{repo}'s newest release isn't a vX.Y.Z tag: {tag!r}")
    return _change(cfg, env, ["add", f"git+https://github.com/{repo}", "--tag", tag])


def remove(cfg, env: Path, package: str) -> str:
    if package == PACKAGE:
        raise ValueError("that's Cratekeeper itself, not a mod")
    return _change(cfg, env, ["remove", package])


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
    sources = lambda text: set(tomllib.loads(text).get("tool", {}).get("uv", {}).get("sources", {}))
    return ", ".join(back) or ("the mods before the last add or remove" if sources(old) != sources(now) else None)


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
