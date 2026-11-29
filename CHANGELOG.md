# Changelog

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
