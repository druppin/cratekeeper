# Setting up cratekeeper

This guide gets you from nothing to a working setup: Mixxx starts through Cratekeeper from your
normal menu, the dashboard has its own menu entry, and mods and Cratekeeper update from the
dashboard with one button.

**You need:**

- Linux. macOS and Windows aren't supported yet (see the README).
- Mixxx 2.5.6 or 2.6.1, installed from your distribution's packages. This guide hasn't been tried with
  the Flatpak or a self-built Mixxx.
- To have opened Mixxx at least once, so your library (`~/.mixxx/mixxxdb.sqlite`) exists.
- [uv](https://docs.astral.sh/uv/), which installs Python and everything else for you:

  ```sh
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```

## Quick install

With Mixxx closed:

```sh
curl -LsSf https://github.com/druppin/cratekeeper/releases/latest/download/install.sh | sh
```

It does steps 1 to 3 below, installing uv if you don't have it, and needs no root. An environment
or menu entry you already have is left as it is, so it's safe to run again. Then go to
[step 4](#4-add-a-mod). To do it by hand instead, carry on here (about ten minutes).

## 1. Make a home for Cratekeeper

Cratekeeper and your mods live in one folder of their own, kept apart from anything else on
your system. The dashboard looks for it by name to update it, so use these names exactly.

```sh
mkdir -p ~/.local/share/cratekeeper-env
```

Save this as `~/.local/share/cratekeeper-env/pyproject.toml`:

```toml
# Cratekeeper and mods the menu entries run. See docs/SETUP.md in cratekeeper.
[project]
name = "cratekeeper-env"
version = "0"
requires-python = ">=3.11"
dependencies = [
    "cratekeeper",
    "PySide6-Essentials>=6.5",  # the dashboard (the override below drops Cratekeeper's [gui] extra)
]

[tool.uv]
package = false
# Mods ask for the Cratekeeper version they were built against; this makes them all use this one.
override-dependencies = ["cratekeeper @ git+https://github.com/druppin/cratekeeper@v0.16.1"]

[tool.uv.sources]
cratekeeper = { git = "https://github.com/druppin/cratekeeper", tag = "v0.16.1" }
```

The Cratekeeper version appears twice (after `@` and in `tag = "…"`). The dashboard changes both
when it updates; if you ever edit them by hand, keep them the same.

Then install it:

```sh
uv sync --project ~/.local/share/cratekeeper-env
```

## 2. Try it without changing anything

```sh
uv run --frozen --project ~/.local/share/cratekeeper-env python -m cratekeeper plan
```

`plan` is a dry run: it prints what each mod would change and writes nothing. With no mods
yet it has nothing to say; that's fine.

## 3. Menu entries

Two entries: Mixxx itself, started through Cratekeeper, and the dashboard. Menu entries don't
understand `~`, so they use full paths. Replace `/home/you` with your home folder
(`echo $HOME` prints it), and check where uv is (`which uv`; usually `~/.local/bin/uv`).

**Mixxx.** A copy of Mixxx's own entry in `~/.local/share/applications` takes its place in the
menu, so the usual Mixxx icon now goes through Cratekeeper:

```sh
mkdir -p ~/.local/share/applications
cp /usr/share/applications/org.mixxx.Mixxx.desktop ~/.local/share/applications/
```

In the copy, change the `Exec=` line to:

```
Exec=/home/you/.local/bin/uv run --frozen --project /home/you/.local/share/cratekeeper-env python -m cratekeeper launch
```

**The dashboard.** Copy the icon from the Cratekeeper repo
([`desktop/cratekeeper-dashboard.svg`](../desktop/cratekeeper-dashboard.svg)) to
`~/.local/share/icons/hicolor/scalable/apps/`, then save this as
`~/.local/share/applications/cratekeeper-dashboard.desktop`:

```ini
[Desktop Entry]
Type=Application
Name=Cratekeeper Dashboard
GenericName=Mixxx mods and launch progress
Exec=/home/you/.local/bin/uv run --frozen --project /home/you/.local/share/cratekeeper-env python -m cratekeeper dashboard
Icon=/home/you/.local/share/icons/hicolor/scalable/apps/cratekeeper-dashboard.svg
Categories=AudioVideo;Audio;
```

Open Mixxx from the menu. Before it starts, Cratekeeper backs up your library to
`~/.local/state/cratekeeper/backups/`; when you close Mixxx, it runs the mods again.

## 4. Add a mod

[`MODS.md`](../MODS.md) lists known mods. With Mixxx closed, type one's GitHub `owner/repo`
(or paste its GitHub link) into the box at the bottom of the dashboard's Cratekeeper tab and press
**Install mod**, then reopen the dashboard. Or from a terminal; both pin its newest release and sync:

```sh
uv run --project ~/.local/share/cratekeeper-env python -m cratekeeper add druppin/cratekeeper-cue-guess
```

`remove cratekeeper-cue-guess` uninstalls it the same way. If uv fails, nothing changes, and
the dashboard's **roll back** undoes the last add or remove.

By hand instead: each mod needs two lines in your `pyproject.toml`:
its package name under `dependencies`, and where to get it under `[tool.uv.sources]`. For
example, cratekeeper-cue-guess:

```toml
dependencies = [
    "cratekeeper",
    "PySide6-Essentials>=6.5",
    "cratekeeper-cue-guess",
]
...
[tool.uv.sources]
cratekeeper = { git = "https://github.com/druppin/cratekeeper", tag = "v0.16.1" }
cratekeeper-cue-guess = { git = "https://github.com/druppin/cratekeeper-cue-guess", tag = "v0.4.0" }
```

Use the mod's newest release for the tag (its GitHub page lists releases on the right). Then
run the same `uv sync --project ~/.local/share/cratekeeper-env` and check what it would do
with the `plan` command from step 2. Close Mixxx before you sync.

Check the "Owns" column in MODS.md first: if two of your mods claim the same `tracks`,
`new_cues` or `other_crates`, Cratekeeper skips both.

To remove a mod, delete its two lines and sync again. To keep it installed but stop it
running, untick it on the dashboard.

## 5. Updates

Open the dashboard and press **Check for updates** on the Cratekeeper tab. It checks Cratekeeper
and every mod pinned with a `tag` as above, shows what's new in each, and **Install updates**
installs them all at once. Mixxx must be closed. If something breaks afterwards, **roll back**
undoes the last install. Reopen the dashboard after an update; Mixxx uses the new versions from
its next launch.

## If something goes wrong

- The dashboard's **Open log** shows what Cratekeeper did and why a mod was skipped.
- A mod that fails never stops Mixxx from starting; you get a desktop notification instead.
- Your library is backed up before every launch, in `~/.local/state/cratekeeper/backups/`.
  To restore one, close Mixxx, copy it over `~/.mixxx/mixxxdb.sqlite`, and delete
  `mixxxdb.sqlite-wal` and `mixxxdb.sqlite-shm` next to it if they exist (they belong to the
  old file).
- To go back to plain Mixxx, delete `~/.local/share/applications/org.mixxx.Mixxx.desktop`
  (your copy; the original in `/usr/share/applications` is untouched).
