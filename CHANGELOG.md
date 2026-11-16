# Changelog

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
