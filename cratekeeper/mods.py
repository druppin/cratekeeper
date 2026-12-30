"""The mod interface.

A mod is an object published by a pip package as an entry point in the "cratekeeper.mods"
group:

    [project.entry-points."cratekeeper.mods"]
    suggest-next = "cratekeeper_suggest_next:mod"

It has `name`, `version`, `owns` (an Owns), and one of:
- `plan(con) -> [Change]`: given a read-only connection, say what should change. Cratekeeper
  checks every change against what the mod owns, then applies them in one transaction.
- `session(ctx)`: for work that has to happen in a sequence (write, then tell a server; read
  what was just written). ctx is a Session: the mod reads through ctx.con and writes only
  through ctx's methods, each checked against what it owns; any other write is refused by
  SQLite itself. In a dry run every transaction is rolled back and ctx.dry_run is true.

Optional: `performance_hide(con) -> (crate names, playlist names)`: of what it owns, what to
keep out of Mixxx in performance mode (host.park_hidden); maintenance mode shows everything.
Optional: `performance_only(con) -> (crate names, playlist names)`: of the crates and playlists it
owns, those for playing only, which exports must leave out (host.performance_only).

Before any write, a backup. Removals go to actions.log, and so does every crate Cratekeeper
creates, with the mod and the crate's id: that line is what later lets the mod delete it. Two mods may not claim the same
thing ("one writer per thing"): both are skipped with a warning, and every other mod still
runs. So is a mod that strays outside its claim or fails.
"""
import ast
import datetime
import logging
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path

from cratekeeper import db
from cratekeeper.lists import at_least

log = logging.getLogger("cratekeeper.mods")
GROUP = "cratekeeper.mods"
KINDS = {"add_to_crate", "remove_from_crate", "update_metadata", "remove_track", "delete_crate"}
CRATE_KINDS = {"add_to_crate", "remove_from_crate", "delete_crate"}
DESTRUCTIVE = {"remove_from_crate", "remove_track", "delete_crate"}
# What mod code may run on a session's connection: reading, nothing else.
_READ_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}


@dataclass(frozen=True)
class Owns:
    crates: frozenset[str] = frozenset()
    crate_prefixes: frozenset[str] = frozenset()  # every crate whose name starts with one; Mixxx closed only, never live
    other_crates: bool = False  # every crate no other mod names; one mod at most
    fields: frozenset[str] = frozenset()  # library columns it may edit (db.METADATA_FIELDS)
    tracks: bool = False  # may hide or move tracks and edit their cues; one mod at most
    new_cues: bool = False  # may add hot cues to a track that has none, set an intro end or outro start where none is set, and set hot cues' color and label; one mod at most
    crate_tracks: bool = False  # may move cues and write the beatgrid (and lock, never unlock, its BPM) of tracks while they're in a crate it owns; never over a locked BPM; any number of mods
    playlist_prefixes: frozenset[str] = frozenset()  # make, fill and delete playlists (hidden = 0) whose name starts with one; Mixxx closed only
    guest_tracks: bool = False  # may add tracks (copied from another Mixxx library) and hide the ones it added; one mod at most
    live: bool = False  # asks to set its named crates' tracks while Mixxx runs (live.py); you allow it in config


@dataclass(frozen=True)
class Change:
    kind: str
    track_id: int | None = None  # every kind but delete_crate
    crate: str | None = None  # add_to_crate, remove_from_crate, delete_crate
    fields: tuple[tuple[str, str], ...] = ()  # update_metadata, as (column, value) pairs


class Refused(ValueError):
    pass


@dataclass(frozen=True)
class Hidden:
    """Crates you hid on the dashboard (host.hidden()). They're in the library during a pass,
    so mods see and edit them as usual; but `tracks`, theirs, are left out of every addition to
    a crate (not refused: the mod carries on)."""
    tracks: frozenset[int] = frozenset()


def load(disabled=()) -> tuple[list, list[str]]:
    """Every installed mod that may run, and a warning for each one skipped. `disabled` holds
    entry-point names the user switched off: those aren't even imported."""
    found, warnings = [], []
    for ep in entry_points(group=GROUP):
        if ep.name in disabled:
            continue
        try:
            found.append(ep.load())
        except Exception as e:  # one broken install mustn't stop the others
            warnings.append(f"skipped {ep.name}: failed to load: {e!r}")
    vetted, more = vet(found)
    return vetted, warnings + more


