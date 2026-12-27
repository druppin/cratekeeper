"""The only code that touches mixxxdb.sqlite. Schema facts were checked against Mixxx 2.5.6
(its source and a real library) and are listed in this repo's README; nothing here is from
memory of Mixxx.

Paths are absolute, as Mixxx stores them in track_locations.location.
Every write runs in one transaction and refuses while a Mixxx process exists.
"""
import datetime
import os
import sqlite3
import struct
import subprocess
import sys
from pathlib import Path

VERIFIED_SCHEMAS = {"39"}  # Mixxx 2.5.6; add a version only after checking its schema


class MixxxRunning(RuntimeError):
    pass


class UnverifiedSchema(RuntimeError):
    pass


def schema_version(con) -> str | None:
    """Mixxx keeps it in its own settings table (README, verified 2026-11-13)."""
    row = con.execute("SELECT value FROM settings WHERE name = 'mixxx.schema.version'").fetchone()
    return row[0] if row else None


def mixxx_running() -> bool:
    """Fails closed: if the process list can't be read, this raises rather than say no."""
    if os.name == "nt":
        # Image name mixxx.exe is assumed, not yet checked on a Windows install.
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                             check=True).stdout
        return any(line.split(",")[0].strip('"').lower() == "mixxx.exe" for line in out.splitlines())
    if sys.platform == "darwin":
        # Process name mixxx (Mixxx.app/Contents/MacOS/mixxx) is assumed, not yet checked on a Mac.
        # pgrep exits 0 on a match, 1 on none, anything else on an error: fail closed then.
        code = subprocess.run(["pgrep", "-ix", "mixxx"], capture_output=True).returncode
        if code > 1:
            raise RuntimeError(f"pgrep failed ({code}); can't tell whether Mixxx is running")
        return code == 0
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            if Path(f"/proc/{pid}/comm").read_text().strip().lower() == "mixxx":
                return True
        except OSError:
            continue
    return False


def connect(path: str | Path, write: bool = False) -> sqlite3.Connection:
    if write and mixxx_running():
        raise MixxxRunning("Mixxx is running; close it before changing its database")
    if not Path(path).is_file():
        raise FileNotFoundError(path)
    # isolation_level=None: no implicit transactions; writes go through `with write(con):`.
    # cached_statements=0: a write connection may carry a session's authorizer (mods.Session),
    # which SQLite only consults when a statement is prepared, so nothing may be reused.
    con = sqlite3.connect(f"file:{path}?mode={'rw' if write else 'ro'}", uri=True, isolation_level=None,
                          cached_statements=0 if write else 128)
    con.row_factory = sqlite3.Row
    if write and (version := schema_version(con)) not in VERIFIED_SCHEMAS:
        con.close()
        raise UnverifiedSchema(f"Mixxx schema version {version}, not verified ({sorted(VERIFIED_SCHEMAS)}); refusing to write")
    return con


class _Write:
    """`with write(con):` one transaction, re-checking for Mixxx right before it starts."""

    def __init__(self, con):
        self.con = con

    def __enter__(self):
        if mixxx_running():
            raise MixxxRunning("Mixxx is running; close it before changing its database")
        self.con.execute("BEGIN IMMEDIATE")
        return self.con

    def __exit__(self, exc_type, *_):
        self.con.execute("ROLLBACK" if exc_type else "COMMIT")


write = _Write


