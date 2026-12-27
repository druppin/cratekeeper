# Changelog

## Unreleased

- **macOS: writes are no longer always refused.** The check for a running Mixxx uses `pgrep`
  there instead of `/proc`, which macOS doesn't have. The process name `mixxx` is still to
  check on a Mac.
- **macOS: the database is found without config,** in Mixxx's sandbox container or, failing
  that, `~/Library/Application Support/Mixxx/` (from Mixxx 2.5's source; still to check on a Mac).
- **macOS: Mixxx is started with `open -W -a Mixxx`** by default (`mixxx` isn't on PATH there);
  `-W` waits until it quits, so mods still run after it closes.
- **macOS: a launch in progress is noticed** by the dashboard and by updates; that check read
  `/proc` too.

## 0.16.1 (2026-12-26)

- **Linux installer:** each release now has an `install.sh` that does steps 1 to 3 of
  `docs/SETUP.md`: uv, the environment, and the menu entries for Mixxx and the dashboard. It leaves
  an environment or menu entry you already have as it is.

## 0.16.0 (2026-12-23)

- **Changed: `performance_hide` counts only crates and playlists the mod owns** (crates it names or
  covers by a prefix, playlists under its `playlist_prefixes`). Before, a mod could hide any crate
  or playlist by name, yours included. cratekeeper-cue-guess hides only its own review crates, so
  it's unaffected.

- **Mods can add tracks from another Mixxx library:** `Owns(guest_tracks=True)` (one mod at most)
  with `ctx.add_track(path, row, cues)`, `ctx.hide_added_track(tid, why)` and `ctx.added_tracks()`.
  Each addition is logged to `actions.log`, and only tracks it shows the mod added can be hidden by
  it. For cratekeeper-b2b. Checked on Mixxx 2.5.6 (README, Verified facts).
- **Mods can make playlists:** `Owns(playlist_prefixes=...)` with `ctx.add_to_playlist(name, tid)`
  (appends in order; creates the playlist on first use, logged as `create playlist ... (id N,
  created D)`) and `ctx.delete_playlist(name, why)`, only on playlists `actions.log` shows the mod
  made (by id and `date_created`, since playlist ids are reused). Locked and pinned playlists are
  refused; Auto DJ and history are never touched. One that comes back at a new id (hidden, or put
  back after a deletion) stays the mod's: `cratekeeper: move playlist ...` in `actions.log`. For
  cratekeeper-b2b to import a guest's playlists.
- **Performance-only crates and playlists:** an optional mod method `performance_only(con) ->
  (crate names, playlist names)`, limited to what the mod owns, names ones that must never leave
  this computer. Mixxx still shows them in both modes; `host.performance_only(cfg)` gives
  `{"crates": {id: mod}, "playlists": {id: mod}}`, recorded each pass and at launch, for exports to
  leave out.

## 0.15.1 (2026-12-17)

- **Fix: the dashboard lagged.** `db.hot_cue_counts` scanned every cue once per track (Mixxx has no
  index on `cues.track_id`): 1.5 s on a 2,000-track library. cratekeeper-cue-guess's page calls it
  twice every 5 s, so the window spent most of its time blocked. It's one grouped query now (7 ms),
  with the same results.

## 0.15.0 (2026-12-15)

- **`ctx.add_hidden(path)`** (`Owns(tracks=True)`): gives a file no track holds a hidden library row
  before Mixxx's startup rescan would add it as a visible one (cratesync's `_quarantine/`). Logged to
  `actions.log`.

## 0.14.0 (2026-12-15)

- **Clearing a track's cues:** `ctx.clear_cues(tid, why)` (needs `Owns(tracks=True)`) removes the
  track's hot cues, its intro end and its outro start, for a file that is now another mix (cratesync's
  kept extended versions), so cue-guess can guess it afresh. The main cue and loops stay. It's logged
  to actions.log as a destructive change; the launch's backup still has the old cues.

## 0.13.0 (2026-12-14)

- **A narrower permission for working on a crate's tracks:** `Owns(crate_tracks=True)` lets a mod move
  cues and intro/outro, write the beatgrid and lock the BPM of tracks while they're in a crate it
  owns. Never over a locked BPM, never unlocking. Unlike `tracks`, any number of mods may hold it, so
  cratekeeper-cue-guess can write Beat This grids to its review crate beside cratesync, which holds
  `tracks`. (Claiming `tracks` for this made Cratekeeper skip both.)

## 0.12.0 (2026-12-11)

- **Fix: a launch could hang after Mixxx closed.** If a session mod's save was refused because
  another program (a dashboard, say) was reading the library at that moment, the library stayed
  locked: every later write in that launch failed, and a backup of the library waited forever, so
  the launch never finished and every new one was refused. Now the save is cancelled and the
  library let go; the mod gets the error, as before.

## 0.11.0 (2026-12-11)

