# Mods

Most of what cratekeeper does comes from mods. This is the list of known ones. To find
more, browse the [`cratekeeper-mod`](https://github.com/topics/cratekeeper-mod) topic on
GitHub.

The "Owns" column matters: `tracks`, `new_cues`, `other_crates` and `guest_tracks` can be claimed by one
installed mod at most. If two installed mods claim the same one, Cratekeeper skips both
(with a warning), so check this column before installing a mod alongside others. A crate
prefix (`~Suggested next from `) conflicts the same way with any other mod's crate or prefix
it overlaps.

| Mod | What it does | Owns | Tested with |
|-----|--------------|------|-------------|
| [cratekeeper-b2b](https://github.com/druppin/cratekeeper-b2b) | Back-to-back sets: export your library to a USB stick, and load a guest's stick into your Mixxx (their tracks play from the stick, with your rules for which copy wins); Eject removes it all again. Can also write a Serato library to the stick for Mixxx's Serato sidebar | crate and playlist prefix `B2B · `, `guest_tracks` | v0.1.0 with Cratekeeper v0.16.0 |
| [cratekeeper-cue-guess](https://github.com/druppin/cratekeeper-cue-guess) | Guesses hot cues (and intro/outro markers) for tracks that have none, and puts them in a crate for review. Ships a default model; can also learn from your own cues | crate `Cues: review`, `new_cues`, `crate_tracks` | v0.6.0 with Cratekeeper v0.13.0 |
| [cratekeeper-rekordbox-export](https://github.com/druppin/cratekeeper-rekordbox-export) | Exports your library (or chosen playlists and crates) to a rekordbox.xml for rekordbox to import, after Mixxx closes and from its dashboard tab | nothing (read-only) | v0.2.2 with Cratekeeper v0.8.0 |

## Add your mod

Open a pull request that adds one row to the table above. Before you do, check that:

- it's a pip package with a `cratekeeper.mods` entry point (README.md, "Writing a mod");
- it claims only what it changes in `Owns`, and the row lists that claim;
- it pins a Cratekeeper tag (`cratekeeper @ git+https://github.com/druppin/cratekeeper@v0.16.0`),
  not `main`, and the row says which;
- it has a GPL-compatible license (Cratekeeper is GPL-2.0-or-later);
- it publishes each version as a GitHub Release tagged `vX.Y.Z`, so the dashboard's
  "Check for updates" can offer it;
- its repo has the `cratekeeper-mod` topic (repo page, gear icon next to "About"), so it
  shows up in the topic listing too.

Rows are kept alphabetical. A mod that hasn't worked with the latest Cratekeeper release for a
while may be marked or removed.