def backup(src: str | Path, dest: str | Path) -> Path:
    """Consistent copy through SQLite's backup API (safe even if the DB uses a WAL)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")  # renamed when complete: a killed launch leaves no half backup
    s, d = connect(src), sqlite3.connect(part)
    try:
        s.backup(d)
    finally:
        s.close()
        d.close()
    os.replace(part, dest)
    return dest


def backup_kept(src: str | Path, folder: str | Path, label: str, keep: int = 20) -> Path:
    """backup() into folder as mixxxdb-<time>-<label>.sqlite, keeping the newest `keep`."""
    folder = Path(folder)
    path = backup(src, folder / f"mixxxdb-{datetime.datetime.now():%Y%m%d-%H%M%S}-{label}.sqlite")
    for old in sorted(folder.glob("mixxxdb-*.sqlite"))[:-keep]:
        old.unlink()  # our own DB copies, never music
    return path


# --- reads -------------------------------------------------------------------

def track_id(con, path: str | Path, hidden: bool = False) -> int | None:
    """The library row at `path`; with hidden=True also a hidden (mixxx_deleted) one,
    which still holds the path: track_locations.location is UNIQUE."""
    row = con.execute(
        """SELECT l.id FROM library l JOIN track_locations t ON t.id = l.location
           WHERE t.location = ? AND (? OR l.mixxx_deleted = 0)
           ORDER BY l.mixxx_deleted""", (str(path), hidden)).fetchone()
    return row[0] if row else None


def track_path(con, tid: int) -> str | None:
    row = con.execute(
        "SELECT t.location FROM library l JOIN track_locations t ON t.id = l.location WHERE l.id = ?",
        (tid,)).fetchone()
    return row[0] if row else None


def crate_members(con, crate: str) -> dict[int, str]:
    """{library id: path} of the tracks in `crate` (empty if the crate doesn't exist)."""
    rows = con.execute(
        """SELECT l.id, t.location FROM crates c JOIN crate_tracks ct ON ct.crate_id = c.id
           JOIN library l ON l.id = ct.track_id JOIN track_locations t ON t.id = l.location
           WHERE c.name = ?""", (crate,))
    return {r[0]: r[1] for r in rows}


def hot_cue_counts(con) -> dict[int, int]:
    """{library id: hot cue count} for every track in the library (hot cue = hotcue >= 0)."""
    # One grouped pass: cues has no track_id index, so a per-track subquery scans it once per track.
    rows = con.execute(
        """SELECT l.id, coalesce(c.n, 0) FROM library l
           LEFT JOIN (SELECT track_id, count(*) n FROM cues WHERE hotcue >= 0 GROUP BY track_id) c
             ON c.track_id = l.id
           WHERE l.mixxx_deleted = 0""")
    return dict(rows.fetchall())


def hot_cues(con, tid: int) -> list[tuple[int, float]]:
    """[(cue id, position)] of a track's hot cues. Positions are samples across all
    channels (checked on Mixxx 2.5.6) and can be fractional."""
    rows = con.execute("SELECT id, position FROM cues WHERE track_id = ? AND hotcue >= 0 ORDER BY hotcue", (tid,))
    return [tuple(r) for r in rows]  # tuples: sqlite3.Row never equals a tuple


def audio_format(con, tid: int) -> tuple[int | None, int | None]:
    """(samplerate, channels) Mixxx has stored for the track."""
    row = con.execute("SELECT samplerate, channels FROM library WHERE id = ?", (tid,)).fetchone()
    return tuple(row) if row else (None, None)


def crates_of(con, tid: int) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT c.name FROM crates c JOIN crate_tracks ct ON ct.crate_id = c.id WHERE ct.track_id = ?", (tid,))]


def crates(con) -> list[tuple[int, str, bool, int]]:
    """[(crate id, name, locked, track count)], by name."""
    rows = con.execute("""SELECT c.id, c.name, COALESCE(c.locked, 0),
                            (SELECT count(*) FROM crate_tracks ct WHERE ct.crate_id = c.id)
                          FROM crates c ORDER BY c.name COLLATE NOCASE""")
    return [(r[0], r[1], bool(r[2]), r[3]) for r in rows]


def crate_tracks(con, crate_id: int) -> dict[int, str]:
    """{library id: path} of the tracks in a crate, by id."""
    rows = con.execute("""SELECT l.id, t.location FROM crate_tracks ct JOIN library l ON l.id = ct.track_id
                          JOIN track_locations t ON t.id = l.location WHERE ct.crate_id = ?""", (crate_id,))
    return {r[0]: r[1] for r in rows}


def library_paths(con) -> dict[int, str]:
    """{library id: path} of every track in the library."""
    rows = con.execute("""SELECT l.id, t.location FROM library l JOIN track_locations t ON t.id = l.location
                          WHERE l.mixxx_deleted = 0""")
    return {r[0]: r[1] for r in rows}


def rows_under(con, folder: str) -> dict[int, str]:
    """{library id: path} of visible tracks whose file is inside `folder`."""
    prefix = folder.rstrip("/") + "/"
    rows = con.execute("""SELECT l.id, t.location FROM library l JOIN track_locations t ON t.id = l.location
                          WHERE l.mixxx_deleted = 0 AND substr(t.location, 1, ?) = ?""", (len(prefix), prefix))
    return {r[0]: r[1] for r in rows}


def all_locations(con) -> list[tuple[int, str]]:
    return con.execute("SELECT id, location FROM track_locations ORDER BY id").fetchall()


# --- writes (call inside `with write(con):`) ----------------------------------

def crate_id(con, name: str) -> int | None:
    row = con.execute("SELECT id FROM crates WHERE name = ?", (name,)).fetchone()
    return row[0] if row else None


def ensure_crate(con, name: str) -> tuple[int, bool]:
    """(the crate's id, True if this call created it)."""
    created = con.execute("INSERT OR IGNORE INTO crates (name) VALUES (?)", (name,)).rowcount == 1
    return crate_id(con, name), created


def add_to_crate(con, crate: str, tid: int) -> int | None:
    """Returns the crate's id if this call had to create it, else None."""
    cid, created = ensure_crate(con, crate)
    con.execute("INSERT OR IGNORE INTO crate_tracks (crate_id, track_id) VALUES (?, ?)", (cid, tid))
    return cid if created else None


def delete_crate(con, cid: int) -> int:
    """Delete a crate: its crate_tracks rows, then the crates row. Returns how many tracks it held."""
    n = con.execute("DELETE FROM crate_tracks WHERE crate_id = ?", (cid,)).rowcount
    con.execute("DELETE FROM crates WHERE id = ?", (cid,))
    return n


def remove_from_crate(con, crate: str, tid: int) -> None:
    con.execute("DELETE FROM crate_tracks WHERE track_id = ? AND crate_id = (SELECT id FROM crates WHERE name = ?)",
                (tid, crate))


def empty_crate(con, crate: str, tids) -> None:
    for tid in tids:
        remove_from_crate(con, crate, tid)


METADATA_FIELDS = {"artist", "title", "album", "genre", "year", "comment", "composer", "grouping", "album_artist"}


def update_metadata(con, tid: int, fields: dict) -> None:
    bad = set(fields) - METADATA_FIELDS
    if bad:
        raise ValueError(f"not an editable library field: {sorted(bad)}")
    if fields:
        cols = ", ".join(f"{k} = ?" for k in fields)  # keys are whitelisted above
        con.execute(f"UPDATE library SET {cols} WHERE id = ?", (*fields.values(), tid))


def set_cue_position(con, cue_id: int, position: float) -> None:
    con.execute("UPDATE cues SET position = ? WHERE id = ?", (position, cue_id))


def set_cue_length(con, cue_id: int, length: float) -> None:
    """A cue's length, in samples across all channels like its position (intro, outro, loop)."""
    con.execute("UPDATE cues SET length = ? WHERE id = ?", (length, cue_id))


# --- the beatgrid: library.beats, a protobuf (Mixxx's beats.proto) -----------------------------
# Seen in the library (2026-11-19, Mixxx 2.5.6): BeatGrid-2.0 is field 1 the
# BPM message and field 2 the first Beat; BeatMap-1.0 is field 1 repeated, one Beat each. A Beat's
# field 1 is its position in frames (int32). Every other byte is kept as it is.
_BEAT_FIELD = {"BeatGrid-2.0": 2, "BeatMap-1.0": 1}


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    val = shift = 0
    while True:
        b = buf[i]
        i += 1
        val |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return val, i


def _enc_varint(val: int) -> bytes:
    val &= (1 << 64) - 1  # a negative int32 is a 10-byte varint
    out = bytearray()
    while True:
        b, val = val & 0x7F, val >> 7
        out.append(b | (0x80 if val else 0))
        if not val:
            return bytes(out)


def _pieces(buf: bytes):
    """(field number, wire type, value, the field's raw bytes) of a protobuf message."""
    i = 0
    while i < len(buf):
        start = i
        key, i = _varint(buf, i)
        num, wire = key >> 3, key & 7
        if wire == 0:
            val, i = _varint(buf, i)
        elif wire == 1:
            val, i = buf[i:i + 8], i + 8
        elif wire == 2:
            n, i = _varint(buf, i)
            val, i = buf[i:i + n], i + n
        elif wire == 5:
            val, i = buf[i:i + 4], i + 4
        else:
            raise ValueError(f"protobuf wire type {wire}")
        yield num, wire, val, buf[start:i]


def _signed(v: int) -> int:
    return v - (1 << 64) if v >= 1 << 63 else v


def beat_frames(beats: bytes | None, version: str | None) -> list[int]:
    """The grid's beat positions in frames: the first beat of a BeatGrid, every beat of a BeatMap."""
    field = _BEAT_FIELD.get(version or "")
    if not beats or field is None:
        return []
    return [_signed(v) for num, wire, msg, _ in _pieces(beats) if num == field and wire == 2
            for n, w, v, _ in _pieces(msg) if n == 1 and w == 0]


def map_beat_frames(beats: bytes, version: str, fn) -> bytes:
    """The same grid with every beat position (frames) replaced by round(fn(frames))."""
    field = _BEAT_FIELD.get(version)
    if field is None:
        raise ValueError(f"unknown beats version {version!r}")
    out = bytearray()
    for num, wire, msg, raw in _pieces(beats):
        if num != field or wire != 2:
            out += raw
            continue
        beat = bytearray()
        for n, w, v, r in _pieces(msg):
            beat += _enc_varint(1 << 3) + _enc_varint(round(fn(_signed(v)))) if n == 1 and w == 0 else r
        out += _enc_varint(num << 3 | 2) + _enc_varint(len(beat)) + beat
    return bytes(out)


def set_beats(con, tid: int, beats: bytes) -> None:
    """Replace the track's grid blob, same beats_version. Keep its BPM locked (set_bpm_lock), or a
    beat analysis may replace the grid."""
    con.execute("UPDATE library SET beats = ? WHERE id = ?", (beats, tid))


def set_bpm(con, tid: int, bpm: float) -> None:
    """A BeatGrid-2.0 track's BPM: the grid's BPM message (field 1, a double in its field 1) and
    library.bpm. The first beat stays, so doubling keeps every beat (Mixxx's x2 button).
    Keep it locked (set_bpm_lock), or a beat analysis may replace it."""
    version, beats = con.execute("SELECT beats_version, beats FROM library WHERE id = ?", (tid,)).fetchone()
    if version != "BeatGrid-2.0" or not beats:
        raise ValueError(f"track {tid}: BPM can only be set on a BeatGrid-2.0 grid, not {version!r}")
    msg = bytes([1 << 3 | 1]) + struct.pack("<d", bpm)
    out = bytearray()
    for num, wire, _, raw in _pieces(beats):
        out += _enc_varint(1 << 3 | 2) + _enc_varint(len(msg)) + msg if num == 1 and wire == 2 else raw
    con.execute("UPDATE library SET beats = ?, bpm = ? WHERE id = ?", (bytes(out), bpm, tid))


def add_hot_cues(con, tid: int, cues: list[tuple[float, int, str]]) -> list[int]:
    """Set hot cues 0, 1, ... on a track that has none: (position, color, label) each, positions
    in samples across all channels. Type 1 and length 0, like every hot cue Mixxx wrote in the
    library. Returns the new cue ids."""
    if con.execute("SELECT count(*) FROM cues WHERE track_id = ? AND hotcue >= 0", (tid,)).fetchone()[0]:
        raise ValueError(f"track {tid} already has hot cues")
    return [con.execute("INSERT INTO cues (track_id, type, position, length, hotcue, label, color) "
                        "VALUES (?, 1, ?, 0, ?, ?, ?)", (tid, pos, h, label, color)).lastrowid
            for h, (pos, color, label) in enumerate(cues)]


def set_intro_end(con, tid: int, end: float) -> None:
    """Give the track's intro (type 6) an end, only if it has none. Layout, from the library
    (2026-11-14, Mixxx 2.5.6): start at `position`, end at `position + length`, length 0 = no end."""
    row = con.execute("SELECT id, position, length FROM cues WHERE track_id = ? AND type = 6", (tid,)).fetchall()
    if len(row) != 1:
        raise ValueError(f"track {tid} has {len(row)} intro rows, not 1 (not analysed in Mixxx?)")
    cid, start, length = row[0]
    if length > 0:
        raise ValueError(f"track {tid}'s intro already has an end")
    if not 0 <= start < end:
        raise ValueError(f"track {tid}: intro end {end} isn't after its start {start}")
    con.execute("UPDATE cues SET length = ? WHERE id = ?", (end - start, cid))


def set_outro_start(con, tid: int, start: float) -> None:
    """Give the track's outro (type 7) a start, only if it has none; its end stays. Layout, from the
    library (2026-11-14, Mixxx 2.5.6): no start = `position` -1 with the end in `length`; else
    start `position`, end `position + length`."""
    row = con.execute("SELECT id, position, length FROM cues WHERE track_id = ? AND type = 7", (tid,)).fetchall()
    if len(row) != 1:
        raise ValueError(f"track {tid} has {len(row)} outro rows, not 1 (not analysed in Mixxx?)")
    cid, position, end = row[0]
    if position != -1:
        raise ValueError(f"track {tid}'s outro already has a start")
    if not 0 <= start < end:
        raise ValueError(f"track {tid}: outro start {start} isn't before its end {end}")
    con.execute("UPDATE cues SET position = ?, length = ? WHERE id = ?", (start, end - start, cid))


def set_cue_look(con, cue_id: int, color: int, label: str) -> None:
    """A cue's color (0xRRGGBB) and label; never its position."""
    con.execute("UPDATE cues SET color = ?, label = ? WHERE id = ?", (color, label, cue_id))


def set_bpm_lock(con, tid: int, locked: bool = True) -> None:
    """Mixxx's BPM lock: 1 is what its lock button writes (checked 2026-11-14).
    Beat analysis skips a locked track, so a re-analysis redraws the waveform and ReplayGain
    but keeps the grid."""
    con.execute("UPDATE library SET bpm_lock = ? WHERE id = ?", (int(locked), tid))


def clear_cues(con, tid: int) -> int:
    """Take away a track's hot cues and the end of its intro and the start of its outro (the
    layouts set_intro_end and set_outro_start write, undone), so the track is as if never cued:
    for a file that's now another mix. The main cue and loops stay. Returns the hot cues removed."""
    n = con.execute("DELETE FROM cues WHERE track_id = ? AND hotcue >= 0", (tid,)).rowcount
    con.execute("UPDATE cues SET length = 0 WHERE track_id = ? AND type = 6", (tid,))
    con.execute("UPDATE cues SET length = position + length, position = -1 "
                "WHERE track_id = ? AND type = 7 AND position != -1", (tid,))
    return n


def copy_hot_cues(con, src: int, dst: int, shift: float = 0.0) -> list[tuple[int, int]]:
    """Copy src's hot cues onto dst, moved by `shift` samples. Returns [(src cue id, new id)]."""
    out = []
    for cue in con.execute("SELECT id, type, position, length, hotcue, label, color FROM cues "
                           "WHERE track_id = ? AND hotcue >= 0", (src,)).fetchall():
        cur = con.execute("INSERT INTO cues (track_id, type, position, length, hotcue, label, color) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?)", (dst, cue[1], cue[2] + shift, *cue[3:]))
        out.append((cue[0], cur.lastrowid))
    return out


def move_track(con, tid: int, new_path: str) -> None:
    """Point one track's location at a new file, the way relocate() moved the library:
    the library row, its cues and crates stay."""
    con.execute("UPDATE track_locations SET location = ?, filename = ?, directory = ? "
                "WHERE id = (SELECT location FROM library WHERE id = ?)",
                (new_path, os.path.basename(new_path), os.path.dirname(new_path), tid))
    con.execute("DELETE FROM LibraryHashes WHERE directory_path = ?", (os.path.dirname(new_path),))


def swap_locations(con, a: int, b: int) -> None:
    """Swap two library rows' files. Each row keeps its id, cues, crates, history and
    metadata. Merges a redownload's fresh row (from a rescan) back into the original: the
    original gets the new file, the fresh row the old path, then hide it with remove_track.
    track_locations rows aren't touched, so their UNIQUE paths can't collide."""
    la, lb = (con.execute("SELECT location FROM library WHERE id = ?", (t,)).fetchone()[0] for t in (a, b))
    con.execute("UPDATE library SET location = ? WHERE id = ?", (lb, a))
    con.execute("UPDATE library SET location = ? WHERE id = ?", (la, b))


# --- tracks from another Mixxx 2.5.6 library (Owns.guest_tracks) ------------------------------
# A row is copied as Mixxx wrote it there, minus what belongs to this library: its id and file,
# whether it's hidden, when it was added, and this library's play history.
_NOT_COPIED = {"id", "location", "mixxx_deleted", "datetime_added", "played", "timesplayed", "last_played_at"}
CUE_COLUMNS = ("type", "position", "length", "hotcue", "label", "color")


def track_columns(con) -> list[str]:
    """The library columns a track copied from another library carries."""
    return sorted({r[1] for r in con.execute("PRAGMA table_info(library)")} - _NOT_COPIED)


def _set_track(con, tid: int, row: dict, cues) -> None:
    bad = set(row) - set(track_columns(con))
    bad |= {k for c in cues for k in c if k not in CUE_COLUMNS}
    if bad:
        raise ValueError(f"not a column a copied track may set: {sorted(bad)}")
    cols = ", ".join(f"{k} = ?" for k in row)  # keys are whitelisted above
    con.execute(f"UPDATE library SET mixxx_deleted = 0, played = 0, timesplayed = 0, last_played_at = NULL"
                f"{', ' + cols if row else ''} WHERE id = ?", (*row.values(), tid))
    con.execute("DELETE FROM cues WHERE track_id = ?", (tid,))
    for c in cues:
        con.execute(f"INSERT INTO cues (track_id, {', '.join(c)}) VALUES (?{', ?' * len(c)})", (tid, *c.values()))


def add_track(con, path: str, row: dict, cues=()) -> int:
    """Add the file at `path` (absolute, held by no track_locations row) with library columns `row`
    (track_columns) and cues ({column: value}, CUE_COLUMNS). Returns its library id."""
    loc = con.execute("INSERT INTO track_locations (location, filename, directory, filesize, fs_deleted, "
                      "needs_verification) VALUES (?, ?, ?, ?, 0, 0)",
                      (path, os.path.basename(path), os.path.dirname(path), os.path.getsize(path))).lastrowid
    tid = con.execute("INSERT INTO library (location) VALUES (?)", (loc,)).lastrowid
    _set_track(con, tid, row, cues)
    return tid


def readd_track(con, tid: int, row: dict, cues=()) -> None:
    """Bring a hidden track back, its columns and cues replaced (add_track's, at the same path again)."""
    con.execute("UPDATE track_locations SET filesize = ?, fs_deleted = 0 WHERE id = (SELECT location FROM library WHERE id = ?)",
                (os.path.getsize(track_path(con, tid)), tid))
    _set_track(con, tid, row, cues)


def remove_track(con, tid: int, keep_crates=()) -> None:
    """Hide the track from the library and drop it from every crate but `keep_crates` (ids).
    Cues stay in the DB. Same as Mixxx's own Hide (README, Verified facts), except Mixxx keeps
    crate membership."""
    keep = sorted(keep_crates)
    con.execute(f"DELETE FROM crate_tracks WHERE track_id = ? AND crate_id NOT IN ({','.join('?' * len(keep))})",
                (tid, *keep))
    con.execute("UPDATE library SET mixxx_deleted = 1 WHERE id = ?", (tid,))


def add_hidden(con, path: str) -> int:
    """Give the file at `path` (absolute, held by no track_locations row) a hidden library row, so
    a rescan finds it known and leaves it out (README, Verified facts: the scanner adds with
    unremove=false). For files kept inside the music folder that Mixxx mustn't show. Returns the id."""
    loc = con.execute("INSERT INTO track_locations (location, filename, directory, filesize, fs_deleted, "
                      "needs_verification) VALUES (?, ?, ?, ?, 0, 0)",
                      (path, os.path.basename(path), os.path.dirname(path), os.path.getsize(path))).lastrowid
    return con.execute("INSERT INTO library (location, mixxx_deleted) VALUES (?, 1)", (loc,)).lastrowid


def relocate(con, moves: dict[int, str], old_root: str, new_root: str) -> None:
    """Point track_locations rows at new absolute paths ({location id: new path}) and swap
    the library folder old_root -> new_root. Library ids, crates and cues are untouched."""
    for loc_id, new in moves.items():
        con.execute("UPDATE track_locations SET location = ?, filename = ?, directory = ? WHERE id = ?",
                    (new, os.path.basename(new), os.path.dirname(new), loc_id))
    con.execute("UPDATE directories SET directory = ? WHERE directory = ?", (new_root, old_root))
    # Folder hashes for the old root are stale; dropping them makes the next rescan look again.
    con.execute("DELETE FROM LibraryHashes WHERE directory_path = ? OR directory_path LIKE ?",
                (old_root, old_root.rstrip("/") + "/%"))
