# cratekeeper

A small core that owns all access to [Mixxx](https://mixxx.org)'s `mixxxdb.sqlite` and decides
when writes happen. Everything else plugs in as a mod: a pip package that declares what it owns
(crates, fields, cues) and plans or makes its changes through Cratekeeper, which refuses
anything outside that. Modules: `cratekeeper.db` (the only way into the database),
`cratekeeper.mods` (the mod interface), `cratekeeper.host` (launch, plan, dashboard) and
`cratekeeper.testing` (throwaway test databases).

![The dashboard's Cratekeeper tab: a "Mixxx is closed — safe to launch" status line, one row per mod with its switch, version, description, what it claims and its state (on, live, off), and Cratekeeper version with Check for updates](docs/dashboard.png)

**Status: 0.9.0, pre-1.0.** The mod interface may still change. If something gets in the
way of the mod you're writing, open an issue; changes that would help other mods too get
made before 1.0.

**Mixxx 2.5.6 and 2.6.1.** Writes are allowed only on database schema 39, the one both
use (see Verified facts). Any other schema can be read but
never written (see "What the core promises", 3).

**Platforms:** Linux is tested and in daily use. macOS and Windows testing is still in progress:

- macOS: not supported yet. The check for a running Mixxx reads `/proc`, which macOS doesn't
  have, so every write is refused (safe, but nothing gets applied). The default database path
  is Linux's too; set `mixxx_db` in the config.
- Windows: written for, never run there. The process name (`mixxx.exe`), database location,
  launch lock and notifications are unverified.

## Install

**Using mods with Mixxx?** On Linux, open Mixxx once, close it, then run:

```
curl -LsSf https://github.com/druppin/cratekeeper/releases/latest/download/install.sh | sh
```

It sets up Cratekeeper, its menu entries and one-button updates; [`docs/SETUP.md`](docs/SETUP.md)
has the details, the same steps by hand, and how to add mods. What follows is the plain install,
for mod authors and scripts.

```
pip install "cratekeeper[gui] @ git+https://github.com/druppin/cratekeeper@v0.16.1"
```

Drop `[gui]` if you don't need the dashboard (it pulls in PySide6). Mods pin a tag the same
way. Tests: `uv run python -m unittest discover tests`.

**Mods:** [`MODS.md`](MODS.md) lists the known ones and how to add yours.

Building a mod with an AI coding assistant? Point it at [`AGENTS.md`](AGENTS.md) (also read
as `CLAUDE.md`).

## Running it

```
python -m cratekeeper launch      # back up, apply mods, start Mixxx, apply again on close
python -m cratekeeper plan        # dry run: print what each mod would change
python -m cratekeeper dashboard   # one tab per mod page (needs the gui extra: PySide6)
```

Launching is locked: while one launch runs (mods before, Mixxx, mods after), a second one
is refused with a notification saying what the first is doing, so a double click can't put
two Mixxx instances on one library. The dashboard's Cratekeeper tab shows a running launch's
step, a busy bar and its latest log line. Mixxx doesn't report when its window is up, so
"Opening Mixxx" counts as done after 60 s.

Menu entries (Linux): `desktop/cratekeeper-dashboard.svg` is the dashboard's icon. Copy it
somewhere stable and give a `cratekeeper-dashboard.desktop` entry its full path
(`Icon=/home/you/.local/share/icons/hicolor/scalable/apps/cratekeeper-dashboard.svg`) and an
`Exec` of `python -m cratekeeper dashboard`. A bare `Icon=cratekeeper-dashboard` shows Mixxx's
icon until you log in again if the icon folder is new: KDE scans icon folders only at login, and
a name it can't find falls back by dropping its last `-part`, to `mixxx`.

Config is optional: `~/.config/cratekeeper/config.toml` (or `$CRATEKEEPER_CONFIG`), with
`mixxx_db`, `mixxx_cmd`, `state_dir`, `actions_log`, `backups_kept`, `live_mods` (off: `[]`); defaults are in
`cratekeeper/host.py`. If a mod fails, Mixxx still starts, and the problem goes to the log
(`<state_dir>/host.log`) and a desktop notification. To switch a mod off, untick it on the
dashboard's Cratekeeper tab (saved in `<state_dir>/disabled_mods.json`); it isn't even imported
from the next launch on. A mod that fails to import is skipped with a warning; the others run.
A live mod you untick stops at its next update, while Mixxx runs. The "Crate protection"
and "Playlist protection" tabs (built in, not mods) set protection levels and list deleted ones to restore; see promise 8. If a mod hangs before Mixxx
opens, the dashboard's "Cancel launch" button stops that launch (an unfinished write rolls back);
untick the mod and open Mixxx again.

Updates: if the menu runs Cratekeeper from its own uv project (a `pyproject.toml` named
`cratekeeper-env` that pins Cratekeeper's release tag), the dashboard's "Check for updates"
checks GitHub's latest release of Cratekeeper and of every mod pinned the same way
(`my-mod = { git = "https://github.com/owner/my-mod", tag = "v0.1.0" }` under
`[tool.uv.sources]`), shows their notes, and installs them all at once (swaps the tags, runs
`uv sync`). `python -m cratekeeper add owner/repo` installs a new mod that way (newest release,
via `uv add`) and `remove package-name` uninstalls one; both keep the old files for "Roll back". Mods installed from a local path aren't checked; they run what's checked out. It
refuses while Mixxx or a launch runs. A failed sync puts the old versions back; "Roll back"
undoes the last install. A release reaches the button only once it's a GitHub Release tagged
`vX.Y.Z`, not just a tag.

## What the core promises

Nothing goes in the core that isn't one of these.

1. **Writes happen only while Mixxx is closed.** A write is refused if a `mixxx` process
   exists, checked when connecting and again right before each transaction. Done:
   `cratekeeper.db` (`connect(write=True)`, `write()`). **One exception, live writes**
   (`cratekeeper/live.py`, 2026-11-13): a mod that asks (`Owns(live=True)`) and that you
   allow in the config (`live_mods`) may set which tracks are in crates it names, while Mixxx
   runs. Nothing else. Each update is one short transaction; if Mixxx holds a lock it's skipped,
   never waited on. Live updates are logged to `host.log`, not `actions.log` (they'd flood it).
2. **A backup is taken before writing,** through SQLite's backup API (consistent even with a
   WAL). `db.backup()`; `db.backup_kept()` keeps the newest 20, and the host backs up before every launch.
3. **The schema version is checked; an unverified one means no writes.** Mixxx stores it in
   its own `settings` table: `SELECT value FROM settings WHERE name = 'mixxx.schema.version'`.
   Only 39 (Mixxx 2.5.6 and 2.6.1) is verified. Done: `db.connect(write=True)` refuses any other
   version, or none.
4. **Every change has a dry-run** that shows what would change and writes nothing.
   Done for mods: `mods.run(..., dry_run=True)` and `mods.describe()`.
5. **Destructive actions are logged to `actions.log`.** Done for mods: removals are logged by
   `mods.run()`, and so is every crate Cratekeeper creates, with the mod and the crate's id
   (`suggest-next: create crate '~Suggested next' (id 57)`). That line is the record
   `delete_crate` checks.
6. **Queued changes are applied when Mixxx closes.** Done: `host.launch()` applies every
   mod's plan before Mixxx starts and again after it closes.
7. **Each mod declares what it owns** (crates, fields, track hiding), and the core refuses
   its writes outside that: "one writer per thing", enforced. Done: `mods.Owns`,
   `mods.vet()` (a conflict skips the mods
   involved, with a warning; the rest run), `mods.check()`.
8. **Crates and playlists you protect stay.** On the dashboard's "Crate protection" and
   "Playlist protection" tabs each one gets a level, each including the ones before it:
   - **restore**: if it's deleted (in Mixxx, or outside Cratekeeper), it's put back with its tracks
     before Mixxx next opens, or right after it closes. Logged as `cratekeeper: restore crate ...`.
   - **stay** (crates): no mod may delete it; tracks can still be added and removed, by you
     and by mods.
   - **keep**: no mod may remove tracks from it, delete it or rewrite it live; adding is fine.
     Hiding a track keeps it in the crate.
   - **freeze**: no mod may change it at all.
   - **pin**: its track list as it was when you pinned it is put back every time, even tracks you
     removed in Mixxx yourself, and tracks added are taken out. Lower the level to change it.

   Select any number of rows to change them at once. Each crate says who controls it: you, or
   the mod that manages it (and whether that mod made it, from `actions.log`); crates a mod
   manages are left to that mod and can't be changed there, since only it can write to them.
   It also names any `other_crates` mod that can edit your crates.

   **Hide** (crates): hides a crate from Mixxx until you show it again, and keeps its tracks
   out of every mod's crates. Mixxx ignores `crates.show` (see Verified facts), so
   Cratekeeper parks the crate: out of the library, with its tracks, into
   `<state_dir>/hidden.json`, whenever Mixxx could see it. During each pass (Mixxx closed) it
   puts hidden crates back with the same id, so mods see and edit them as usual (cratesync keeps
   syncing them), then parks them again before Mixxx opens. That costs about 0.01 s and one
   backup per pass; with `backups_kept` at 20, raise it if you want as many launches of
   history while something is hidden. Logged once, as `cratekeeper: hide crate ...` and `show
   crate ... again`, not on every pass. An addition of a hidden crate's track to any other
   crate is left out: in a plan, in a session (the call does nothing), and in a live write,
   which applies from the moment you click Hide, so Suggested next drops them mid-gig.

   **Modes** (Cratekeeper tab): in **performance** mode (the default) the crates you hid are out of
   Mixxx, and so are the crates and playlists mods ask to hide (`performance_hide()`, see
   "Writing a mod"), parked the same way; playlists by `date_created` too, and protection
   follows one whose id Mixxx gave away meanwhile. **Maintenance** mode shows everything, and
   your hidden crates' tracks count for additions again. A switch takes effect at the next
   pass, when Mixxx next opens or closes. Kept in `<state_dir>/mode.json`.

   Playlists get off, restore or pin (mods touch only playlists they made, and at pin not those). Anything unprotected that
   gets deleted waits under "Deleted" on its tab for 30 days: Restore or Let go. How: a
   snapshot of crates and playlists after each mod pass (`<state_dir>/lists.json`), compared
   before the next pass, so a mod's own `delete_crate` never looks like a deletion. Auto DJ
   (`hidden = 1`) and history playlists (`hidden = 2`, which Mixxx prunes itself) are left out.
   Levels are kept by id (`<state_dir>/protection.json`), so renaming in Mixxx keeps them; a
   playlist also by its `date_created`, since Mixxx reuses playlist ids. A restored crate keeps
   its id; a playlist does if the id is free; a name now taken gets " (restored)". A backup is
   taken before anything is put back. A damaged settings file stops the pass and notifies you,
   rather than run unprotected. Done: `cratekeeper/lists.py`, `host.guard_lists()`,
   `mods.check()`, `mods.Session`, `live.LiveWriter`.

Also: every write is one transaction (all or nothing), and tests
use a fixture copy, never the real `mixxxdb.sqlite`.

## Writing a mod

**License for mods:** Cratekeeper is GPL-2.0-or-later, and a mod imports it, so a mod you
share should use a GPL-compatible license (GPL, LGPL, MIT, BSD, Apache-2.0 with GPL-3.0+).
Closed-source mods can't be distributed.

A mod is a pip package that publishes one object through an entry point:

```toml
[project.entry-points."cratekeeper.mods"]
suggest-next = "cratekeeper_suggest_next:mod"
```

The object has `name`, `version`, `owns` and `plan(con)` (`cratekeeper/mods.py`):

```python
from cratekeeper.mods import Change, Owns

class SuggestNext:
    name, version = "suggest-next", "0.1.0"
    owns = Owns(crates=frozenset({"Suggested next"}))  # also: fields=..., tracks=True, new_cues=True

    def plan(self, con):  # con is read-only; return what should change
        return [Change("add_to_crate", 42, crate="Suggested next")]

mod = SuggestNext()
```

`mods.run(db_path, mods.load()[0], backup_dir, actions_log, dry_run=True)` plans every mod and
returns the changes (and warnings) without writing; `dry_run=False` applies them. Before anything is written,
Cratekeeper skips, with a warning, any mods that claim the same crate, field or track hiding,
any mod with a change outside its claim, and any mod whose `plan()` fails. The rest run. Then it takes a backup, applies each mod in one
transaction, and logs removals to `actions.log`. Change kinds: `add_to_crate`,
`remove_from_crate`, `update_metadata`, `remove_track`, `delete_crate`.

**Hiding in performance mode.** An optional `performance_hide(con) -> (crate names, playlist
names)` (read-only `con`, called at the end of each pass) names crates and playlists to keep out
of Mixxx in performance mode; maintenance mode shows them. Only ones the mod owns count: crates
it names or covers by a prefix, playlists under its `playlist_prefixes`; other names are
ignored, so no mod can hide your own crates. Mods still see and edit them during each pass. A
live mod's own crates are never hidden. Names that match nothing are ignored.

**Performance-only crates and playlists.** An optional `performance_only(con) -> (crate names,
playlist names)` names crates and playlists that are for playing only and must never leave this
computer (suggest-next's live "~Suggested next"). Only ones the mod owns count: crates it names
or covers by a prefix, playlists under its `playlist_prefixes`. Mixxx shows them in both modes;
exporting counts as leaving, so an exporting mod (cratekeeper-b2b, rekordbox-export) leaves them
out in either mode. They're recorded at the end of each pass and again at launch, once live crates
exist, in `<state_dir>/performance_only.json`; `host.performance_only(cfg)` returns
`{"crates": {id: mod}, "playlists": {id: mod}}` and may be read while Mixxx runs. A damaged file
raises, so an export stops rather than take them along. A playlist id the user's own playlist
took over meanwhile is left out of an export too: the safe side.

**Deleting crates.** `Change("delete_crate", crate="~Suggested next from House")` (or
`ctx.delete_crate(name, why)` in a session) deletes a crate and its track list, in one
transaction after the backup, logged as a removal. Only while Mixxx is closed: live writes
can't. It's refused unless the mod claims the crate *and* `actions.log` shows this mod created
that very crate (same name, same id). A crate you make by hand, even one with the same name as
a mod's old one, is never the mod's: `crates.id` is AUTOINCREMENT, so ids are never reused.
Crates made before Cratekeeper v0.7.0 have no creation line; at the first run, each existing
crate a mod claims by exact name is recorded as that mod's (`adopt crate ... (id N)`, once).
Exact claims only: the mod could already empty such a crate. A crate matched only by a prefix
is never adopted; delete those by hand in Mixxx.

**Making playlists.** `Owns(playlist_prefixes=frozenset({"B2B · "}))` lets a session mod make
playlists whose names start with a prefix, fill them in order and delete them, while Mixxx is
closed: `ctx.add_to_playlist(name, tid)` appends the track (a playlist may hold one twice). If
no playlist of yours (`hidden = 0`) has that name, it creates one, placed after every other
playlist, logged as `create playlist '<name>' (id N, created '<date_created>')`. Both id and
`date_created` are the record, since `Playlists.id` is reused. Only a playlist that record shows
this mod made can be added to or deleted (`ctx.delete_playlist(name, why)`, logged as a removal),
so one you made by hand under the prefix is refused. So is one that's locked in Mixxx or
protected at pin. Tracks in a crate you hid are left out, as for crates. Auto DJ and history
playlists are never touched. Prefixes that overlap another mod's are a conflict (both skipped).
A mod playlist that comes back at a new id (parked by `performance_hide`, or deleted and put
back, after Mixxx gave its id to another) stays the mod's: Cratekeeper logs
`cratekeeper: move playlist '<name>' (id <new>, created '<date_created>', was <old>)`, and the
record follows it.

For crates whose names you don't know in advance, claim a prefix:
`Owns(crate_prefixes=frozenset({"~Suggested next from "}))` covers every crate whose name
starts with it, for `add_to_crate`, `remove_from_crate` and `delete_crate` while Mixxx is closed.
It doesn't grant live writes, and Cratekeeper doesn't create those crates at launch. A prefix
that covers another mod's crate or prefix is a conflict (both mods skipped), and an
`other_crates` mod loses every crate under another mod's prefix.

`Owns(new_cues=True)` (one mod at most, 2026-11-14: cratekeeper-cue-guess) lets a session mod add hot
cues to a track that has none (`ctx.add_hot_cues`, refused if the track has any) and set any
hot cue's color and label (`ctx.set_cue_look`), never a position. It may also set an intro
end or outro start where none is set (`ctx.set_intro_end`, `ctx.set_outro_start`); one you set is
refused. Intro and outro rows, worked out from the library (2026-11-14): intro type 6, start
`position`, end `position + length` (length 0 = no end); outro type 7, `position` -1 with the end
in `length` when no start is set, else start `position`, end `position + length`. Positions, moving and
copying cues stay with `tracks=True`. Hot cues it writes are type 1 and length 0, like every
hot cue Mixxx writes.

`Owns(crate_tracks=True)` (any number of mods, 2026-12-14: cratekeeper-cue-guess) lets a session mod
work on the tracks in a crate it owns, while they're in it: move and resize their cues and
intro/outro (`ctx.set_cue_position`, `ctx.set_cue_length`), write their beatgrid (`ctx.set_bpm`,
`ctx.set_beats`) and lock their BPM (`ctx.set_bpm_lock`). Never over a locked BPM, and never
unlocking one: a grid you locked stays yours. It isn't exclusive, so it runs beside the one mod
with `tracks=True` (which may do all of this on any track, and hide or move tracks).

`Owns(guest_tracks=True)` (one mod at most, 2026-12-12: cratekeeper-b2b) lets a session mod add
tracks copied from another Mixxx 2.5.6 or 2.6.1 library: `ctx.add_track(path, row, cues)`, with `row` the
library columns `db.track_columns(con)` names (every column but the id, file, hidden flag, date added
and play history) and `cues` dicts of `db.CUE_COLUMNS`. A file another track holds is refused. Each
addition is logged as `add track '<path>' (id N)`; that record is what lets the mod hide the track
later (`ctx.hide_added_track(tid, why)`, like `remove_track`) and add it again at the same path (the
same row comes back). `ctx.added_tracks()` lists them. Checked on Mixxx 2.5.6 (see Verified facts).

A mod can also offer a dashboard page: an optional `page()` method returning a PySide6 widget.

A mod that should update its crates while Mixxx runs (like "Suggested next") sets
`Owns(crates=frozenset({"Suggested next"}), live=True)` and has `live(writer, stop)`: the host
runs it in a thread while Mixxx runs. It loops until `stop.is_set()`, calling
`writer.set_crate("Suggested next", track_ids)`, which returns False when it skipped a busy
moment. You allow it with `live_mods = ["suggest-next"]` in the config. Mixxx shows the new
tracks after you click another crate and back.

A mod whose work is a sequence (read, decide, write, read again: a cue check, say) is a
session mod: instead of `plan(con)` it has `session(ctx)` (`mods.Session`). It reads through
`ctx.con` and writes inside `with ctx.write():` (one transaction each) through `ctx`'s methods,
each checked against what the mod owns: crate membership (`add_to_crate`, `remove_from_crate`,
`empty_crate`), `rename_crate(old, new)` (both names yours; refused if taken, locked in Mixxx, or protected at
keep or above; protection follows the crate), `update_metadata`, `remove_track`, `add_hidden(path)` (a hidden row for a file no track holds, so a
rescan leaves it out), `move_track`, `swap_locations`, cues
(`copy_hot_cues`, `set_cue_position`, `set_cue_length`, `add_hot_cues`, `set_intro_end`, `set_outro_start`,
`set_cue_look`), the beatgrid (`set_beats`, `set_bpm`), `set_bpm_lock`, and its own playlists
(`add_to_playlist`, `delete_playlist`). Plan mods run first, then session mods. To test one, use
`cratekeeper.testing.session()`: a real guarded `Session` on a throwaway database. `ctx.may_write_crate(name)` says whether a crate is
the mod's to change (for showing what it may rename or edit).

## Verified facts

- **Mixxx 2.6.1** (2026-12-29, source compared with 2.5.6, and a 2.6.1 build run on a small test library):
  `res/schema.xml` is identical and `MixxxDb::kRequiredSchemaVersion` is still 39, so a library moves
  between the two versions unchanged. Every fact below was compared with 2.6.1's code; nothing
  Cratekeeper reads or writes changed meaning. What did change:
  - The first start after upgrading repairs `track_locations.directory` (`DirectoryDAO::repairDatabase`)
    to the folder part of `location`. Cratekeeper already writes that, and the statement, run on rows
    from `add_track`, `add_hidden` and `move_track`, changed none.
  - Stem files (`.stem.mp4`) have 4 stereo stems, which Mixxx can count as 8 channels. Their cue
    positions are still 2 samples per frame.
  - With stem support built in, waveforms are stored as `Waveform-6.1`. The old ones are kept but not
    used, so Mixxx draws a track's waveform again when it next analyses or loads it.
  - The temporary `serato_library` and `rekordbox_library` tables, there only while Mixxx runs, gained `key_id`.
  - The same launches through Cratekeeper (hot cues, intro and outro, crates, a hidden crate, a
    guest's tracks and playlist, live crates) left identical tracks, cues, crates and playlists on 2.5.6
    and 2.6.1, from one 2.5.6 library. They also worked on a library 2.6.1 made.
- **Schema version location** (2026-11-13, Mixxx 2.5.6, copied profile `~/mixxx-spike11`):
  table `settings`, rows `mixxx.schema.version = 39`,
  `mixxx.schema.min_compatible_version = 3`, `mixxx.schema.last_used_version = 39`.
  `PRAGMA user_version` is 0, so Mixxx doesn't use it.
- **Hiding a track** (2026-11-16, Mixxx 2.5.6 source: `TrackDAO::hideTracks`,
  `LibraryScanner::addNewTrack`, `PlaylistTableModel`, `CrateTableModel`): Mixxx's own Hide is
  `UPDATE library SET mixxx_deleted=1`, which is what `remove_track` does. A library rescan
  doesn't un-hide (the scanner adds with `unremove=false`); only adding the file again by hand
  does. Mixxx drops hidden tracks from a playlist when it opens that playlist. One difference
  on purpose: Mixxx keeps a hidden track's crate membership (it returns on unhide);
  `remove_track` deletes it, and logs that as destructive.
- **Playlists** (2026-11-29, a copy of a real 2.5.6 library): `hidden = 0` are yours, `hidden = 1`
  is the one Auto DJ playlist, `hidden = 2` are history playlists (132 there, one per session).
  Mixxx set `date_created` on every playlist, all distinct, so id plus `date_created` tells a
  playlist apart from a later one that reused its id (`Playlists.id` has no AUTOINCREMENT).
  `mixxx.cfg` has `history_min_tracks_to_keep`: Mixxx prunes short history playlists itself.
  `crates.id` is AUTOINCREMENT (`sqlite_sequence` row `crates`), so crate ids are never reused.
- **A playlist a mod makes** (2026-12-23, dev launch of Mixxx 2.5.6, `~/mixxx-dev`):
  `ctx.add_to_playlist` wrote `Playlists` (hidden 0, position max + 1, `date_created` and
  `date_modified` from SQLite's `datetime('now')`, UTC like Mixxx's own, locked 0) and
  `PlaylistTracks` positions 1..n. Mixxx showed it in the sidebar with its tracks in that
  order, and after Mixxx opened and closed every row was unchanged (Mixxx left `date_modified`
  as it was). Mixxx's own playlists there have position = id and `date_created` in the same
  `YYYY-MM-DD HH:MM:SS` form. Mixxx also keeps a `historyPlaceholder` playlist (`hidden = -1`)
  while it runs; it was gone after close, and its id was free to reuse.
- **`crates.show` does nothing** (2026-11-29, dev launch of Mixxx 2.5.6): a crate with
  `show = 0` still appears in the sidebar, and Mixxx leaves the value as it is on close.
- **Cue positions** are 2 samples per frame whatever the file's channels (mono too), and can be
  fractional (2026-12-29, 2.5.6 and 2.6.1 source: `FramePos::toEngineSamplePos`, `CueDAO::saveCue`;
  a hot cue written at 10 s in a mono file opened at 0:10.00 in 2.6.1).
  Don't multiply by `library.channels`: it is the file's own count, 1 for mono. Hot cues Mixxx writes are type 1 with length 0.
- **BPM lock**: `library.bpm_lock = 1` is what Mixxx's lock button writes (2026-11-14). Beat
  analysis skips a locked track.
- **Beatgrid** (2026-11-19): `library.beats` is a protobuf (Mixxx's `beats.proto`).
  BeatGrid-2.0: field 1 the BPM message, field 2 the first beat. BeatMap-1.0: field 1
  repeated, one beat each. A beat's field 1 is its position in frames (int32).

- **Tracks added from outside** (2026-12-23, dev launch of Mixxx 2.5.6, cratekeeper-b2b with a USB
  stick): `db.add_track` writes a `track_locations` row (fs_deleted 0, needs_verification 0) and a
  `library` row copied from another 2.5.6 library. Mixxx shows and plays such a track from the stick,
  outside its music folders, with its cues and beatgrid, and doesn't mark it missing at startup.
  It makes the waveforms itself (`track_analysis` rows) when the track is played; they're kept while
  the track is hidden and reused when it comes back.

## License

Copyright (C) 2026 druppin. Same license as Mixxx: free software under the GNU General Public
License as published by the Free Software Foundation, either version 2 of the License or (at
your option) any later version. It comes with no warranty. The full text is in `LICENSE`.
