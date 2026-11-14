"""The mod interface (cratesync's docs/restructure.md, step 3).

A mod is any object with `name`, `version`, `owns` (an Owns) and `plan(con) -> [Change]`,
published by a pip package as an entry point in the "mixxx_harness.mods" group:

    [project.entry-points."mixxx_harness.mods"]
    suggest-next = "mixxx_suggest_next:mod"

The harness gives plan() a read-only connection, checks every change against what the mod
owns, and only then writes: backup first, one transaction per mod, destructive changes
logged. Two mods may not own the same crate, field, or track hiding ("one writer per thing").
"""
import datetime
from contextlib import closing
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import Protocol

from mixxx_harness import db

GROUP = "mixxx_harness.mods"
KINDS = {"add_to_crate", "remove_from_crate", "update_metadata", "remove_track"}
DESTRUCTIVE = {"remove_from_crate", "remove_track"}


@dataclass(frozen=True)
class Owns:
    crates: frozenset[str] = frozenset()
    fields: frozenset[str] = frozenset()  # library columns it may edit (db.METADATA_FIELDS)
    tracks: bool = False  # may hide tracks from the library (remove_track)


@dataclass(frozen=True)
class Change:
    kind: str
    track_id: int
    crate: str | None = None  # add_to_crate, remove_from_crate
    fields: tuple[tuple[str, str], ...] = ()  # update_metadata, as (column, value) pairs


class Mod(Protocol):
    name: str
    version: str
    owns: Owns

    def plan(self, con) -> list[Change]: ...


class Refused(ValueError):
    pass


def load() -> list[Mod]:
    """Every installed mod, refused as a set if two of them claim the same thing."""
    mods = [ep.load() for ep in entry_points(group=GROUP)]
    check_owners(mods)
    return mods


def check_owners(mods: list[Mod]) -> None:
    seen: dict[str, str] = {}
    for m in mods:
        claims = [f"the name {m.name!r}"] + [f"crate {c!r}" for c in m.owns.crates] + \
                 [f"field {f!r}" for f in m.owns.fields] + (["track hiding"] if m.owns.tracks else [])
        for claim in claims:
            if claim in seen:
                raise Refused(f"{m.name} and {seen[claim]} both claim {claim}")
            seen[claim] = m.name
        bad = m.owns.fields - db.METADATA_FIELDS
        if bad:
            raise Refused(f"{m.name} claims fields that aren't editable: {sorted(bad)}")


def check(mod: Mod, changes: list[Change]) -> None:
    for ch in changes:
        if ch.kind not in KINDS:
            raise Refused(f"{mod.name}: unknown change {ch.kind!r}")
        if ch.kind in ("add_to_crate", "remove_from_crate") and ch.crate not in mod.owns.crates:
            raise Refused(f"{mod.name}: crate {ch.crate!r} isn't one it owns")
        if ch.kind == "update_metadata" and not {k for k, _ in ch.fields} <= mod.owns.fields:
            raise Refused(f"{mod.name}: fields {sorted(k for k, _ in ch.fields)} aren't all its own")
        if ch.kind == "remove_track" and not mod.owns.tracks:
            raise Refused(f"{mod.name}: doesn't own track hiding")


def describe(ch: Change) -> str:
    what = {"add_to_crate": f"add to crate {ch.crate!r}", "remove_from_crate": f"remove from crate {ch.crate!r}",
            "update_metadata": f"set {dict(ch.fields)}", "remove_track": "hide from the library"}[ch.kind]
    return f"track {ch.track_id}: {what}"


def run(db_path: str | Path, mods: list[Mod], backup_dir: str | Path, actions_log: str | Path,
        dry_run: bool = True) -> dict[str, list[Change]]:
    """Plan every mod, refuse the lot if any change is outside its mod's claim, then (unless
    dry_run) back up and apply, one transaction per mod. Returns {mod name: changes}."""
    check_owners(mods)
    with closing(db.connect(db_path)) as con:
        planned = {m.name: list(m.plan(con)) for m in mods}
    for m in mods:
        check(m, planned[m.name])
    if dry_run or not any(planned.values()):
        return planned
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    db.backup(db_path, Path(backup_dir) / f"mixxxdb-{stamp}-before-mods.sqlite")
    with closing(db.connect(db_path, write=True)) as con:
        for m in mods:
            with db.write(con):  # all or nothing per mod; a later mod's failure keeps earlier ones
                for ch in planned[m.name]:
                    _apply(con, ch)
            with open(actions_log, "a", encoding="utf-8") as log:
                for ch in planned[m.name]:
                    if ch.kind in DESTRUCTIVE:
                        log.write(f"{datetime.datetime.now().isoformat(timespec='seconds')} {m.name}: {describe(ch)}\n")
    return planned


def _apply(con, ch: Change) -> None:
    if ch.kind == "add_to_crate":
        db.add_to_crate(con, ch.crate, ch.track_id)
    elif ch.kind == "remove_from_crate":
        db.remove_from_crate(con, ch.crate, ch.track_id)
    elif ch.kind == "update_metadata":
        db.update_metadata(con, ch.track_id, dict(ch.fields))
    else:
        db.remove_track(con, ch.track_id)