def _claims(m) -> list[str]:
    return [f"the name {m.name!r}"] + [f"crate {c!r}" for c in m.owns.crates] + \
           [f"crate prefix {p!r}" for p in m.owns.crate_prefixes] + \
           [f"playlist prefix {p!r}" for p in m.owns.playlist_prefixes] + \
           (["every unclaimed crate"] if m.owns.other_crates else []) + \
           [f"field {f!r}" for f in m.owns.fields] + (["tracks and cues"] if m.owns.tracks else []) + \
           (["new hot cues, intro/outro and cue colors"] if m.owns.new_cues else []) + \
           (["adding tracks"] if m.owns.guest_tracks else [])


def vet(mods: list) -> tuple[list, list[str]]:
    """Skip every mod in a conflict (both sides: neither is "first"), or claiming fields that
    can't be edited, or offering neither plan() nor session(). The rest run."""
    owners: dict[str, list[str]] = {}
    for m in mods:
        for claim in _claims(m):
            owners.setdefault(claim, []).append(m.name)
    why: dict[str, list[str]] = {}
    for claim, names in owners.items():
        for n in set(names) if len(names) > 1 else ():
            others = ", ".join(sorted(set(names) - {n})) or "another mod with the same name"
            why.setdefault(n, []).append(f"{claim} is also claimed by {others}")
    for a in mods:  # a prefix covering another mod's crate or prefix: both sides, like any conflict
        for p in a.owns.crate_prefixes:
            for b in mods:
                hit = [c for c in sorted(b.owns.crates) if c.startswith(p)] + \
                      [q for q in sorted(b.owns.crate_prefixes) if q != p and (q.startswith(p) or p.startswith(q))]
                if b is not a and hit:
                    for n, other in ((a.name, b.name), (b.name, a.name)):
                        why.setdefault(n, []).append(f"crate prefix {p!r} overlaps {hit[0]!r} (mods {n} and {other})")
    for a in mods:  # playlist prefixes: the same, among themselves
        for p in a.owns.playlist_prefixes:
            for b in mods:
                hit = [q for q in sorted(b.owns.playlist_prefixes) if q != p and (q.startswith(p) or p.startswith(q))]
                if b is not a and hit:
                    why.setdefault(a.name, []).append(f"playlist prefix {p!r} overlaps {hit[0]!r} (mod {b.name})")
    for m in mods:
        if "" in m.owns.crate_prefixes:
            why.setdefault(m.name, []).append("claims an empty crate prefix (every crate)")
        if "" in m.owns.playlist_prefixes:
            why.setdefault(m.name, []).append("claims an empty playlist prefix (every playlist)")
        bad = m.owns.fields - db.METADATA_FIELDS
        if bad:
            why.setdefault(m.name, []).append(f"claims fields that aren't editable: {sorted(bad)}")
        if not any(hasattr(m, f) for f in ("plan", "session", "live", "performance_hide", "performance_only")):
            why.setdefault(m.name, []).append("has neither plan(), session(), live(), performance_hide() nor performance_only()")
        if m.owns.live and not m.owns.crates:
            why.setdefault(m.name, []).append("asks for live writes but names no crates")
    return [m for m in mods if m.name not in why], [f"skipped {n}: {'; '.join(r)}" for n, r in sorted(why.items())]


def _may_write_crate(owns: Owns, crate: str, named_by_others: set[str], prefixed_by_others=()) -> bool:
    return crate in owns.crates or crate.startswith(tuple(owns.crate_prefixes)) or (
        owns.other_crates and crate not in named_by_others and not crate.startswith(tuple(prefixed_by_others)))


def check(mod, changes: list[Change], named_by_others: set[str] = frozenset(), prefixed_by_others=(),
          protected: dict[str, str] | None = None) -> None:
    """`protected`: {crate name: protection level} (lists.LEVELS)."""
    protected = protected or {}
    for ch in changes:
        if ch.kind not in KINDS:
            raise Refused(f"unknown change {ch.kind!r}")
        if ch.kind in CRATE_KINDS and not isinstance(ch.crate, str):
            raise Refused(f"{ch.kind} names no crate")
        if ch.kind in CRATE_KINDS and not _may_write_crate(mod.owns, ch.crate, named_by_others, prefixed_by_others):
            raise Refused(f"crate {ch.crate!r} isn't one it owns")
        if ch.kind in CRATE_KINDS and (why := _guarded(ch.kind, protected.get(ch.crate))):
            raise Refused(f"crate {ch.crate!r} {why}")
        if ch.kind == "update_metadata" and not {k for k, _ in ch.fields} <= mod.owns.fields:
            raise Refused(f"fields {sorted(k for k, _ in ch.fields)} aren't all its own")
        if ch.kind == "remove_track" and not mod.owns.tracks:
            raise Refused("doesn't own tracks and cues")


