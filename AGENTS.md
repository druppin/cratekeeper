# Context for AI coding assistants

Read this before writing a mod for cratekeeper or changing Cratekeeper itself. README.md
has the full detail; this is what you need to get it right the first time.

## What this is

Cratekeeper owns every read and write of Mixxx's `mixxxdb.sqlite`. Mods are pip packages
that plug in through an entry point, say what they own, and change the library only through
Cratekeeper, which refuses anything outside what a mod claims.

## Hard rules

- **Never open `mixxxdb.sqlite` yourself** (no `sqlite3.connect` on the real database, no
  raw SQL writes). Read through the `con` Cratekeeper hands you; write through `Change`s or
  `ctx` methods.
- **Never write while Mixxx runs.** Cratekeeper enforces this. The only exception is a live
  mod (`Owns(live=True)`, allowed in the user's config), and it may only set which tracks
  are in its own named crates.
- **Mixxx 2.5.6 and 2.6.1 only (schema 39).** `cratekeeper/schema_39.sql` is the schema. Don't
  guess column names or meanings from other Mixxx versions or from memory; check that file
  and the "Verified facts" section of README.md.
- **Crates the user protects are off limits**, whatever you claim (README, promise 8): at
  `stay` no deleting; at `keep` no removing, deleting or live rewriting; at `freeze` or `pin`
  no change at all.
  Expect those writes to be refused; don't retry them. Write only to playlists your mod made
  (`Owns(playlist_prefixes=...)`, `ctx.add_to_playlist`, `ctx.delete_playlist`); never Auto DJ or
  history, and at `pin` not even your own.
  Crates the user hid are in the library while your plan or session runs (edit them as
  usual), but out of it while Mixxx runs. Their tracks are left out of every addition to
  another crate (yours included, silently); don't work around that.
- **Claim exactly what you change** in `Owns`. A change outside the claim makes Cratekeeper
  skip your whole mod. `other_crates`, `tracks` and `new_cues` may be claimed by one mod at
  most, so don't claim them unless you need them.
- **Tests never touch the real database.** Use `cratekeeper.testing`.
- **License:** Cratekeeper is GPL-2.0-or-later and mods import it, so give a mod a
  GPL-compatible license (GPL, LGPL, MIT, BSD; Apache-2.0 only with GPL-3.0+). Never
  propose a proprietary license for a mod that will be shared.

## Mod shapes

Every mod has `name`, `version`, `owns` (`mods.Owns`) and one of:

- `plan(con) -> list[Change]`: read-only planning; Cratekeeper applies the changes.
  Kinds: `add_to_crate`, `remove_from_crate`, `update_metadata`, `remove_track`, `delete_crate`.
  `delete_crate` works only on a crate the mod claims and that `actions.log` shows Cratekeeper
  created for it (README, "Deleting crates"). For crates named at run time, claim a prefix:
  `Owns(crate_prefixes=...)`, never live.
  `Owns(guest_tracks=True)` (one mod at most) adds tracks from another library: `ctx.add_track`,
  and later `ctx.hide_added_track` on those only.
  Playlists named at run time: `Owns(playlist_prefixes=...)`, then in a session
  `ctx.add_to_playlist(name, tid)` (appends; creates it on first use) and `ctx.delete_playlist(name, why)`,
  only on playlists `actions.log` shows this mod created (id and `date_created`, since ids are reused).
- `session(ctx)`: for read, decide, write, read again. Read via `ctx.con`; write inside
  `with ctx.write():` through `ctx` methods (see `mods.Session` in `cratekeeper/mods.py`).
- Optional `live(writer, stop)`: runs in a thread while Mixxx runs;
  `writer.set_crate(name, track_ids)`; loop until `stop.is_set()`.
- Optional `page()`: a PySide6 widget for the dashboard.
- Optional `performance_hide(con) -> (crate names, playlist names)`: of what the mod owns, kept
  out of Mixxx in performance mode, shown in maintenance mode (the user switches on the
  dashboard). Names it doesn't own are ignored.
- Optional `performance_only(con) -> (crate names, playlist names)`: of what the mod owns, the
  ones for playing only (e.g. a live "~Suggested next"). Shown in Mixxx in both modes; exports
  must leave them out. An exporting mod reads `host.performance_only(cfg)` ->
  `{"crates": {id: mod}, "playlists": {id: mod}}` (fine while Mixxx runs) and skips those ids.

Publish it:

```toml
[project.entry-points."cratekeeper.mods"]
my-mod = "my_package:mod"
```

## Units that trip people up

- Cue positions and lengths are **2 samples per frame, whatever the file's channels** (mono and
  8-channel stem files too) and may be fractional. Never multiply by `library.channels`.
- Beat positions in `library.beats` are **frames**.
- Intro/outro cue encoding is spelled out in README.md ("Writing a mod"). Use
  `ctx.set_intro_end` / `ctx.set_outro_start` rather than writing cue rows.

## Testing a mod

```python
from unittest import mock
from cratekeeper import db, testing

testing.make_db(path, [("/music/a.mp3", 4), ("/music/b.mp3", 0)], "/music")  # (path, hot cues)
with mock.patch.object(db, "mixxx_running", return_value=False):
    with testing.session(path, my_mod) as ctx:
        my_mod.session(ctx)
```

For plan mods: `mods.run(path, [my_mod], backup_dir, actions_log, dry_run=True)` returns the
changes and warnings without writing. On a real library, `python -m cratekeeper plan` is
the dry run.

## Publishing a mod

When a mod is ready to share: give its repo the `cratekeeper-mod` GitHub topic, pin a
Cratekeeper tag rather than `main`, and open a pull request adding a row to `MODS.md` (its
checklist is the bar). Before claiming `tracks`, `new_cues` or `other_crates`, check
`MODS.md` for mods that already claim them; two such mods can't be installed together.

## When the interface doesn't fit

Don't work around Cratekeeper (no direct SQL, no claiming more than you need to get past a
check). The interface is pre-1.0 so it can change for real needs: open an issue at
https://github.com/druppin/cratekeeper/issues saying what the mod needs to do and which
table or column it touches.

## Changing Cratekeeper itself

- Tests: `uv run python -m unittest discover tests`; they must pass.
- Release with `scripts/release.sh X.Y.Z "title"` after writing its CHANGELOG.md section: it bumps the
  version the docs pin, tags, pushes and makes the GitHub Release.
- Every Mixxx fact in the code must be verified on Mixxx 2.5.6 and 2.6.1 (source or a real library) and
  recorded in README.md's "Verified facts", with the date.
- Keep the eight promises in README.md ("What the core promises"); nothing else goes in the core.
- Platform: Linux only so far. macOS and Windows testing is still in progress.
