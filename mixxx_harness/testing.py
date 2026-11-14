"""Throwaway Mixxx databases for tests, built from the verified schema. Never the real one."""
import os
from contextlib import contextmanager
import sqlite3
from importlib.resources import files
from pathlib import Path

SCHEMA = files("mixxx_harness") / "schema_39.sql"


def make_db(path: str | Path, tracks: list[tuple[str, int]], root: str) -> None:
    """tracks: (absolute path, hot cue count). Library id i+1 sits at location id i+1."""
    con = sqlite3.connect(path)
    con.executescript(SCHEMA.read_text())
    con.execute("INSERT INTO directories VALUES (?)", (root,))
    con.execute("INSERT INTO LibraryHashes (directory_path, hash, directory_deleted) VALUES (?, 1, 0)", (root,))
    for i, (p, cues) in enumerate(tracks, 1):
        con.execute("INSERT INTO track_locations (id, location, filename, directory, filesize, fs_deleted,"
                    " needs_verification) VALUES (?, ?, ?, ?, 1, 0, 0)", (i, p, os.path.basename(p), os.path.dirname(p)))
        con.execute("INSERT INTO library (id, artist, title, location, mixxx_deleted) VALUES (?, 'A', ?, ?, 0)",
                    (i, Path(p).stem, i))
        for h in range(cues):
            con.execute("INSERT INTO cues (track_id, type, position, hotcue) VALUES (?, 1, ?, ?)", (i, h * 1000.5, h))
        con.execute("INSERT INTO cues (track_id, type, position, hotcue) VALUES (?, 2, 0, -1)", (i,))  # not a hot cue
    con.commit()
    con.close()


@contextmanager
def session(path: str | Path, mod, when: str = "before", dry_run: bool = False,
            others: set[str] = frozenset(), actions_log: str | Path | None = None):
    """A real mods.Session on a test database, for testing a session mod's code piece by piece.
    `others`: crate names other mods claim. The Mixxx-running check is the caller's to mock."""
    from mixxx_harness import db, mods
    con = db.connect(path, write=True)
    try:
        yield mods.Session(con, mod, set(others), when, dry_run, Path(path),
                           Path(actions_log or Path(path).with_name("actions.log")))
    finally:
        con.close()