def _guarded(kind: str, level: str | None) -> str:
    """Why a protection level refuses this kind of crate change, or "" if it doesn't."""
    if at_least(level, "freeze"):
        return f"is protected ({level}): no mod may change it"
    if kind != "add_to_crate" and at_least(level, "keep"):
        return f"is protected ({level}): mods may only add tracks to it"
    if kind == "delete_crate" and at_least(level, "stay"):
        return f"is protected ({level}): no mod may delete it"
    return ""


def describe(ch: Change) -> str:
    if ch.kind == "delete_crate":
        return f"delete crate {ch.crate!r}"
    what = {"add_to_crate": f"add to crate {ch.crate!r}", "remove_from_crate": f"remove from crate {ch.crate!r}",
            "update_metadata": f"set {dict(ch.fields)}", "remove_track": "hide from the library"}[ch.kind]
    return f"track {ch.track_id}: {what}"


def log_action(actions_log, name: str, line: str) -> None:
    line = f"{name}: {line}".replace("\r", " ").replace("\n", " ")  # one event per line: a mod's `why` can't forge another
    with open(actions_log, "a", encoding="utf-8") as f:
        f.write(f"{datetime.datetime.now().isoformat(timespec='seconds')} {line}\n")


# --- who made which crate: actions.log is the record --------------------------
# "<time> <mod>: create crate '<name>' (id <n>)", "adopt crate ..." (made before Cratekeeper logged
# this), "delete crate '<name>' (id <n>, <k> tracks)[: why]". The id matters: crates.id is
# AUTOINCREMENT, never reused, so a crate you make with the same name later is never the mod's.
_RECORD = re.compile(r"""^\S+ (?P<mod>.+?): (?P<op>create|adopt|delete) crate (?P<crate>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*") """
                     r"\(id (?P<id>\d+)(?P<more>[^)]*)\)(?P<tail>.*)$")


def created_line(crate: str, cid: int) -> str:
    return f"create crate {crate!r} (id {cid})"


def crate_records(actions_log) -> dict[str, tuple[str, int]]:
    """{crate name: (mod, crate id)} for each crate actions.log says a mod created or adopted, and
    that hasn't been deleted through Cratekeeper since."""
    try:
        lines = Path(actions_log).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    out = {}
    for line in lines:
        m = _RECORD.match(line)
        if not m:
            continue
        crate, cid = ast.literal_eval(m["crate"]), int(m["id"])
        if m["op"] == "delete":
            if out.get(crate, (None, None))[1] == cid:
                del out[crate]
        elif not m["more"] and not m["tail"]:
            out[crate] = (m["mod"], cid)
    return out


_ADDED = re.compile(r"^\S+ (?P<mod>.+?): add track .* \(id (?P<id>\d+)\)$")


def added_line(path: str, tid: int) -> str:
    return f"add track {path!r} (id {tid})"


def track_records(actions_log) -> dict[int, str]:
    """{library id: mod} for every track actions.log says a mod added (Owns.guest_tracks)."""
    try:
        lines = Path(actions_log).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    return {int(m["id"]): m["mod"] for m in map(_ADDED.match, lines) if m}


# "<time> <mod>: create playlist '<name>' (id <n>, created '<date_created>')", "delete playlist
# '<name>' (id <n>, created '<date_created>', <k> tracks)[: why]", and "cratekeeper: move playlist
# '<name>' (id <new>, created '<date_created>', was <old>)" when one comes back at a new id.
# Playlists.id is reused, so a playlist is the mod's only if both id and date_created match.
_PLAYLIST = re.compile(r"""^\S+ (?P<mod>.+?): (?P<op>create|delete|move) playlist (?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*") """
                       r"""\(id (?P<id>\d+), created (?P<at>'[^'\\]*')(?:, was (?P<was>\d+)\)$)?""")


def playlist_line(op: str, name: str, pid: int, created: str, more: str = "") -> str:
    return f"{op} playlist {name!r} (id {pid}, created {created!r}{more})"


def playlist_records(actions_log) -> set[tuple[str, int, str]]:
    """(mod, id, date_created) for each playlist actions.log says a mod created and that hasn't
    been deleted through Cratekeeper since."""
    try:
        lines = Path(actions_log).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return set()
    out = set()
    for m in map(_PLAYLIST.match, lines):
        if m:
            i, at = int(m["id"]), ast.literal_eval(m["at"])
            if m["op"] == "move" and m["was"] and m["mod"] == "cratekeeper":  # the mod's playlist, now at a new id
                out = {(mod, i if (j, d) == (int(m["was"]), at) else j, d) for mod, j, d in out}
            elif m["op"] != "move":
                out.add((m["mod"], i, at)) if m["op"] == "create" else out.discard((m["mod"], i, at))
    return out


def owns_list(owns: Owns, kind: str, name: str) -> bool:
    """Whether `name` (kind "crates" or "playlists") is one the claim names or covers by a prefix."""
    if kind == "crates":
        return name in owns.crates or name.startswith(tuple(owns.crate_prefixes))
    return name.startswith(tuple(owns.playlist_prefixes))


