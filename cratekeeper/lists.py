"""Crates and playlists: protection levels, snapshots, and putting back what went missing
(README, promise 8).

Levels, each including the ones before it:
  off      nothing; if deleted, it goes on the dashboard's "Deleted" list to restore by hand
  restore  if deleted, it's brought back before Mixxx next opens (or right after it closes)
  stay     no mod may delete it; tracks can still be added and removed (crates only)
  keep     mods may only add tracks: no removing, deleting or live rewrites
  freeze   mods may not change it at all
  pin      its track list as it was when you pinned it is put back each time, even tracks you
           removed in Mixxx yourself (and tracks added are taken out). Lower the level to change it.
Playlists: only off, restore and pin apply; mods touch only playlists they made, and at pin not those.

Snapshots (crates, crate_tracks, and playlists with hidden = 0: not Auto DJ, 1, nor history, 2,
which Mixxx prunes itself) are taken after each mod pass; deletions are looked for before the
next one. So a mod's own delete_crate never looks like a deletion: it happens inside a pass.

A restored crate keeps its old id: crates.id is AUTOINCREMENT, so it's never reused. Playlist
ids are reused (no AUTOINCREMENT: delete your newest playlist and the next one gets its id), so
a playlist is known by its id *and* date_created, which Mixxx sets on every playlist (seen on a
library copy, 2026-11-29); a protection entry keeps date_created too. A restored playlist keeps
its id if it's free. A name now taken gets " (restored)". Tracks no longer in the library
are dropped.
"""
import datetime
import json
import os
from pathlib import Path

LEVELS = ("off", "restore", "stay", "keep", "freeze", "pin")
PLAYLIST_LEVELS = ("off", "restore", "pin")
KEEP_DELETED_DAYS = 30


def at_least(level: str | None, floor: str) -> bool:
    return LEVELS.index(level or "off") >= LEVELS.index(floor)


# --- reading -----------------------------------------------------------------------------------

def crate_tracks(con, cid: int) -> list[int]:
    return [r[0] for r in con.execute("SELECT track_id FROM crate_tracks WHERE crate_id = ? ORDER BY track_id", (cid,))]


def playlist_tracks(con, pid: int) -> list[list]:
    """[[track id, position, date added]] in playlist order."""
    return [list(r) for r in con.execute("SELECT track_id, position, pl_datetime_added FROM PlaylistTracks "
                                         "WHERE playlist_id = ? ORDER BY position, id", (pid,))]


def snapshot(con) -> dict:
    """{"crates": {id: {...}}, "playlists": {id: {...}}}; ids as strings (JSON keys)."""
    crates = {str(r[0]): {"name": r[1], "show": r[2], "locked": r[3], "autodj_source": r[4], "tracks": []}
              for r in con.execute("SELECT id, name, show, locked, autodj_source FROM crates")}
    for cid, tid in con.execute("SELECT crate_id, track_id FROM crate_tracks ORDER BY crate_id, track_id"):
        if str(cid) in crates:
            crates[str(cid)]["tracks"].append(tid)
    playlists = {str(r[0]): {"name": r[1], "position": r[2], "date_created": r[3], "date_modified": r[4],
                             "locked": r[5], "tracks": []}
                 for r in con.execute("SELECT id, name, position, date_created, date_modified, locked "
                                      "FROM Playlists WHERE hidden = 0")}
    for pid, *row in con.execute("SELECT playlist_id, track_id, position, pl_datetime_added FROM PlaylistTracks "
                                 "ORDER BY playlist_id, position, id"):
        if str(pid) in playlists:
            playlists[str(pid)]["tracks"].append(row)
    return {"crates": crates, "playlists": playlists}


def gone(before: dict, now: dict) -> list[tuple[str, int, dict]]:
    """[(kind, id, what it was)] for each crate or playlist in `before` that `now` lacks (a
    playlist at the same id but made at another time is another playlist)."""
    return [(kind[:-1], int(i), data) for kind in ("crates", "playlists")
            for i, data in before.get(kind, {}).items() if not same(kind, data, now.get(kind, {}).get(i))]


def same(kind: str, known: dict | None, item: dict | None) -> bool:
    """Is `item` (now) the crate or playlist `known` describes? Playlists also by date_created."""
    if item is None or known is None:
        return item is known
    return kind == "crates" or known.get("date_created") == item.get("date_created")


# --- writing (inside `with db.write(con):`) -------------------------------------------------------

def _free_name(con, table: str, name: str, hidden: bool = False) -> str:
    where = " AND hidden = 0" if hidden else ""
    candidate, n = name, 1
    while con.execute(f"SELECT 1 FROM {table} WHERE name = ?{where}", (candidate,)).fetchone():
        candidate = f"{name} (restored{'' if n == 1 else f' {n}'})"
        n += 1
    return candidate


def _known(con, ids) -> set[int]:
    ids = list(ids)
    return {r[0] for r in con.execute(f"SELECT id FROM library WHERE id IN ({','.join('?' * len(ids))})", ids)} \
        if ids else set()