- **Install a mod from the dashboard:** type its GitHub `owner/repo` (or paste its link) on the
  Cratekeeper tab and press **Install mod**. It's pinned to its newest release, so Check for updates
  covers it from then on. From a terminal: `python -m cratekeeper add owner/repo` and
  `python -m cratekeeper remove package-name`. Both run `uv add` / `uv remove` on the menu's
  environment, refuse while Mixxx or a launch runs, and put the old files back if uv fails.
- **Roll back** also undoes the last add or remove. Installing a mod that's already there changes
  nothing and keeps what roll back would restore.

## 0.10.0 (2026-12-01)

- **Session mods can rename crates:** `ctx.rename_crate(old, new, why="")`. Both names must be the
  mod's to write (its own crates, or every unclaimed one with `other_crates`), the new name free, the
  crate not locked in Mixxx and not protected at keep or above. The crate keeps its id, tracks and
  protection; logged to `actions.log` like a removal.
- `ctx.may_write_crate(name)`: whether a crate is the mod's to change.

## 0.9.0 (2026-12-01)

The mixxx-harness names are gone; every known mod has moved to Cratekeeper.

- Only the `cratekeeper.mods` entry-point group is read; `import mixxx_harness` no longer works.
- Config and state are only looked for under the `cratekeeper` names: `~/.config/cratekeeper/`,
  `~/.local/state/cratekeeper/` (move a `mixxx-harness` folder there if you have one), and
  `$CRATEKEEPER_CONFIG`, `$CRATEKEEPER_ENV`.
- The menu's environment must be named `cratekeeper-env` (in its `pyproject.toml`) for the
  dashboard to update it.

## 0.8.0 (2026-12-01)

Cratekeeper (formerly mixxx-harness), and performance and maintenance modes.

- **Performance and maintenance modes.** Performance mode (the default) keeps the crates you
  hid, and the crates and playlists mods ask to hide through an optional
  `performance_hide(con)`, out of Mixxx. Maintenance mode shows everything. Switch on the
  dashboard's Cratekeeper tab; it takes effect at the next pass. Playlists are parked like
  hidden crates; one whose id Mixxx reused meanwhile comes back with a new id and its
  protection. The protection tabs show what's hidden and which mod asked.

**mixxx-harness is now Cratekeeper.** The package is `cratekeeper`, the module `cratekeeper`,
the repo `druppin/cratekeeper` (GitHub redirects the old URLs).

- Mods: publish under `[project.entry-points."cratekeeper.mods"]`, import `cratekeeper`, and
  depend on `cratekeeper @ git+https://github.com/druppin/cratekeeper@<tag>`. The old group
  `mixxx_harness.mods` and `import mixxx_harness` still work for now; the dependency name has
  to change, because uv won't take a package named `cratekeeper` for `mixxx-harness`.
- Your data stays where it is: `~/.config/mixxx-harness` and `~/.local/state/mixxx-harness`
  are used until a `cratekeeper` one exists. `$MIXXX_HARNESS_CONFIG` and `$MIXXX_HARNESS_ENV`
  still work (now `$CRATEKEEPER_CONFIG`, `$CRATEKEEPER_ENV`).
- The menu's environment: the dashboard can't update across the rename. Once, by hand: in its
  `pyproject.toml` change `mixxx-harness` to `cratekeeper` in the dependency, the override and
  `[tool.uv.sources]` (URL and tag too), then `uv sync`; and change `-m mixxx_harness` to
  `-m cratekeeper` in your menu entries. The folder and its `mixxx-harness-env` name can stay.
- `actions.log` lines Cratekeeper writes itself start `cratekeeper:` instead of `harness:`.

## 0.7.1 (2026-11-29)

- The Crate protection and Playlist protection tabs refresh by themselves after each launch
  pass (Mixxx opening or closing), so a crate you deleted in Mixxx shows under **Deleted**
  without restarting the dashboard.

## 0.7.0 (2026-11-29)

Crate and playlist safety, and mod updates.

- **Crate protection and Playlist protection tabs** (built into the harness, not mods). Give
  any number of crates or playlists a level at once: **restore** (put back if deleted),
  **stay** (no mod may delete it), **keep** (mods may only add tracks), **freeze** (no mod
  changes it), **pin** (its track list as pinned is put back every time, even tracks you
  removed yourself). Playlists: off, restore or pin. Each crate says who controls it: you, or
  the mod that manages it (and whether it made it); a mod's crates are left to that mod.
- **Hide a crate:** it disappears from Mixxx until you show it again, and its tracks are kept
  out of every mod's crates (Suggested next drops them at once, even mid-gig). Mods still see
  and edit it while Mixxx is closed. Mixxx 2.5.6 ignores `crates.show`, so the harness takes
  the crate out of the library while Mixxx runs and puts it back, same id, for each pass.
