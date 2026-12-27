"""The host: start Mixxx through this, and every
installed mod's changes are applied before Mixxx opens and again after it closes.

    python -m cratekeeper launch      # back up, apply, start Mixxx, apply again on close
    python -m cratekeeper plan        # dry run: print what each mod would change
    python -m cratekeeper dashboard   # a window with one page per mod (needs PySide6)
    python -m cratekeeper add owner/repo      # install a mod's newest GitHub release into the menu's env
    python -m cratekeeper remove package-name # uninstall one (both refused while Mixxx runs)

Config: ~/.config/cratekeeper/config.toml (or $CRATEKEEPER_CONFIG); every key optional:
    mixxx_db = "~/.mixxx/mixxxdb.sqlite"   # Linux; macOS: see MAC_DBS; on Windows set it (not verified yet)
    mixxx_cmd = "mixxx"                  # e.g. "mixxx --settings-path ~/mixxx-test"; macOS: "open -W -a Mixxx"
    state_dir = "~/.local/state/cratekeeper"   # backups/, host.log (Windows: ~/AppData/Local/cratekeeper)
    actions_log = "<state_dir>/actions.log"
    backups_kept = 20
    live_mods = []                       # mods allowed to write their own crates while Mixxx runs

Mods switched off in the dashboard are listed in <state_dir>/disabled_mods.json (entry-point names).
Protection levels set there are in <state_dir>/protection.json; the mode (performance or maintenance) in mode.json; hidden crates and playlists in hidden.json; performance-only ones in performance_only.json (out of the library only while Mixxx can see it, in performance mode); the last snapshot of crates and
playlists in lists.json; deletions waiting on you in deleted.json (lists.py).
"""
import contextlib
import json
import logging
import os
import shlex
import signal
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

from contextlib import closing

from cratekeeper import db, lists, live, mods

log = logging.getLogger("cratekeeper")
DEFAULT_CONFIG = "~/.config/cratekeeper/config.toml"
# Mixxx 2.5 on macOS (src/util/sandbox.cpp): a signed build is sandboxed into its container,
# an unsigned one isn't. Source-read, not yet seen on a Mac.
MAC_DBS = ("~/Library/Containers/org.mixxx.mixxx/Data/Library/Application Support/Mixxx/mixxxdb.sqlite",
           "~/Library/Application Support/Mixxx/mixxxdb.sqlite")


def default_db() -> str:
    if sys.platform != "darwin":
        return "~/.mixxx/mixxxdb.sqlite"
    return next((p for p in MAC_DBS if Path(os.path.expanduser(p)).is_file()), MAC_DBS[0])