def _adopt(con, mods, records: dict, actions_log=None) -> dict:
    """Crates made before creation was logged (Cratekeeper v0.6.0 and older): each existing crate a mod
    claims by exact name, with no record at all, becomes that mod's. Exact claims only: the mod
    could already empty such a crate. Adds them to `records` and returns them; logged unless
    actions_log is None (a dry run)."""
    new = {}
    for m in mods:
        for crate in sorted(m.owns.crates):
            if crate not in records and (cid := db.crate_id(con, crate)) is not None:
                records[crate] = new[crate] = (m.name, cid)
                if actions_log is not None:
                    log_action(actions_log, m.name, f"adopt crate {crate!r} (id {cid})")
    return new


def _deletable(mod, con, crate: str, records: dict) -> int:
    """The crate's id, if records show `mod` made this very crate; else Refused."""
    cid = db.crate_id(con, crate)
    if cid is None:
        raise Refused(f"delete crate {crate!r}: no such crate")
    if records.get(crate) != (mod.name, cid):
        raise Refused(f"delete crate {crate!r}: actions.log doesn't show {mod.name} created it (id {cid})")
    return cid


class Session:
    """What a session mod gets. Read through `con`; write inside `with ctx.write():` through
    the methods below. `when` is "before" or "after" (Mixxx) or "sync"; `done` lists every
    write so far, as text."""

    def __init__(self, con, mod, named_by_others: set[str], when: str, dry_run: bool,
                 db_path: Path, actions_log: Path, prefixed_by_others=(), adopted=None, protected=None,
                 hidden: Hidden | None = None, playlist_levels=None):
        self.con, self.when, self.dry_run, self.db_path = con, when, dry_run, Path(db_path)
        self.done: list[str] = []
        self._mod, self._others, self._actions_log = mod, named_by_others, actions_log
        self._prefixed, self._adopted = tuple(prefixed_by_others), adopted or {}  # adopted: a dry run's, unlogged
        self._protected = protected or {}  # {crate id: (name, level)} of the crates you protected
        self._hidden = hidden or Hidden()
        self._playlist_levels = playlist_levels or {}  # {playlist id: protection entry} (host.protection()["playlists"])
        self._made_playlists: set[tuple[int, str]] = set()  # this session's, not yet in actions.log
        self._core = False
        self._in_write = False
        con.set_authorizer(self._authorize)

    def _authorize(self, action, *_):
        return sqlite3.SQLITE_OK if self._core or action in _READ_ACTIONS else sqlite3.SQLITE_DENY

    @contextmanager
    def _as_core(self):
        self._core = True
        try:
            yield
        finally:
            self._core = False

    @contextmanager
    def write(self):
        """One transaction: committed at the end, rolled back on an error or in a dry run."""
        if self._in_write:
            raise Refused("ctx.write() is already open")
        if db.mixxx_running():
            raise db.MixxxRunning("Mixxx is running; close it before changing its database")
        with self._as_core():
            self.con.execute("BEGIN IMMEDIATE")
        self._in_write = True
        pending: list[str] = []
        self._pending = pending
        try:
            yield self
        except BaseException:
            with self._as_core():
                self.con.execute("ROLLBACK")
            raise
        finally:
            self._in_write = False
        with self._as_core():
            try:
                self.con.execute("ROLLBACK" if self.dry_run else "COMMIT")
            except sqlite3.Error:  # a COMMIT refused (another reader) keeps the transaction and its lock
                self.con.execute("ROLLBACK")
                raise
        if not self.dry_run:
            for line in pending:
                log_action(self._actions_log, self._mod.name, line)

    def _do(self, what: str, allowed: bool, fn, *args, destructive: bool = False, why: str = ""):
        if not self._in_write:
            raise Refused(f"{what}: writes go inside `with ctx.write():`")
        if not allowed:
            raise Refused(f"{what}: not something {self._mod.name} owns")
        with self._as_core():
            result = fn(self.con, *args)
        self.done.append(what)
        if destructive:
            self._pending.append(what + (f" ({why})" if why else ""))
        return result

    def _may(self, crate: str) -> bool:
        return _may_write_crate(self._mod.owns, crate, self._others, self._prefixed)

    def _guard(self, what: str, kind: str, crate: str) -> None:
        level = next((lv for name, lv in self._protected.values() if name == crate), None)
        if why := _guarded(kind, level):
            raise Refused(f"{what}: crate {crate!r} {why}")

    def add_to_crate(self, crate: str, tid: int) -> None:
        self._guard(f"track {tid}: add to crate {crate!r}", "add_to_crate", crate)
        if tid in self._hidden.tracks:  # left out, not refused: the mod carries on
            self.done.append(f"track {tid}: not added to crate {crate!r} (it's in a hidden crate)")
            return
        if cid := self._do(f"track {tid}: add to crate {crate!r}", self._may(crate), db.add_to_crate, crate, tid):
            self._pending.append(created_line(crate, cid))

    def remove_from_crate(self, crate: str, tid: int, why: str = "") -> None:
        self._guard(f"track {tid}: remove from crate {crate!r}", "remove_from_crate", crate)
        self._do(f"track {tid}: remove from crate {crate!r}", self._may(crate),
                 db.remove_from_crate, crate, tid, destructive=True, why=why)

    def delete_crate(self, crate: str, why: str = "") -> None:
        """Delete a crate this mod created (actions.log says so) and claims, with its track list."""
        def delete(con):
            cid = _deletable(self._mod, con, crate, {**self._adopted, **crate_records(self._actions_log)})
            return cid, db.delete_crate(con, cid)
        self._guard(f"delete crate {crate!r}", "delete_crate", crate)
        cid, n = self._do(f"delete crate {crate!r}", self._may(crate), delete)
        self._pending.append(f"delete crate {crate!r} (id {cid}, {n} tracks)" + (f": {why}" if why else ""))

    def _own_playlist(self, con, what: str, name: str, need: bool) -> tuple[int, str] | None:
        """(id, date_created) of your playlist `name` (hidden = 0) if this mod made it and may still
        change it; None if there's none (Refused if `need`). Refused if another made it, or it's
        locked or pinned."""
        row = con.execute("SELECT id, date_created, COALESCE(locked, 0) FROM Playlists WHERE name = ? AND hidden = 0",
                          (name,)).fetchone()
        if row is None:
            if need:
                raise Refused(f"{what}: no such playlist")
            return None
        pid, created, locked = row
        if getattr(self, "_logged_playlists", None) is None:  # read once: a mod may add thousands of tracks
            self._logged_playlists = {(i, d) for m, i, d in playlist_records(self._actions_log) if m == self._mod.name}
        if (pid, created) not in self._logged_playlists | self._made_playlists:
            raise Refused(f"{what}: actions.log doesn't show {self._mod.name} created it (id {pid})")
        if locked:
            raise Refused(f"{what}: the playlist is locked in Mixxx")
        e = self._playlist_levels.get(pid)
        if e and e.get("date_created") == created and e["level"] == "pin":
            raise Refused(f"{what}: playlist {name!r} is protected (pin): no mod may change it")
        return pid, created

    def add_to_playlist(self, name: str, tid: int) -> None:
        """Append a track to a playlist this mod claims (Owns.playlist_prefixes) and made. The first
        call for a name no playlist has creates it (logged as "create playlist ... (id N, created D)")."""
        what = f"track {tid}: add to playlist {name!r}"
        if tid in self._hidden.tracks:  # left out, not refused: like add_to_crate
            self.done.append(f"track {tid}: not added to playlist {name!r} (it's in a hidden crate)")
            return

        def add(con):
            made = None
            if (got := self._own_playlist(con, what, name, need=False)) is None:
                pid = con.execute("INSERT INTO Playlists (name, position, hidden, date_created, date_modified, locked) "
                                  "VALUES (?, (SELECT COALESCE(MAX(position), 0) + 1 FROM Playlists), 0, "
                                  "datetime('now'), datetime('now'), 0)", (name,)).lastrowid
                got = made = (pid, con.execute("SELECT date_created FROM Playlists WHERE id = ?", (pid,)).fetchone()[0])
            con.execute("INSERT INTO PlaylistTracks (playlist_id, track_id, position, pl_datetime_added) VALUES (?, ?, "
                        "(SELECT COALESCE(MAX(position), 0) + 1 FROM PlaylistTracks WHERE playlist_id = ?), datetime('now'))",
                        (got[0], tid, got[0]))
            return made
        if made := self._do(what, owns_list(self._mod.owns, "playlists", name), add):
            self._made_playlists.add(made)
            self._pending.append(playlist_line("create", name, *made))

    def delete_playlist(self, name: str, why: str = "") -> None:
        """Delete a playlist this mod claims and made (actions.log says so), with its track list."""
        def delete(con):
            pid, created = self._own_playlist(con, f"delete playlist {name!r}", name, need=True)
            n = con.execute("DELETE FROM PlaylistTracks WHERE playlist_id = ?", (pid,)).rowcount
            con.execute("DELETE FROM Playlists WHERE id = ?", (pid,))
            return pid, created, n
        pid, created, n = self._do(f"delete playlist {name!r}", owns_list(self._mod.owns, "playlists", name), delete)
        self._made_playlists.discard((pid, created))
        self._pending.append(playlist_line("delete", name, pid, created, f", {n} tracks") + (f": {why}" if why else ""))

    def may_write_crate(self, crate: str) -> bool:
        """Whether this mod may change `crate`: its own claim, and no other mod's name or prefix.
        For showing what it may rename or edit; protection levels are checked on each write."""
        return self._may(crate)

    def rename_crate(self, old: str, new: str, why: str = "") -> None:
        """Rename a crate this mod may write to a name it may also write. Refused if that name is
        taken, the crate is locked in Mixxx, or protected at keep or above. Protection follows the
        crate (it's kept by id)."""
        new = (new or "").strip()
        what = f"rename crate {old!r} to {new!r}"
        if not new:
            raise Refused(f"{what}: the new name is empty")
        self._guard(what, "rename_crate", old)

        def rename(con):
            cid = db.crate_id(con, old)
            if cid is None:
                raise Refused(f"{what}: there's no such crate")
            if new != old and db.crate_id(con, new) is not None:
                raise Refused(f"{what}: a crate with that name exists")
            if con.execute("SELECT COALESCE(locked, 0) FROM crates WHERE id = ?", (cid,)).fetchone()[0]:
                raise Refused(f"{what}: the crate is locked in Mixxx")
            con.execute("UPDATE crates SET name = ? WHERE id = ?", (new, cid))
            return cid
        cid = self._do(what, self._may(old) and self._may(new), rename)
        self._pending.append(f"{what} (id {cid})" + (f": {why}" if why else ""))

    def empty_crate(self, crate: str, tids, why: str = "") -> None:
        for tid in tids:
            self.remove_from_crate(crate, tid, why)

    def update_metadata(self, tid: int, fields: dict) -> None:
        self._do(f"track {tid}: set {fields}", set(fields) <= self._mod.owns.fields, db.update_metadata, tid, fields)

    def remove_track(self, tid: int, why: str = "") -> None:
        self._do(f"track {tid}: hide from the library", self._mod.owns.tracks, db.remove_track, tid,
                 _kept(self._protected), destructive=True, why=why)

    def add_hidden(self, path: str, why: str = "") -> int:
        """Give a file no track holds a hidden row before Mixxx's rescan would add it (db.add_hidden).
        Needs Owns(tracks=True). Logged to actions.log with its id."""
        path = str(path)
        if db.track_id(self.con, path, hidden=True) is not None:
            raise Refused(f"add hidden {path!r}: a track already holds that file")
        tid = self._do(f"add hidden {path!r}", self._mod.owns.tracks, db.add_hidden, path)
        self._pending.append(f"add hidden {path!r} (id {tid})" + (f" ({why})" if why else ""))
        return tid

    def move_track(self, tid: int, new_path: str) -> None:
        self._do(f"track {tid}: move to {new_path}", self._mod.owns.tracks, db.move_track, tid, new_path)

    def swap_locations(self, a: int, b: int) -> None:
        self._do(f"tracks {a} and {b}: swap files", self._mod.owns.tracks, db.swap_locations, a, b)

    def copy_hot_cues(self, src: int, dst: int, shift: float = 0.0) -> list[tuple[int, int]]:
        return self._do(f"track {dst}: copy hot cues from track {src}, shifted {shift}", self._mod.owns.tracks,
                        db.copy_hot_cues, src, dst, shift)

    def clear_cues(self, tid: int, why: str = "") -> int:
        """Remove the track's hot cues, intro end and outro start (db.clear_cues). Needs Owns.tracks.
        Logged to actions.log: cues you set are gone (the launch's backup still has them)."""
        return self._do(f"track {tid}: hot cues, intro end and outro start cleared", self._mod.owns.tracks,
                        db.clear_cues, tid, destructive=True, why=why)

    def _in_own_crate(self, tid: int | None, grid: bool = False) -> bool:
        """Owns.crate_tracks: the track is in a crate this mod may write, now; for a grid write, its BPM isn't locked."""
        if not self._mod.owns.crate_tracks or tid is None:
            return False
        with self._as_core():
            crates = [n for (n,) in self.con.execute(
                "SELECT c.name FROM crates c JOIN crate_tracks t ON t.crate_id = c.id WHERE t.track_id = ?", (tid,))]
            locked = grid and self.con.execute("SELECT COALESCE(bpm_lock, 0) FROM library WHERE id = ?", (tid,)).fetchone()[0]
        return any(self._may(c) for c in crates) and not locked

    def _cue_track(self, cue_id: int) -> int | None:
        with self._as_core():
            row = self.con.execute("SELECT track_id FROM cues WHERE id = ?", (cue_id,)).fetchone()
        return row[0] if row else None

    def set_cue_position(self, cue_id: int, position: float) -> None:
        self._do(f"cue {cue_id}: move to {position}", self._mod.owns.tracks or self._in_own_crate(self._cue_track(cue_id)),
                 db.set_cue_position, cue_id, position)

    def set_cue_length(self, cue_id: int, length: float) -> None:
        self._do(f"cue {cue_id}: length {length}", self._mod.owns.tracks or self._in_own_crate(self._cue_track(cue_id)),
                 db.set_cue_length, cue_id, length)

    def set_beats(self, tid: int, beats: bytes) -> None:
        self._do(f"track {tid}: beatgrid rewritten", self._mod.owns.tracks or self._in_own_crate(tid, grid=True),
                 db.set_beats, tid, beats)

    def set_bpm(self, tid: int, bpm: float) -> None:
        self._do(f"track {tid}: BPM set to {bpm:g}", self._mod.owns.tracks or self._in_own_crate(tid, grid=True),
                 db.set_bpm, tid, bpm)

    def add_hot_cues(self, tid: int, cues: list[tuple[float, int, str]]) -> list[int]:
        return self._do(f"track {tid}: add {len(cues)} hot cues at {[round(c[0]) for c in cues]}", self._mod.owns.new_cues,
                        db.add_hot_cues, tid, cues)

    def set_intro_end(self, tid: int, end: float) -> None:
        self._do(f"track {tid}: intro ends at {round(end)}", self._mod.owns.new_cues, db.set_intro_end, tid, end)

    def set_outro_start(self, tid: int, start: float) -> None:
        self._do(f"track {tid}: outro starts at {round(start)}", self._mod.owns.new_cues, db.set_outro_start, tid, start)

    def set_cue_look(self, cue_id: int, color: int, label: str) -> None:
        self._do(f"cue {cue_id}: color {color:#08x}, label {label!r}", self._mod.owns.new_cues,
                 db.set_cue_look, cue_id, color, label)

    def added_tracks(self) -> set[int]:
        """Ids of the tracks this mod added (actions.log, and this session's), hidden or not."""
        if getattr(self, "_added", None) is None:
            self._added = {t for t, m in track_records(self._actions_log).items() if m == self._mod.name}
        return self._added

    def add_track(self, path: str, row: dict, cues=()) -> int:
        """Add the file at `path` with the library columns `row` (db.track_columns) and `cues`
        (db.CUE_COLUMNS), as another Mixxx 2.5.6 or 2.6.1 library holds them. Needs Owns(guest_tracks=True).
        A hidden track this mod added at that path comes back instead; any other track there is
        refused. Logged as "add track '<path>' (id N)": that line lets the mod hide it later."""
        path, what = str(path), f"add track {str(path)!r}"

        def add(con):
            row_ = con.execute("SELECT l.id, l.mixxx_deleted FROM library l JOIN track_locations t ON t.id = l.location "
                               "WHERE t.location = ?", (path,)).fetchone()
            if row_ is None:
                return db.add_track(con, path, row, cues)
            if not row_[1] or row_[0] not in self.added_tracks():
                raise Refused(f"{what}: track {row_[0]} already holds that file")
            db.readd_track(con, row_[0], row, cues)
            return row_[0]
        tid = self._do(what, self._mod.owns.guest_tracks, add)
        self.added_tracks().add(tid)
        self._pending.append(added_line(path, tid))
        return tid

    def hide_added_track(self, tid: int, why: str = "") -> None:
        """Hide a track this mod added (add_track), like remove_track."""
        self._do(f"track {tid}: hide from the library", self._mod.owns.guest_tracks and tid in self.added_tracks(),
                 db.remove_track, tid, _kept(self._protected), destructive=True, why=why)

    def set_bpm_lock(self, tid: int, locked: bool = True) -> None:
        self._do(f"track {tid}: BPM {'locked' if locked else 'unlocked'}",
                 self._mod.owns.tracks or (locked and self._in_own_crate(tid)), db.set_bpm_lock, tid, locked)


