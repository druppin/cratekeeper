# mixxx-harness

A small core that owns all access to Mixxx's `mixxxdb.sqlite` and decides when writes happen.
Everything else plugs in as a mod: cratesync first, later the set builder and
[mixxx-suggest-next](https://github.com/druppin/mixxx-suggest-next). Plan: cratesync's
`docs/restructure.md`. Status (2026-11-16, v0.1.0): steps 2-5 and 8 done; the mod interface
may still change while the set builder becomes mod #2 (step 6). `mixxx_harness.db` (the only way into the database),
`mixxx_harness.mods` (the mod interface), `mixxx_harness.host` (launch, plan, dashboard) and
`mixxx_harness.testing` (throwaway test databases). Tests: `uv run python -m unittest discover tests`.

## Running it

```
python -m mixxx_harness launch      # back up, apply mods, start Mixxx, apply again on close
python -m mixxx_harness plan        # dry run: print what each mod would change
python -m mixxx_harness dashboard   # one tab per mod page (needs the gui extra: PySide6)
```

Launching is locked: while one launch runs (mods before, Mixxx, mods after), a second one
is refused with a notification saying what the first is doing, so a double click can't put
two Mixxx instances on one library. The dashboard's Harness tab shows a running launch's
step, a busy bar and its latest log line. Mixxx doesn't report when its window is up, so
"Opening Mixxx" counts as done after 60 s.

Menu entries (Linux): `desktop/mixxx-harness-dashboard.svg` is the dashboard's icon. Copy it
somewhere stable and give a `mixxx-harness-dashboard.desktop` entry its full path
(`Icon=/home/you/.local/share/icons/hicolor/scalable/apps/mixxx-harness-dashboard.svg`) and an
`Exec` of `python -m mixxx_harness dashboard`. A bare `Icon=mixxx-harness-dashboard` shows Mixxx's
icon until you log in again if the icon folder is new: KDE scans icon folders only at login, and
a name it can't find falls back by dropping its last `-part`, to `mixxx`.

Windows: written for, never run there. The process name (`mixxx.exe`), database location,
launch lock and notifications are unverified.

Config is optional: `~/.config/mixxx-harness/config.toml` (or `$MIXXX_HARNESS_CONFIG`), with
`mixxx_db`, `mixxx_cmd`, `state_dir`, `actions_log`, `backups_kept`, `live_mods` (off: `[]`); defaults are in
`mixxx_harness/host.py`. If a mod fails, Mixxx still starts, and the problem goes to the log
(`<state_dir>/host.log`) and a desktop notification.

## What the core promises

Nothing goes in the core that isn't one of these.

1. **Writes happen only while Mixxx is closed.** A write is refused if a `mixxx` process
   exists, checked when connecting and again right before each transaction. Done:
   `mixxx_harness.db` (`connect(write=True)`, `write()`). **One exception, live writes**
   (`mixxx_harness/live.py`, 2026-11-13): a mod that asks (`Owns(live=True)`) and that you
   allow in the config (`live_mods`) may set which tracks are in crates it names, while Mixxx
   runs. Nothing else. Each update is one short transaction; if Mixxx holds a lock it's skipped,
   never waited on. Live updates are logged to `host.log`, not `actions.log` (they'd flood it).
2. **A backup is taken before writing,** through SQLite's backup API (consistent even with a
   WAL). `db.backup()`; `db.backup_kept()` keeps the newest 20, and the host backs up before every launch.
3. **The schema version is checked; an unverified one means no writes.** Mixxx stores it in
   its own `settings` table: `SELECT value FROM settings WHERE name = 'mixxx.schema.version'`.
   Only 39 (Mixxx 2.5.6) is verified. Done: `db.connect(write=True)` refuses any other
   version, or none.
4. **Every change has a dry-run** that shows what would change and writes nothing.
   Done for mods: `mods.run(..., dry_run=True)` and `mods.describe()`.
5. **Destructive actions are logged to `actions.log`.** Done for mods: removals are logged by
   `mods.run()`; cratesync's own code still uses its `common/actions.py`.
6. **Queued changes are applied when Mixxx closes.** Done: `host.launch()` applies every
   mod's plan before Mixxx starts and again after it closes.
7. **Each mod declares what it owns** (crates, fields, track hiding), and the core refuses
   its writes outside that: "one writer per thing", enforced. Done: `mods.Owns`,
   `mods.vet()` (a conflict skips the mods
   involved, with a warning; the rest run), `mods.check()`.

Also kept from cratesync's rules: every write is one transaction (all or nothing), and tests
use a fixture copy, never the real `mixxxdb.sqlite`.

## Writing a mod

A mod is a pip package that publishes one object through an entry point:

```toml
[project.entry-points."mixxx_harness.mods"]
suggest-next = "mixxx_suggest_next:mod"
```

The object has `name`, `version`, `owns` and `plan(con)` (`mixxx_harness/mods.py`):

```python
from mixxx_harness.mods import Change, Owns

class SuggestNext:
    name, version = "suggest-next", "0.1.0"
    owns = Owns(crates=frozenset({"Suggested next"}))  # also: fields=..., tracks=True, new_cues=True

    def plan(self, con):  # con is read-only; return what should change
        return [Change("add_to_crate", 42, crate="Suggested next")]

mod = SuggestNext()
```

`mods.run(db_path, mods.load()[0], backup_dir, actions_log, dry_run=True)` plans every mod and
returns the changes (and warnings) without writing; `dry_run=False` applies them. Before anything is written,
the harness skips, with a warning, any mods that claim the same crate, field or track hiding,
any mod with a change outside its claim, and any mod whose `plan()` fails. The rest run. Then it takes a backup, applies each mod in one
transaction, and logs removals to `actions.log`. Change kinds: `add_to_crate`,
`remove_from_crate`, `update_metadata`, `remove_track`.

`Owns(new_cues=True)` (one mod at most, 2026-11-14: mixxx-cue-guess) lets a session mod add hot
cues to a track that has none (`ctx.add_hot_cues`, refused if the track has any) and set any
hot cue's color and label (`ctx.set_cue_look`), never a position. It may also set an intro
end or outro start where none is set (`ctx.set_intro_end`, `ctx.set_outro_start`); one you set is
refused. Intro and outro rows, worked out from the library (2026-11-14): intro type 6, start
`position`, end `position + length` (length 0 = no end); outro type 7, `position` -1 with the end
in `length` when no start is set, else start `position`, end `position + length`. Positions, moving and
copying cues stay with `tracks=True`. Hot cues it writes are type 1 and length 0, like every
hot cue in the library (cratesync findings, spike 1); cratesync's cue check has inserted
cue rows this way since Phase 6.

A mod can also offer a dashboard page: an optional `page()` method returning a PySide6 widget.

A mod that should update its crates while Mixxx runs (like "Suggested next") sets
`Owns(crates=frozenset({"Suggested next"}), live=True)` and has `live(writer, stop)`: the host
runs it in a thread while Mixxx runs. It loops until `stop.is_set()`, calling
`writer.set_crate("Suggested next", track_ids)`, which returns False when it skipped a busy
moment. You allow it with `live_mods = ["suggest-next"]` in the config. Mixxx shows the new
tracks after you click another crate and back.

A mod whose work is a sequence (read, decide, write, read again: cratesync's cue check) is a
session mod: instead of `plan(con)` it has `session(ctx)` (`mods.Session`). It reads through
`ctx.con` and writes inside `with ctx.write():` (one transaction each) through `ctx`'s methods,
each checked against what the mod owns: crate membership (`add_to_crate`, `remove_from_crate`,
`empty_crate`), `update_metadata`, `remove_track`, `move_track`, `swap_locations`, cues
(`copy_hot_cues`, `set_cue_position`, `add_hot_cues`, `set_intro_end`, `set_outro_start`,
`set_cue_look`), the beatgrid (`set_beats`, `set_bpm`) and `set_bpm_lock`. Plan mods run first, then session mods. To test one, use
`mixxx_harness.testing.session()`: a real guarded `Session` on a throwaway database.

## Verified facts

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
- Everything else about Mixxx: cratesync's `docs/findings.md` and mixxx-suggest-next's
  `docs/findings.md`.