def restore_crate(con, cid: int, data: dict) -> tuple[int, str, int]:
    """Put a crate back from its snapshot. Returns (its id, its name, tracks put back)."""
    name = _free_name(con, "crates", data["name"])
    taken = con.execute("SELECT 1 FROM crates WHERE id = ?", (cid,)).fetchone()
    new = con.execute("INSERT INTO crates (id, name, show, locked, autodj_source) VALUES (?, ?, ?, ?, ?)",
                      (None if taken else cid, name, data["show"], data["locked"], data["autodj_source"])).lastrowid
    known = _known(con, data["tracks"])
    tracks = [t for t in data["tracks"] if t in known]
    con.executemany("INSERT OR IGNORE INTO crate_tracks (crate_id, track_id) VALUES (?, ?)", [(new, t) for t in tracks])
    return new, name, len(tracks)


def restore_playlist(con, pid: int, data: dict) -> tuple[int, str, int]:
    name = _free_name(con, "Playlists", data["name"], hidden=True)
    taken = con.execute("SELECT 1 FROM Playlists WHERE id = ?", (pid,)).fetchone()
    new = con.execute("INSERT INTO Playlists (id, name, position, hidden, date_created, date_modified, locked) "
                      "VALUES (?, ?, ?, 0, ?, ?, ?)", (None if taken else pid, name, data["position"],
                                                       data["date_created"], data["date_modified"], data["locked"])).lastrowid
    known = _known(con, (t for t, *_ in data["tracks"]))
    rows = [(new, t, pos, added) for t, pos, added in data["tracks"] if t in known]
    con.executemany("INSERT INTO PlaylistTracks (playlist_id, track_id, position, pl_datetime_added) VALUES (?, ?, ?, ?)",
                    rows)
    return new, name, len(rows)


def park_crate(con, cid: int) -> dict:
    """Take a crate out of the library (hidden on the dashboard) and return what restore_crate()
    needs to put it back. Mixxx 2.5.6 ignores crates.show, so taking it out is the only hiding."""
    row = con.execute("SELECT name, show, locked, autodj_source FROM crates WHERE id = ?", (cid,)).fetchone()
    data = {"name": row[0], "show": row[1], "locked": row[2], "autodj_source": row[3], "tracks": crate_tracks(con, cid)}
    con.execute("DELETE FROM crate_tracks WHERE crate_id = ?", (cid,))
    con.execute("DELETE FROM crates WHERE id = ?", (cid,))
    return data


def park_playlist(con, pid: int) -> dict:
    """Take a playlist out of the library (performance mode) and return what restore_playlist() needs."""
    row = con.execute("SELECT name, position, date_created, date_modified, locked FROM Playlists WHERE id = ?",
                      (pid,)).fetchone()
    data = {"name": row[0], "position": row[1], "date_created": row[2], "date_modified": row[3], "locked": row[4],
            "tracks": playlist_tracks(con, pid)}
    con.execute("DELETE FROM PlaylistTracks WHERE playlist_id = ?", (pid,))
    con.execute("DELETE FROM Playlists WHERE id = ?", (pid,))
    return data


def pin_crate(con, cid: int, tracks: list[int]) -> tuple[int, int]:
    """Make the crate hold exactly `tracks` (those still in the library). Returns (put back, taken out)."""
    want, have = set(tracks) & _known(con, tracks), set(crate_tracks(con, cid))
    con.executemany("INSERT INTO crate_tracks (crate_id, track_id) VALUES (?, ?)", [(cid, t) for t in want - have])
    con.executemany("DELETE FROM crate_tracks WHERE crate_id = ? AND track_id = ?", [(cid, t) for t in have - want])
    return len(want - have), len(have - want)


def pin_playlist(con, pid: int, tracks: list[list]) -> tuple[int, int]:
    """Make the playlist exactly `tracks`, in order. Returns (put back, taken out), by track id."""
    known = _known(con, (t for t, *_ in tracks))
    want = [r for r in tracks if r[0] in known]
    have = playlist_tracks(con, pid)
    if [r[:2] for r in have] == [r[:2] for r in want]:
        return 0, 0
    con.execute("DELETE FROM PlaylistTracks WHERE playlist_id = ?", (pid,))
    con.executemany("INSERT INTO PlaylistTracks (playlist_id, track_id, position, pl_datetime_added) VALUES (?, ?, ?, ?)",
                    [(pid, *r) for r in want])
    w, h = [r[0] for r in want], [r[0] for r in have]
    return sum(1 for t in w if t not in h), sum(1 for t in h if t not in w)


# --- files in the state folder --------------------------------------------------------------------

def read_json(path: Path, default):
    """`default` if the file is missing; a damaged file raises (it guards your data)."""
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default


def write_json(path: Path, value) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value))
    os.replace(tmp, path)


def remember_deleted(path: Path, items: list[tuple[str, int, dict]], now: datetime.datetime | None = None) -> list:
    """Add deletions to the dashboard's list and drop entries older than KEEP_DELETED_DAYS."""
    now = now or datetime.datetime.now()
    kept = [e for e in read_json(path, []) if now - datetime.datetime.fromisoformat(e["noticed"])
            < datetime.timedelta(days=KEEP_DELETED_DAYS)]
    kept += [{"kind": k, "id": i, "data": d, "noticed": now.isoformat(timespec="seconds")} for k, i, d in items]
    write_json(path, kept)
    return kept
