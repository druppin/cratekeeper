"""Live writes: the one exception to "write only while Mixxx is closed" (cratesync's
docs/restructure.md, step 8; spike 11 in mixxx-suggest-next's findings showed it works).

Only for a mod that asks (Owns(live=True)) AND that you allow by name in the harness config
(live_mods = ["suggest-next"]). Such a mod may only set which tracks are in crates it names
in Owns.crates, and, if it owns track colours (Owns.track_colors), set library.color; no
other table, row or column. Each update is one short transaction that never waits:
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

log = logging.getLogger("mixxx_harness.live")


class NotAllowed(PermissionError):
    pass


def allowed(mod, live_mods) -> bool:
    return bool(getattr(mod.owns, "live", False)) and mod.name in set(live_mods)


class LiveWriter:
    """What a live mod gets: read(), set_crate() on its own named crates only, and
    set_colors() if it owns track colours."""

    def __init__(self, db_path: str | Path, mod):
        self._db_path, self._mod = Path(db_path), mod

    def read(self) -> sqlite3.Connection:
        """A read-only connection; the mod closes it. timeout=0: a lock skips, never waits."""
        con = db.connect(self._db_path)
        con.execute("PRAGMA busy_timeout = 0")
        return con

    def set_crate(self, crate: str, track_ids) -> bool:
        """Make `crate` hold exactly `track_ids` (unknown or deleted ids are dropped). True
        if written; False if skipped because the database was busy."""
        if crate not in self._mod.owns.crates:
            raise NotAllowed(f"{self._mod.name}: crate {crate!r} isn't one it names")

        def body(con):
            row = con.execute("SELECT id FROM crates WHERE name = ?", (crate,)).fetchone()
            if row is None:
                raise NotAllowed(f"crate {crate!r} doesn't exist; the host creates it before Mixxx starts")
            ids = list(dict.fromkeys(int(t) for t in track_ids))
            known = {r[0] for r in con.execute(
                f"SELECT id FROM library WHERE mixxx_deleted = 0 AND id IN ({','.join('?' * len(ids))})", ids)} \
                if ids else set()
            con.execute("DELETE FROM crate_tracks WHERE crate_id = ?", (row[0],))
            con.executemany("INSERT INTO crate_tracks (crate_id, track_id) VALUES (?, ?)",
                            [(row[0], t) for t in ids if t in known])
            return f"set crate {crate!r} to {len(known)} track(s)"

        return self._write(f"an update of {crate!r}", body)

    def set_colors(self, colors: dict) -> bool:
        """Set each track's colour: {track id: 0xRRGGBB, or None for no colour}. Only
        library.color, nothing else. True if written; False if skipped (database busy)."""
        if not self._mod.owns.track_colors:
            raise NotAllowed(f"{self._mod.name}: doesn't own track colours")
        rows = [(None if c is None else int(c), int(t)) for t, c in colors.items()]
        if any(c is not None and not 0 <= c <= 0xFFFFFF for c, _ in rows):
            raise ValueError("a colour must be 0xRRGGBB or None")

        def body(con):
            con.executemany("UPDATE library SET color = ? WHERE id = ?", rows)
            return f"set {len(rows)} track colour(s)"

        return self._write("a colour update", body)

    def _write(self, what: str, body) -> bool:
        """body(con) in one transaction that never waits on Mixxx."""
        # timeout=0: never wait on Mixxx. Not db.connect(): that refuses while Mixxx runs,
        # which is the point of this module; the schema check is repeated below instead.
        con = sqlite3.connect(f"file:{self._db_path}?mode=rw", uri=True, isolation_level=None,
                              timeout=0, cached_statements=0)
        try:
            if db.schema_version(con) not in db.VERIFIED_SCHEMAS:
                raise db.UnverifiedSchema("unverified Mixxx schema; no live writes")
            con.execute("BEGIN IMMEDIATE")
            try:
                done = body(con)
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
            log.info("live: %s %s", self._mod.name, done)
            return True
        except sqlite3.OperationalError as e:
            if "locked" in str(e) or "busy" in str(e):
                log.info("live: %s skipped %s (database busy)", self._mod.name, what)
                return False
            raise
        finally:
            con.close()


def ensure_crates(db_path, mods, live_mods) -> None:
    """Before Mixxx starts (Mixxx closed): create every allowed live mod's named crates, so
    live writes only ever touch crate_tracks."""
    live = [m for m in mods if allowed(m, live_mods)]
    if not live:
        return
    con = db.connect(db_path, write=True)
    try:
        with db.write(con):
            for m in live:
                for crate in m.owns.crates:
                    db.ensure_crate(con, crate)
    finally:
        con.close()


def start(db_path, mods, live_mods) -> tuple[threading.Event, list[threading.Thread]]:
    """Start each allowed live mod's live() in a thread. Set the event to stop them."""
    stop = threading.Event()
    threads = []
    for m in mods:
        if not (allowed(m, live_mods) and hasattr(m, "live")):
            continue

        def body(m=m):
            try:
                m.live(LiveWriter(db_path, m), stop)
            except Exception:  # a broken live mod mustn't touch Mixxx's session
                log.exception("live: %s stopped", m.name)

        t = threading.Thread(target=body, name=f"live-{m.name}", daemon=True)
        t.start()
        threads.append(t)
    return stop, threads