def run(db_path: str | Path, mods: list, backup_dir: str | Path, actions_log: str | Path,
        dry_run: bool = True, when: str = "before", keep: int = 20,
        protected=None, hidden: Hidden | None = None, playlist_levels=None) -> tuple[dict[str, list[str]], list[str]]:
    """Run every mod that passes vet(): plan mods first (each checked, then one transaction
    each), then session mods. A mod that fails or strays is skipped; earlier mods keep what
    they wrote. Unless dry_run, back up first. `protected`: {crate id: protection level}
    (host.protected(); lists.LEVELS); hiding a track keeps it in crates at keep or above.
    `hidden`: crates you hid; their tracks are left out of every addition. `playlist_levels`:
    {playlist id: protection entry} (host.protection()["playlists"]). Returns ({mod name: what it changed, as
    text}, warnings about skipped mods)."""
    mods, warnings = vet(mods)
    protected, hidden = protected or {}, hidden or Hidden()
    named = {m.name: set(m.owns.crates) for m in mods}
    others = {m.name: set().union(*(c for n, c in named.items() if n != m.name)) for m in mods}
    prefixed = {m.name: tuple(p for o in mods if o is not m for p in o.owns.crate_prefixes) for m in mods}
    planned: dict[str, list[Change]] = {}
    records = crate_records(actions_log)
    with closing(db.connect(db_path)) as con:
        adopted = _adopt(con, mods, records, None if dry_run else actions_log)
        guarded = {cid: (name, protected[cid]) for cid, name, *_ in db.crates(con) if cid in protected}
        for m in [m for m in mods if hasattr(m, "plan") and not hasattr(m, "session")]:
            try:
                changes = list(m.plan(con))
                left_out = [c for c in changes if c.kind == "add_to_crate" and c.track_id in hidden.tracks]
                if left_out:
                    log.info("%s: left out %d addition(s) of tracks in hidden crates", m.name, len(left_out))
                    changes = [c for c in changes if not (c.kind == "add_to_crate" and c.track_id in hidden.tracks)]
                check(m, changes, others[m.name], prefixed[m.name], dict(guarded.values()))
                for ch in changes:
                    if ch.kind == "delete_crate":
                        _deletable(m, con, ch.crate, records)
                        records.pop(ch.crate)  # the same crate twice is refused
            except Exception as e:  # one broken mod mustn't stop the others
                warnings.append(f"skipped {m.name}: {e}" if isinstance(e, Refused) else f"skipped {m.name}: plan() failed: {e!r}")
                continue
            planned[m.name] = changes
    sessions = [m for m in mods if hasattr(m, "session")]
    mods = [m for m in mods if hasattr(m, "plan") or hasattr(m, "session")]  # live-only mods: live.py
    out = {name: [describe(c) for c in changes] for name, changes in planned.items()}
    if dry_run or not (any(planned.values()) or sessions):
        if dry_run:
            out.update(_run_sessions(db_path, sessions, others, prefixed, when, True, actions_log, warnings, adopted,
                                     guarded, hidden, playlist_levels))
        return out, warnings
    db.backup_kept(db_path, backup_dir, f"{when}-mods", keep)
    with closing(db.connect(db_path, write=True)) as con:
        for name, changes in planned.items():
            lines = []
            with db.write(con):  # all or nothing per mod; a later mod's failure keeps earlier ones
                for ch in changes:
                    lines += _apply(con, ch, guarded)
            for line in lines:  # after the commit: what's logged happened
                log_action(actions_log, name, line)
    out.update(_run_sessions(db_path, sessions, others, prefixed, when, False, actions_log, warnings, None, guarded,
                             hidden, playlist_levels))
    return out, warnings


