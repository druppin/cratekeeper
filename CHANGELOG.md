# Changelog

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

First tagged version, so cratesync can pin a release instead of following `main`.

- `mixxx_harness.db`: the only way into `mixxxdb.sqlite`. Writes only while Mixxx is closed,
  only on a verified schema (39, Mixxx 2.5.6), backup first, one transaction each.
- Mods (`mixxx_harness.mods`): plan mods and session mods, each limited to what it declares it
  owns (crates, fields, track hiding, new cues); a conflict or a stray change skips only the
  mods involved. Dry run for everything; removals logged to `actions.log`.
- Live writes (`mixxx_harness.live`): opt-in per mod, its own named crates only, while Mixxx runs.
- Host (`python -m mixxx_harness launch | plan | dashboard`): mods before Mixxx opens and after
  it closes; one launch at a time; the dashboard shows mod pages and a running launch's progress.
- Windows support is written but has never been run there.
