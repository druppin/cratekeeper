"""Rehearse the dashboard's update on a throwaway copy of the menu's environment.

    uv run python scripts/try_update.py [ENV] [--library DB] [--keep]

Copies ENV's pyproject.toml and uv.lock (default ~/.local/share/cratekeeper-env) to a temp
folder, then, as the dashboard would: Check for updates, Install, Roll back. After each step it
checks the Cratekeeper version in the copy, that every mod still imports, and that `plan` (a dry
run) works against a copy of DB (default: the dev library, never ~/.mixxx). ENV itself and the
library are never written. Mixxx must be closed (the updater refuses otherwise).
"""
import argparse
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from cratekeeper import host, update

# cratesync is imported but not planned: its plan may talk to your server.
NOT_PLANNED = ["cratesync"]
IMPORT_ALL = ("from importlib.metadata import entry_points, version\n"
              "[ep.load() for ep in entry_points(group='cratekeeper.mods')]\n"
              "print(version('cratekeeper'))")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("env", nargs="?", default="~/.local/share/cratekeeper-env")
    ap.add_argument("--library", default="~/mixxx-dev/mixxxdb.sqlite")
    ap.add_argument("--keep", action="store_true", help="leave the temp folder for a look")
    a = ap.parse_args()
    env, library = Path(a.env).expanduser(), Path(a.library).expanduser()
    if library.resolve() == Path("~/.mixxx/mixxxdb.sqlite").expanduser().resolve():
        sys.exit("refusing the real library: pass a copy")
    tmp = Path(tempfile.mkdtemp(prefix="try-update-"))
    stage, state = tmp / "env", tmp / "state"
    stage.mkdir(), state.mkdir()
    for f in update.FILES:
        shutil.copy2(env / f, stage / f)
    with sqlite3.connect(f"file:{library}?mode=ro", uri=True) as src, sqlite3.connect(tmp / "mixxxdb.sqlite") as dst:
        src.backup(dst)
    (state / "disabled_mods.json").write_text(str(NOT_PLANNED).replace("'", '"'))
    config = tmp / "config.toml"
    config.write_text(f'mixxx_db = "{tmp / "mixxxdb.sqlite"}"\nstate_dir = "{state}"\n')
    cfg = host.load_config(str(config))
    failures = []

    def step(label: str, want: str | None) -> None:
        # -I and cwd: run from the Cratekeeper repo, Python would import the dev checkout instead.
        run = lambda *args: subprocess.run([stage / ".venv/bin/python", "-I", *args], capture_output=True, text=True,
                                           cwd=tmp, env={**os.environ, "CRATEKEEPER_CONFIG": str(config)})
        imp, plan = run("-c", IMPORT_ALL), run("-m", "cratekeeper", "plan")
        got = imp.stdout.strip().splitlines()[-1] if imp.returncode == 0 else None
        print(f"\n== {label}: Cratekeeper {got or '?'}")
        print("\n".join(l for l in plan.stdout.splitlines() if not l.startswith("  ")) or "(plan printed nothing)")
        bad = [f"{label}: {why}" for why, ok in (
            (f"mods failed to import:\n{imp.stderr[-1500:]}", imp.returncode == 0),
            (f"Cratekeeper is {got}, wanted {want}", want is None or got == want.lstrip("v")),
            (f"plan failed:\n{plan.stderr[-1500:]}", plan.returncode == 0),
            ("a mod was skipped (see above)", "skipped" not in plan.stdout)) if not ok]
        for b in bad:
            print("FAIL", b)
        failures.extend(bad)

    try:
        print(f"copy of {env} in {stage}; syncing it (the first time can take a minute)")
        if (sync := update._sync(stage)).returncode != 0:
            sys.exit(f"uv sync of the copy failed before any update:\n{sync.stderr[-2000:]}")
        before = update.current_tag(stage)
        step("before", before)
        found, failed = update.check(stage)
        for p, why in failed.items():
            print(f"couldn't check {p}: {why}")
        if not found:
            print(f"\nnothing newer than {before}: nothing to install")
            return 1 if failures else 0
        print("\nupdates: " + ", ".join(f"{p} {r['tag']}" for p, r in found.items()))
        update.install(cfg, stage, {p: r["tag"] for p, r in found.items()})
        step("after install", found.get(update.PACKAGE, {}).get("tag", before))
        print(f"roll back offers: {update.can_roll_back(stage)}")
        update.rollback(cfg, stage)
        step("after roll back", before)
    finally:
        if a.keep:
            print(f"\nleft in {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    print("\n" + ("\n".join(["FAILED:"] + failures) if failures else "all good: install and roll back both work"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
