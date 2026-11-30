# Mods

Most of what mixxx-harness does comes from mods. This is the list of known ones. To find
more, browse the [`mixxx-harness-mod`](https://github.com/topics/mixxx-harness-mod) topic on
GitHub.

The "Owns" column matters: `tracks`, `new_cues` and `other_crates` can be claimed by one
installed mod at most. If two installed mods claim the same one, the harness skips both
(with a warning), so check this column before installing a mod alongside others. A crate
prefix (`~Suggested next from `) conflicts the same way with any other mod's crate or prefix
it overlaps.

| Mod | What it does | Owns | Tested with |
|-----|--------------|------|-------------|
| [mixxx-cue-guess](https://github.com/druppin/mixxx-cue-guess) | Guesses hot cues (and intro/outro markers) for tracks that have none, and puts them in a crate for review. Ships a default model; can also learn from your own cues | crate `Cues: review`, `new_cues` | v0.3.0 with harness v0.7.1 |
| [mixxx-rekordbox-export](https://github.com/druppin/mixxx-rekordbox-export) | Exports your library (or chosen playlists and crates) to a rekordbox.xml for rekordbox to import, after Mixxx closes and from its dashboard tab | nothing (read-only) | v0.1.1 with harness v0.7.1 |

## Add your mod

Open a pull request that adds one row to the table above. Before you do, check that:

- it's a pip package with a `mixxx_harness.mods` entry point (README.md, "Writing a mod");
- it claims only what it changes in `Owns`, and the row lists that claim;
- it pins a harness tag (`mixxx-harness @ git+https://github.com/druppin/mixxx-harness@v0.7.1`),
  not `main`, and the row says which;
- it has a GPL-compatible license (the harness is GPL-2.0-or-later);
- it publishes each version as a GitHub Release tagged `vX.Y.Z`, so the dashboard's
  "Check for updates" can offer it;
- its repo has the `mixxx-harness-mod` topic (repo page, gear icon next to "About"), so it
  shows up in the topic listing too.

Rows are kept alphabetical. A mod that hasn't worked with the latest harness release for a
while may be marked or removed.
