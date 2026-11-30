"""Live writes: the one exception to "write only while Mixxx is closed" (tried against a
running Mixxx 2.5.6 on 2026-11-13).

Only for a mod that asks (Owns(live=True)) AND that you allow by name in the harness config
(live_mods = ["suggest-next"]). Such a mod may only set which tracks are in crates it names
in Owns.crates; no other table or row. Each update is one short transaction that never waits:
if Mixxx holds a lock, the update is skipped (set_crate returns False) and the mod simply
tries again at its next update. Mixxx comes first.

While Mixxx runs, the host calls `mod.live(writer, stop)` in a background thread; the mod
loops until `stop` (a threading.Event) is set, which happens when Mixxx closes. Mixxx shows
a crate's new tracks after you click another crate and back (spike 11).
"""
import logging
import sqlite3
import threading
from pathlib import Path

from mixxx_harness import db
from mixxx_harness.lists import at_least

log = logging.getLogger("mixxx_harness.live")


class NotAllowed(PermissionError):
    pass


def allowed(mod, live_mods) -> bool:
    return bool(getattr(mod.owns, "live", False)) and mod.name in set(live_mods)


class LiveWriter:
    """What a live mod gets: read(), and set_crate() on its own named crates only."""

    def __init__(self, db_path: str | Path, mod, switched_off=set, protected=dict, hidden=lambda con: set()):
        # switched_off() -> names switched off in the dashboard; protected() -> {crate id: level}
        # set there (lists.LEVELS); hidden(con) -> ids of tracks in crates you hid, left out of
        # every write (they apply mid-gig). All re-read on every write.
        self._db_path, self._mod, self._switched_off, self._protected = Path(db_path), mod, switched_off, protected
        self._hidden = hidden
        self._warned = set()

    def read(self) -> sqlite3.Connection:
        """A read-only connection; the mod closes it. timeout=0: a lock skips, never waits."""
        con = db.connect(self._db_path)
        con.execute("PRAGMA busy_timeout = 0")
        return con

    def set_crate(self, crate: str, track_ids) -> bool:
        """Make `crate` hold exactly `track_ids` (unknown or deleted ids are dropped). True
        if written, or refused because you protected the crate (logged once: a protected crate
        is never rewritten, and the mod needn't retry); False if skipped because the database
        was busy."""
        # shortcut: matches the mod's name, so it works when the entry-point name equals it (the documented convention).
        if self._mod.name in self._switched_off():
            raise NotAllowed(f"{self._mod.name} was switched off in the dashboard")
        if crate not in self._mod.owns.crates:
            raise NotAllowed(f"{self._mod.name}: crate {crate!r} isn't one it names")
        # timeout=0: never wait on Mixxx. Not db.connect(): that refuses while Mixxx runs,
        # which is the point of this module; the schema check is repeated below instead.
        con = sqlite3.connect(f"file:{self._db_path}?mode=rw", uri=True, isolation_level=None,
                              timeout=0, cached_statements=0)
        try:
            if db.schema_version(con) not in db.VERIFIED_SCHEMAS:
                raise db.UnverifiedSchema("unverified Mixxx schema; no live writes")
            row = con.execute("SELECT id FROM crates WHERE name = ?", (crate,)).fetchone()
            if row is None:
                raise NotAllowed(f"crate {crate!r} doesn't exist; the host creates it before Mixxx starts")
            if at_least(self._protected().get(row[0]), "keep"):  # a rewrite removes tracks
                if crate not in self._warned:
                    self._warned.add(crate)
                    log.warning("live: %s may not rewrite crate %r: you protected it", self._mod.name, crate)
                return True
            hidden = self._hidden(con)
            ids = [t for t in dict.fromkeys(int(t) for t in track_ids) if t not in hidden]
            con.execute("BEGIN IMMEDIATE")
            try:
                known = {r[0] for r in con.execute(
                    f"SELECT id FROM library WHERE mixxx_deleted = 0 AND id IN ({','.join('?' * len(ids))})", ids)} \
                    if ids else set()
                con.execute("DELETE FROM crate_tracks WHERE crate_id = ?", (row[0],))
                con.executemany("INSERT INTO crate_tracks (crate_id, track_id) VALUES (?, ?)",
                                [(row[0], t) for t in ids if t in known])
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
            log.info("live: %s set crate %r to %d track(s)", self._mod.name, crate, len(known))
            return True
        except sqlite3.OperationalError as e:
            if "locked" in str(e) or "busy" in str(e):
                log.info("live: %s skipped an update of %r (database busy)", self._mod.name, crate)
                return False
            raise
        finally:
            con.close()


def ensure_crates(db_path, mods, live_mods, actions_log) -> None:
    """Before Mixxx starts (Mixxx closed): create every allowed live mod's named crates, so
    live writes only ever touch crate_tracks. Each crate created is logged to actions.log."""
    from mixxx_harness.mods import created_line, log_action
    live = [m for m in mods if allowed(m, live_mods)]
    if not live:
        return
    con = db.connect(db_path, write=True)
    made = []
    try:
        with db.write(con):
            for m in live:
                for crate in sorted(m.owns.crates):
                    cid, created = db.ensure_crate(con, crate)
                    if created:
                        made.append((m.name, created_line(crate, cid)))
    finally:
        con.close()
    for name, line in made:  # after the commit: a rolled-back crate is never recorded
        log_action(actions_log, name, line)


def start(db_path, mods, live_mods, switched_off=set, protected=dict, hidden=lambda con: set()) -> tuple[threading.Event, list[threading.Thread]]:
    """Start each allowed live mod's live() in a thread. Set the event to stop them."""
    stop = threading.Event()
    threads = []
    for m in mods:
        if not (allowed(m, live_mods) and hasattr(m, "live")):
            continue

        def body(m=m):
            try:
                m.live(LiveWriter(db_path, m, switched_off, protected, hidden), stop)
            except NotAllowed as e:
                log.warning("live: %s stopped: %s", m.name, e)
            except Exception:  # a broken live mod mustn't touch Mixxx's session
                log.exception("live: %s stopped", m.name)

        t = threading.Thread(target=body, name=f"live-{m.name}", daemon=True)
        t.start()
        threads.append(t)
    return stop, threads
