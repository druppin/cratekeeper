# Context for AI coding assistants

Read this before writing a mod for mixxx-harness or changing the harness itself. README.md
has the full detail; this is what you need to get it right the first time.

## What this is

mixxx-harness owns every read and write of Mixxx's `mixxxdb.sqlite`. Mods are pip packages
that plug in through an entry point, say what they own, and change the library only through
the harness. The harness refuses anything outside what a mod claims.

## Hard rules

- **Never open `mixxxdb.sqlite` yourself** (no `sqlite3.connect` on the real database, no
  raw SQL writes). Read through the `con` the harness hands you; write through `Change`s or
  `ctx` methods.
- **Never write while Mixxx runs.** The harness enforces this. The only exception is a live
  mod (`Owns(live=True)`, allowed in the user's config), and it may only set which tracks
  are in its own named crates.
- **Mixxx 2.5.6 only (schema 39).** `mixxx_harness/schema_39.sql` is the schema. Don't
  guess column names or meanings from other Mixxx versions or from memory; check that file
  and the "Verified facts" section of README.md.
- **Crates the user protects are off limits**, whatever you claim (README, promise 8): at
  `stay` no deleting; at `keep` no removing, deleting or live rewriting; at `freeze` or `pin`
  no change at all.
  Expect those writes to be refused; don't retry them. Never write to playlists.
  Crates the user hid are in the library while your plan or session runs (edit them as
  usual), but out of it while Mixxx runs. Their tracks are left out of every addition to
  another crate (yours included, silently); don't work around that.
- **Claim exactly what you change** in `Owns`. A change outside the claim makes the harness
  skip your whole mod. `other_crates`, `tracks` and `new_cues` may be claimed by one mod at
  most, so don't claim them unless you need them.
- **Tests never touch the real database.** Use `mixxx_harness.testing`.
- **License:** the harness is GPL-2.0-or-later and mods import it, so give a mod a
  GPL-compatible license (GPL, LGPL, MIT, BSD; Apache-2.0 only with GPL-3.0+). Never
  propose a proprietary license for a mod that will be shared.

## Mod shapes

Every mod has `name`, `version`, `owns` (`mods.Owns`) and one of:

- `plan(con) -> list[Change]`: read-only planning; the harness applies the changes.
  Kinds: `add_to_crate`, `remove_from_crate`, `update_metadata`, `remove_track`, `delete_crate`.
  `delete_crate` works only on a crate the mod claims and that `actions.log` shows the harness
  created for it (README, "Deleting crates"). For crates named at run time, claim a prefix:
  `Owns(crate_prefixes=...)`, never live.
- `session(ctx)`: for read, decide, write, read again. Read via `ctx.con`; write inside
  `with ctx.write():` through `ctx` methods (see `mods.Session` in `mixxx_harness/mods.py`).
- Optional `live(writer, stop)`: runs in a thread while Mixxx runs;
  `writer.set_crate(name, track_ids)`; loop until `stop.is_set()`.
- Optional `page()`: a PySide6 widget for the dashboard.
- Optional `performance_hide(con) -> (crate names, playlist names)`: kept out of Mixxx in
  performance mode, shown in maintenance mode (the user switches on the dashboard).

Publish it:

```toml
[project.entry-points."mixxx_harness.mods"]
my-mod = "my_package:mod"
```

## Units that trip people up

- Cue positions and lengths are **samples across all channels** (stereo frame = 2 samples)
  and may be fractional.
- Beat positions in `library.beats` are **frames**.
- Intro/outro cue encoding is spelled out in README.md ("Writing a mod"). Use
  `ctx.set_intro_end` / `ctx.set_outro_start` rather than writing cue rows.

## Testing a mod

```python
from unittest import mock
from mixxx_harness import db, testing

testing.make_db(path, [("/music/a.mp3", 4), ("/music/b.mp3", 0)], "/music")  # (path, hot cues)
with mock.patch.object(db, "mixxx_running", return_value=False):
    with testing.session(path, my_mod) as ctx:
        my_mod.session(ctx)
```

For plan mods: `mods.run(path, [my_mod], backup_dir, actions_log, dry_run=True)` returns the
changes and warnings without writing. On a real library, `python -m mixxx_harness plan` is
the dry run.

## Publishing a mod

When a mod is ready to share: give its repo the `mixxx-harness-mod` GitHub topic, pin a
harness tag rather than `main`, and open a pull request adding a row to `MODS.md` (its
checklist is the bar). Before claiming `tracks`, `new_cues` or `other_crates`, check
`MODS.md` for mods that already claim them; two such mods can't be installed together.

## When the interface doesn't fit

Don't work around the harness (no direct SQL, no claiming more than you need to get past a
check). The interface is pre-1.0 so it can change for real needs: open an issue at
https://github.com/druppin/mixxx-harness/issues saying what the mod needs to do and which
table or column it touches.

## Changing the harness itself

- Tests: `uv run python -m unittest discover tests`; they must pass.
- Every Mixxx fact in the code must be verified on Mixxx 2.5.6 (source or a real library) and
  recorded in README.md's "Verified facts", with the date.
- Keep the eight promises in README.md ("What the core promises"); nothing else goes in the core.
- Platform: Linux only so far. macOS and Windows testing is still in progress.