def default_cmd() -> str:
    # Mixxx.app isn't on PATH; -W makes open wait until Mixxx quits, so mods run after it closes.
    return "open -W -a Mixxx" if sys.platform == "darwin" else "mixxx"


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
    path = Path(os.path.expanduser(path or os.environ.get("CRATEKEEPER_CONFIG", DEFAULT_CONFIG)))
    raw = tomllib.loads(path.read_text()) if path.is_file() else {}
    unknown = set(raw) - {"mixxx_db", "mixxx_cmd", "state_dir", "actions_log", "backups_kept", "live_mods"}
    if unknown:
        raise ValueError(f"{path}: unknown keys {sorted(unknown)}")
    default_state = "~/AppData/Local/cratekeeper" if os.name == "nt" else "~/.local/state/cratekeeper"
    state = Path(os.path.expanduser(raw.get("state_dir", default_state)))
    return Config(
        mixxx_db=Path(os.path.expanduser(raw.get("mixxx_db", default_db()))),
        mixxx_cmd=[os.path.expanduser(a) for a in shlex.split(raw.get("mixxx_cmd", default_cmd()))],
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
    lists.write_json(cfg.state_dir / "disabled_mods.json", sorted(disabled(cfg) - {name} | ({name} if off else set())))


def protection(cfg: Config) -> dict[str, dict[int, dict]]:
    """{"crates": {id: entry}, "playlists": {id: entry}}, entry = {"level": ..., "tracks": [...] if
    pinned}, as set on the dashboard (lists.LEVELS). No file: nothing protected. A damaged one
    raises, so a pass stops rather than run with protection silently off."""
    path = cfg.state_dir / "protection.json"
    raw = lists.read_json(path, {})
    try:
        out = {kind: {int(i): e for i, e in raw.get(kind, {}).items()} for kind in ("crates", "playlists")}
        ok = all(e["level"] in lists.LEVELS and (e["level"] != "pin" or isinstance(e["tracks"], list))
                 for entries in out.values() for e in entries.values())
    except (AttributeError, KeyError, TypeError, ValueError):
        ok = False
    if not ok:
        raise ValueError(f"{path}: damaged; fix or delete it (that clears every protection level)")
    return out


def set_protection(cfg: Config, kind: str, item_id: int, level: str, tracks: list | None = None,
                   created: str | None = None) -> None:
    """kind "crates" or "playlists"; "pin" needs the track list to keep (lists.crate_tracks/playlist_tracks);
    a playlist needs its date_created, since playlist ids are reused (lists.py)."""
    if level not in (lists.LEVELS if kind == "crates" else lists.PLAYLIST_LEVELS):
        raise ValueError(f"{kind}: no level {level!r}")
    if (level == "pin") != (tracks is not None):
        raise ValueError("pin, and only pin, keeps a track list")
    p = protection(cfg)
    p[kind].pop(item_id, None)
    if level != "off":
        if kind == "playlists" and not created:
            raise ValueError("a playlist's protection needs its date_created")
        p[kind][item_id] = {"level": level, **({"tracks": tracks} if tracks is not None else {}),
                            **({"date_created": created} if kind == "playlists" else {})}
    lists.write_json(cfg.state_dir / "protection.json", {k: {str(i): e for i, e in v.items()} for k, v in p.items()})


def protected(cfg: Config) -> dict[int, str]:
    """{crate id: level} for every crate with one: what mods and live writes are checked against."""
    return {i: e["level"] for i, e in protection(cfg)["crates"].items()}


def guard_lists(cfg: Config, when: str) -> None:
    """Before a mod pass (Mixxx closed): put back deleted crates and playlists at level restore or
    above, and pinned ones' track lists; note other deletions for the dashboard. Never raises."""
    try:
        prot = protection(cfg)
        last = lists.read_json(cfg.state_dir / "lists.json", None)
        with closing(db.connect(cfg.mixxx_db)) as con:
            now = lists.snapshot(con)
            missing = lists.gone(last, now) if last else []
            def level(kind, i, data):  # the entry counts only for the very item it was set on
                e = prot[kind].get(i)
                return e["level"] if e and lists.same(kind, e, data) else None
            auto = [g for g in missing if lists.at_least(level(g[0] + "s", g[1], g[2]), "restore")]
            restored = {(g[0] + "s", g[1]) for g in auto}
            pins = [(kind, i, e["tracks"]) for kind in ("crates", "playlists") for i, e in prot[kind].items()
                    if e["level"] == "pin" and ((kind, i) in restored or (
                        lists.same(kind, e, now[kind].get(str(i))) and _pin_differs(con, kind, i, e["tracks"])))]
        manual = [g for g in missing if g not in auto]
        if manual:
            lists.remember_deleted(cfg.state_dir / "deleted.json", manual)
            for kind, i, data in manual:
                log.info("%s Mixxx: %s %r (id %s) was deleted; it's on the dashboard to restore", when, kind, data["name"], i)
        if auto or pins:
            db.backup_kept(cfg.mixxx_db, cfg.backup_dir, f"{when}-restore", cfg.backups_kept)
            lines = _restore(cfg, auto, pins, prot)
            for line in lines:
                mods.log_action(cfg.actions_log, "cratekeeper", line)
                log.info("%s Mixxx: %s", when, line)
            notify(f"Put back {len(lines)} protected crate(s) or playlist(s); see the Cratekeeper log.")
    except Exception:
        log.exception("%s Mixxx: checking crates and playlists failed", when)
        notify("Checking protected crates and playlists failed; see the Cratekeeper log.")


def _pin_differs(con, kind: str, i: int, tracks: list) -> bool:
    known = lists._known(con, (t if kind == "crates" else t[0] for t in tracks))
    if kind == "crates":
        return set(tracks) & known != set(lists.crate_tracks(con, i))
    return [r[:2] for r in tracks if r[0] in known] != [r[:2] for r in lists.playlist_tracks(con, i)]


def _follow(cfg: Config, kind: str, old: int, new: int, data: dict) -> None:
    """A playlist back at a new id (Mixxx gave its id away meanwhile): log it, so a mod that made
    it still owns it (mods.playlist_records). Crate ids never change."""
    if kind.startswith("playlist") and new != old:
        mods.log_action(cfg.actions_log, "cratekeeper",
                        mods.playlist_line("move", data["name"], new, data["date_created"], f", was {old}"))


def _restore(cfg: Config, auto: list, pins: list, prot: dict) -> list[str]:
    """One transaction: put back `auto`, then re-pin `pins`. Returns what to log."""
    lines, moved = [], []
    with closing(db.connect(cfg.mixxx_db, write=True)) as con, db.write(con):
        for kind, old, data in auto:
            new, name, n = (lists.restore_crate if kind == "crate" else lists.restore_playlist)(con, old, data)
            lines.append(f"restore {kind} {name!r} (id {new}{'' if new == old else f', was {old}'}, {n} tracks)")
            if new != old:
                moved.append((kind + "s", old, new, data))
        for kind, i, tracks in pins:
            i = next((new for k, old, new, _ in moved if (k, old) == (kind, i)), i)
            back, out = (lists.pin_crate if kind == "crates" else lists.pin_playlist)(con, i, tracks)
            if back or out:
                lines.append(f"pin {kind[:-1]} id {i}: put back {back} track(s), took out {out}")
    for kind, old, new, data in moved:  # after the commit; protection follows the item to its new id
        _follow(cfg, kind, old, new, data)
        e = prot[kind].pop(old)
        set_protection(cfg, kind, old, "off")
        set_protection(cfg, kind, new, e["level"], e.get("tracks"), e.get("date_created"))
    return lines


MODES = ("performance", "maintenance")


def mode(cfg: Config) -> str:
    """performance: what you hid and what mods ask to hide are out of Mixxx; maintenance: Mixxx
    sees everything. Set on the dashboard; takes effect at the next pass. Unreadable: performance."""
    try:
        m = lists.read_json(cfg.state_dir / "mode.json", "performance")
    except ValueError:
        m = None
    return m if m in MODES else "performance"


def set_mode(cfg: Config, m: str) -> None:
    if m not in MODES:
        raise ValueError(f"no mode {m!r}")
    lists.write_json(cfg.state_dir / "mode.json", m)


# Per kind: the hidden.json keys for parked items and ones back for this pass, and how to park and restore one.
_HIDING = {"crates": ("parked", "visiting", lists.park_crate, lists.restore_crate),
           "playlists": ("playlists_parked", "playlists_visiting", lists.park_playlist, lists.restore_playlist)}


def hidden(cfg: Config) -> dict:
    """{"want": {crate ids you hid}, "parked": {id: what restore_crate() needs}, "visiting": {ids},
    "playlists_parked", "playlists_visiting": the same for playlists (only mods hide those),
    "by_mods": {"crates"|"playlists": {id: mod}} what mods asked to hide at the last pass}.
    Hidden from Mixxx only, in performance mode: each pass (Mixxx closed) puts hidden ones back
    for the mods (unpark_hidden, "visiting"), then parks them again before Mixxx can see them
    (park_hidden). A damaged file raises: parked crates and playlists live in it."""
    path = cfg.state_dir / "hidden.json"
    raw = lists.read_json(path, {})
    try:
        return {"want": {int(i) for i in raw.get("want", [])},
                **{k: {int(i): d for i, d in raw.get(k, {}).items()} for k in ("parked", "playlists_parked")},
                **{k: {int(i) for i in raw.get(k, [])} for k in ("visiting", "playlists_visiting")},
                "by_mods": {k: {int(i): n for i, n in raw.get("by_mods", {}).get(k, {}).items()}
                            for k in ("crates", "playlists")}}
    except (TypeError, ValueError, AttributeError):
        raise ValueError(f"{path}: damaged. Hidden crates are kept in it: don't delete it; see the backups") from None


def _save_hidden(cfg: Config, h: dict) -> None:
    lists.write_json(cfg.state_dir / "hidden.json", {
        "want": sorted(h["want"]), "visiting": sorted(h["visiting"]), "playlists_visiting": sorted(h["playlists_visiting"]),
        **{k: {str(i): d for i, d in h[k].items()} for k in ("parked", "playlists_parked")},
        "by_mods": {k: {str(i): n for i, n in v.items()} for k, v in h["by_mods"].items()}})


def set_hidden(cfg: Config, ids, on: bool) -> None:
    """Hide or show crates (dashboard). Takes effect at the next pass: when Mixxx next opens or closes."""
    h = hidden(cfg)
    h["want"] = h["want"] | set(ids) if on else h["want"] - set(ids)
    _save_hidden(cfg, h)


def hidden_tracks(cfg: Config, con) -> set[int]:
    """Tracks in crates you hid, parked or not: no mod may add them to a crate. None in maintenance mode."""
    if mode(cfg) != "performance":
        return set()
    h = hidden(cfg)
    out = {t for i, d in h["parked"].items() if i in h["want"] for t in d["tracks"]}
    for cid in h["want"] - set(h["parked"]):
        out |= set(lists.crate_tracks(con, cid))
    return out


def mod_hidden(cfg: Config) -> mods.Hidden:
    with closing(db.connect(cfg.mixxx_db)) as con:
        return mods.Hidden(frozenset(hidden_tracks(cfg, con)))


def _present(con) -> dict:
    """{"crates"|"playlists": {id: {"name", "count", "date_created"}}}: crates, and your playlists (hidden = 0)."""
    return {"crates": {i: {"name": n, "count": c} for i, n, _, c in db.crates(con)},
            "playlists": {r[0]: {"name": r[1], "count": r[2], "date_created": r[3]} for r in con.execute(
                "SELECT p.id, p.name, (SELECT count(*) FROM PlaylistTracks t WHERE t.playlist_id = p.id), "
                "p.date_created FROM Playlists p WHERE p.hidden = 0")}}


def _ask_mods(cfg: Config, con, present: dict, method: str, keep) -> dict:
    """{"crates"|"playlists": {id: mod}}: what each mod's optional `method`(con) -> (crate names,
    playlist names) names, of what's `present`, where keep(mod, kind, name). A mod whose call
    fails is left out, with a log line."""
    installed, _ = mods.load(disabled(cfg))
    out = {"crates": {}, "playlists": {}}
    for m in installed:
        if not hasattr(m, method):
            continue
        try:
            crates, playlists = getattr(m, method)(con)
            asked = {"crates": set(crates), "playlists": set(playlists)}
        except Exception:
            log.exception("%s: %s() failed; nothing of it counted", m.name, method)
            continue
        for kind, names in asked.items():
            for i, item in present[kind].items():
                if item["name"] in names and keep(m, kind, item["name"]):
                    out[kind].setdefault(i, m.name)
    return out


def mod_hides(cfg: Config, con, present: dict) -> dict:
    """What mods' performance_hide() asks to hide, of what each owns (mods.owns_list). A live mod's
    own crates are never hidden (it writes them while Mixxx runs)."""
    live_crates = {c for m in mods.load(disabled(cfg))[0] if live.allowed(m, cfg.live_mods) for c in m.owns.crates}
    return _ask_mods(cfg, con, present, "performance_hide",
                     lambda m, k, n: mods.owns_list(m.owns, k, n) and (k != "crates" or n not in live_crates))


def performance_only(cfg: Config) -> dict:
    """{"crates"|"playlists": {id: mod}}: crates and playlists for playing only, which must never
    leave this computer: exports leave them out, in either mode. What mods' performance_only(con)
    named, of what they own, at the last pass or launch (<state_dir>/performance_only.json). Read
    it while Mixxx runs too. No file: none. A damaged one raises, so an export stops rather than
    take them along."""
    path = cfg.state_dir / "performance_only.json"
    raw = lists.read_json(path, {})
    try:
        return {k: {int(i): str(n) for i, n in raw.get(k, {}).items()} for k in ("crates", "playlists")}
    except (AttributeError, TypeError, ValueError):
        raise ValueError(f"{path}: damaged; it's written again at the next launch") from None


def note_performance_only(cfg: Config) -> None:
    """Record what performance_only() returns, from what's in the library now. Never raises."""
    try:
        with closing(db.connect(cfg.mixxx_db)) as con:
            got = _ask_mods(cfg, con, _present(con), "performance_only", lambda m, k, n: mods.owns_list(m.owns, k, n))
        lists.write_json(cfg.state_dir / "performance_only.json",
                         {k: {str(i): n for i, n in v.items()} for k, v in got.items()})
    except Exception:
        log.exception("noting performance-only crates and playlists failed")
        notify("Noting performance-only crates failed; see the Cratekeeper log.")


def unpark_hidden(cfg: Config, when: str) -> None:
    """Start of a pass (Mixxx closed): put every parked crate and playlist back, so mods see and
    edit them as usual. They're "visiting": park_hidden() takes out the ones still hidden and
    logs the rest as shown again. Backs up first. Never raises."""
    try:
        h = hidden(cfg)
        with closing(db.connect(cfg.mixxx_db)) as con:
            present = _present(con)
        for kind, (pk, *_) in _HIDING.items():  # a crash after putting it back: it's back
            for i in [i for i, d in h[pk].items() if lists.same(kind, d, present[kind].get(i))]:
                del h[pk][i]
                h[_HIDING[kind][1]].add(i)
        if not (h["parked"] or h["playlists_parked"]):
            _save_hidden(cfg, h)
            return
        db.backup_kept(cfg.mixxx_db, cfg.backup_dir, f"{when}-hidden", cfg.backups_kept)
        moved = []
        with closing(db.connect(cfg.mixxx_db, write=True)) as con, db.write(con):
            for kind, (pk, vk, _, restore) in _HIDING.items():
                for i, data in sorted(h[pk].items()):
                    new = restore(con, i, data)[0]
                    h[vk].add(new)
                    if new != i:  # a playlist whose id Mixxx gave to a new one meanwhile
                        moved.append((kind, i, new, data))
                h[pk] = {}
        _save_hidden(cfg, h)
        for kind, old, new, data in moved:
            _follow(cfg, kind, old, new, data)
        prot = protection(cfg)
        for kind, old, new, data in moved:  # protection follows it to its new id
            e = prot[kind].get(old)
            if e and lists.same(kind, e, data):
                set_protection(cfg, kind, old, "off")
                set_protection(cfg, kind, new, e["level"], e.get("tracks"), e.get("date_created"))
    except Exception:
        log.exception("%s Mixxx: putting hidden crates back for the mods failed", when)
        notify("Putting hidden crates back failed; see the Cratekeeper log.")


def park_hidden(cfg: Config, when: str) -> None:
    """End of a pass, before Mixxx can open: in performance mode, take every crate you hide and
    every crate and playlist a mod asks to hide out of the library; in maintenance mode, none.
    The file is written before the database commits, so a parked one is never only in a
    transaction. One hidden for the first time gets a backup first and a log line; one back
    for good, a log line."""
    try:
        h = hidden(cfg)
        perf = mode(cfg) == "performance"
        with closing(db.connect(cfg.mixxx_db)) as con:
            present = _present(con)
            h["by_mods"] = mod_hides(cfg, con, present) if perf else {"crates": {}, "playlists": {}}
        park = {k: ((h["want"] if perf and k == "crates" else set()) | set(h["by_mods"][k])) & set(present[k])
                for k in _HIDING}
        lines = [f"show {k[:-1]} {present[k][i]['name']!r} again (id {i}, {present[k][i]['count']} tracks)"
                 for k, (_, vk, *_) in _HIDING.items() for i in sorted(h[vk] & set(present[k]) - park[k])]
        first = {k: park[k] - h[_HIDING[k][1]] for k in _HIDING}
        if any(first.values()):
            db.backup_kept(cfg.mixxx_db, cfg.backup_dir, f"{when}-hide", cfg.backups_kept)
        if any(park.values()):
            with closing(db.connect(cfg.mixxx_db, write=True)) as con, db.write(con):
                for kind, (pk, vk, park_one, _) in _HIDING.items():
                    for i in sorted(park[kind]):
                        h[pk][i] = data = park_one(con, i)
                        if i in first[kind]:
                            by = h["by_mods"][kind].get(i)
                            lines.append(f"hide {kind[:-1]} {data['name']!r} (id {i}, {len(data['tracks'])} tracks)"
                                         + (f" for {by}" if by else ""))
                    h[vk] = set()
                _save_hidden(cfg, h)  # before the commit
        else:
            h["visiting"], h["playlists_visiting"] = set(), set()
            _save_hidden(cfg, h)
        for line in lines:
            mods.log_action(cfg.actions_log, "cratekeeper", line)
            log.info("%s Mixxx: %s", when, line)
    except Exception:
        log.exception("%s Mixxx: hiding crates failed", when)
        notify("Hiding crates failed; see the Cratekeeper log.")
    note_performance_only(cfg)


def take_snapshot(cfg: Config) -> None:
    """After a mod pass: what the next guard_lists() compares against. Never raises."""
    try:
        with closing(db.connect(cfg.mixxx_db)) as con:
            lists.write_json(cfg.state_dir / "lists.json", lists.snapshot(con))
    except Exception:
        log.exception("snapshot of crates and playlists failed")


def deleted(cfg: Config) -> list[dict]:
    """Deletions waiting on the dashboard: {"kind", "id", "data", "noticed"}, oldest first."""
    return lists.read_json(cfg.state_dir / "deleted.json", [])


def restore_deleted(cfg: Config, index: int) -> str:
    """Put back one entry of deleted() (dashboard: Restore). Mixxx and launches must be closed."""
    if db.mixxx_running() or read_progress(cfg.state_dir / "launch.json"):
        raise RuntimeError("Mixxx or a launch is running; close Mixxx first")
    entries = deleted(cfg)
    e = entries[index]
    db.backup_kept(cfg.mixxx_db, cfg.backup_dir, "restore", cfg.backups_kept)
    with closing(db.connect(cfg.mixxx_db, write=True)) as con, db.write(con):
        new, name, n = (lists.restore_crate if e["kind"] == "crate" else lists.restore_playlist)(con, e["id"], e["data"])
    line = f"restore {e['kind']} {name!r} (id {new}{'' if new == e['id'] else ', was ' + str(e['id'])}, {n} tracks)"
    mods.log_action(cfg.actions_log, "cratekeeper", line)
    _follow(cfg, e["kind"], e["id"], new, e["data"])
    let_go(cfg, index)
    return line


def let_go(cfg: Config, index: int) -> None:
    entries = deleted(cfg)
    del entries[index]
    lists.write_json(cfg.state_dir / "deleted.json", entries)


def notify(message: str) -> None:
    """A desktop notification: the host runs from the app menu, with no terminal."""
    if os.name == "nt":
        return  # shortcut: no notifications on Windows; the log still has it. Add a toast if it's ever launched from there.
    try:
        subprocess.run(["notify-send", "-a", "cratekeeper", "Mixxx", message], timeout=5)
    except (OSError, subprocess.SubprocessError):
        pass  # no notification daemon: the log still has it


def apply_mods(cfg: Config, when: str) -> None:  # when: "before" or "after" Mixxx
    """Apply every mod's plan. Never raises: Mixxx must start whatever a mod does."""
    try:
        installed, warnings = mods.load(disabled(cfg))
        planned, more = mods.run(cfg.mixxx_db, installed, cfg.backup_dir, cfg.actions_log, dry_run=False,
                                 when=when, keep=cfg.backups_kept, protected=protected(cfg), hidden=mod_hidden(cfg),
                                 playlist_levels=protection(cfg)["playlists"])
    except Exception:
        log.exception("%s Mixxx: applying mods failed", when)
        notify("Mod changes failed; see the Cratekeeper log.")
        return
    for w in warnings + more:
        log.warning("%s Mixxx: %s", when, w)
    if warnings or more:
        notify(f"{len(warnings + more)} mod(s) skipped; see the Cratekeeper log.")
    for name, changes in planned.items():
        log.info("%s Mixxx: %s made %d change(s)", when, name, len(changes))


def start_live(cfg: Config):
    """Mods you allowed (live_mods) that ask for live writes get their crates now, while
    Mixxx is still closed, and a live() thread while it runs. Never raises."""
    import threading
    try:
        installed, _ = mods.load(disabled(cfg))
        live.ensure_crates(cfg.mixxx_db, installed, cfg.live_mods, cfg.actions_log)
        note_performance_only(cfg)  # a live crate made just now is one too
        stop, threads = live.start(cfg.mixxx_db, installed, cfg.live_mods, lambda: disabled(cfg), lambda: protected(cfg),
                                   lambda con: hidden_tracks(cfg, con))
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
        guard_lists(cfg, "before")  # deletions since the last snapshot: Mixxx run without Cratekeeper
        unpark_hidden(cfg, "before")  # mods see hidden crates; Mixxx doesn't
        apply_mods(cfg, "before")  # backs up first whenever a mod may write
        park_hidden(cfg, "before")
        take_snapshot(cfg)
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
        guard_lists(cfg, "after")  # deleted in Mixxx this session
        unpark_hidden(cfg, "after")
        apply_mods(cfg, "after")
        park_hidden(cfg, "after")
        take_snapshot(cfg)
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
    # shortcut: no liveness check on Windows (os.kill would end the process); a killed launcher's file shows until the next launch.
    if os.name != "nt":
        try:
            os.kill(state["pid"], 0)  # signal 0 only asks whether it exists; macOS has no /proc
        except PermissionError:
            pass  # it exists, as another user
        except (KeyError, TypeError, OSError):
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
                             protected=protected(cfg), hidden=mod_hidden(cfg),
                             playlist_levels=protection(cfg)["playlists"])
    for w in warnings + more:
        print(w)
    if not installed:
        print("no mods installed")
    for name, changes in planned.items():
        print(f"{name}: {len(changes)} change(s)")
        for line in changes:
            print("  " + line)
    return 0