def _run_sessions(db_path, sessions, others, prefixed, when, dry_run, actions_log, warnings,
                  adopted=None, guarded=None, hidden=None, playlist_levels=None) -> dict[str, list[str]]:
    out = {}
    for m in sessions:
        try:
            with closing(db.connect(db_path, write=True)) as con:
                ctx = Session(con, m, others[m.name], when, dry_run, db_path, actions_log, prefixed[m.name], adopted,
                              guarded, hidden, playlist_levels)
                try:
                    m.session(ctx)
                finally:
                    out[m.name] = ctx.done  # whatever was committed before a failure stays
        except Exception as e:
            warnings.append(f"{m.name} stopped: {e!r}" + (" (its writes before this were kept)" if out.get(m.name) and not dry_run else ""))
    return out


def _kept(guarded) -> set[int]:
    """Crate ids a hidden track stays in: protected at keep or above."""
    return {cid for cid, (_, level) in dict(guarded).items() if at_least(level, "keep")}


def _apply(con, ch: Change, guarded=None) -> list[str]:
    """Make one change; returns what to log for it."""
    if ch.kind == "add_to_crate":
        cid = db.add_to_crate(con, ch.crate, ch.track_id)
        return [created_line(ch.crate, cid)] if cid else []
    if ch.kind == "remove_from_crate":
        db.remove_from_crate(con, ch.crate, ch.track_id)
    elif ch.kind == "update_metadata":
        db.update_metadata(con, ch.track_id, dict(ch.fields))
        return []
    elif ch.kind == "delete_crate":
        cid = db.crate_id(con, ch.crate)  # checked deletable at plan time
        return [f"delete crate {ch.crate!r} (id {cid}, {db.delete_crate(con, cid)} tracks)"]
    else:
        db.remove_track(con, ch.track_id, _kept(guarded))
    return [describe(ch)]