- **Deleted crates and playlists:** a snapshot after every mod pass notices ones deleted in
  Mixxx. Protected ones come back by themselves before Mixxx next opens; the rest wait on the
  tab for 30 days to Restore or Let go. Auto DJ and history playlists are left out. A backup
  is taken before anything is put back.
- **Mods can delete their own crates:** `Change("delete_crate", ...)` / `ctx.delete_crate()`,
  only while Mixxx is closed, only for a crate the mod claims and that `actions.log` shows it
  created (crate creation is now logged, with the crate's id). Existing crates a mod claims by
  exact name are adopted once. `Owns(crate_prefixes=...)` claims crates named at run time.
- **Mod updates:** Check for updates now covers every mod the menu environment pins to a
  GitHub tag, and Install updates installs them with the harness in one go (one roll back).
- **docs/SETUP.md:** a step-by-step guide for users: environment, menu entries, mods, updates.
- `mods.check()`/`Session` refuse writes a protection level forbids; `remove_track` keeps a
  hidden track in crates at keep or above. Log lines from mods can't span lines.

## 0.6.0 (2026-11-29)

A clearer Harness tab.

- **The Harness tab, redone:** a status line on top says in words (and colour) whether it's
  safe to launch, with an Open log button; one row per mod with its switch, version, what it
  is (the package's summary), a short claim ("12 crates", hover for the list) and a state
  (on, live, off, problem). A mod's problem shows on its own row. Updates are one row at
  the bottom, with roll back as a quiet link.

## 0.5.0 (2026-11-29)

Turning mods off, getting out of a stuck launch, and updating from the dashboard.

- **Mods on/off:** untick a mod on the dashboard's Harness tab and it isn't even imported from
  then on (`<state_dir>/disabled_mods.json`). A line under the switches says what the switch
  did right now, and warns when the running Mixxx was started by a harness too old to see it.
- **A live mod you untick stops** at its next update, while Mixxx runs.
- **Cancel launch:** while mods are applied before Mixxx opens, a button stops a stuck launch.
  An unfinished write rolls back; untick the mod and open Mixxx again.
- **A mod that fails to import** is skipped with a warning; the other mods still run (before,
  one broken install stopped them all).
- **Harness updates:** if the harness runs from its own uv project (named `mixxx-harness-env`,
  pinning a release tag), the dashboard checks GitHub's latest release, shows its notes,
  installs it, and rolls back to the version before. Refused while Mixxx or a launch runs; a
  failed install puts the old version back. `$MIXXX_HARNESS_ENV` points it at another
  environment, for testing the button on a staging copy.
- Backups are written under a temporary name and renamed when complete, so a stopped launch
  never leaves a half backup that looks like a real one.

## 0.4.0 (2026-11-28)

First public release, under the GPL (version 2 or later), the same license as Mixxx.

- Still pre-1.0: the mod interface may change to fit what mod authors need (open an issue).
- Supported: Mixxx 2.5.6 (schema 39) on Linux. macOS and Windows testing is still in progress;
  on macOS every write is currently refused (the running-Mixxx check needs `/proc`).
- `AGENTS.md` (and `CLAUDE.md`): context for AI coding assistants building mods.
- README: install instructions; references to private repos removed.

## 0.3.0 (2026-11-21)

- Sessions of the mod that owns tracks can set a BeatGrid-2.0 track's BPM (`set_bpm`): the grid's
  BPM and `library.bpm`; the first beat stays. Used to double DnB that Mixxx read at half tempo.

## 0.2.0 (2026-11-19)

- Sessions of the mod that owns tracks can set a cue's length (`set_cue_length`: intro, outro,
  loops) and replace a track's beatgrid (`set_beats`). `db.beat_frames` reads a grid's beat
  positions (frames); `db.map_beat_frames` rewrites them and keeps every other byte. Needed to
  repair grids and cues that slid when a 48 kHz file was replaced by a 44.1 kHz one (Mixxx keeps
  positions as sample and frame counts).

## 0.1.0 (2026-11-16)

First tagged version, so mods can pin a release instead of following `main`.

- `mixxx_harness.db`: the only way into `mixxxdb.sqlite`. Writes only while Mixxx is closed,
  only on a verified schema (39, Mixxx 2.5.6), backup first, one transaction each.
- Mods (`mixxx_harness.mods`): plan mods and session mods, each limited to what it declares it
  owns (crates, fields, track hiding, new cues); a conflict or a stray change skips only the
  mods involved. Dry run for everything; removals logged to `actions.log`.
- Live writes (`mixxx_harness.live`): opt-in per mod, its own named crates only, while Mixxx runs.
- Host (`python -m mixxx_harness launch | plan | dashboard`): mods before Mixxx opens and after
  it closes; one launch at a time; the dashboard shows mod pages and a running launch's progress.
- Windows support is written but has never been run there.
