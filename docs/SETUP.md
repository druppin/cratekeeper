# Setting up mixxx-harness

This guide gets you from nothing to a working setup: Mixxx starts through the harness from your
normal menu, the dashboard has its own menu entry, and mods and the harness update from the
dashboard with one button. It takes about ten minutes.

**You need:**

- Linux. macOS and Windows aren't supported yet (see the README).
- Mixxx 2.5.6, installed from your distribution's packages. This guide hasn't been tried with
  the Flatpak or a self-built Mixxx.
- To have opened Mixxx at least once, so your library (`~/.mixxx/mixxxdb.sqlite`) exists.
- [uv](https://docs.astral.sh/uv/), which installs Python and everything else for you:

  ```sh
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```

## 1. Make a home for the harness

The harness and your mods live in one folder of their own, kept apart from anything else on
your system. The dashboard looks for it by name to update it, so use these names exactly.

```sh
mkdir -p ~/.local/share/mixxx-harness-env
```

Save this as `~/.local/share/mixxx-harness-env/pyproject.toml`:

```toml
# The harness and mods the menu entries run. See docs/SETUP.md in mixxx-harness.
[project]
name = "mixxx-harness-env"
version = "0"
requires-python = ">=3.11"
dependencies = [
    "mixxx-harness",
    "PySide6-Essentials>=6.5",  # the dashboard (the override below drops the harness's [gui] extra)
]

[tool.uv]
package = false
# Mods ask for the harness version they were built against; this makes them all use this one.
override-dependencies = ["mixxx-harness @ git+https://github.com/druppin/mixxx-harness@v0.6.0"]

[tool.uv.sources]
mixxx-harness = { git = "https://github.com/druppin/mixxx-harness", tag = "v0.6.0" }
```

The harness version appears twice (`@v0.6.0` and `tag = "v0.6.0"`). The dashboard changes both
when it updates; if you ever edit them by hand, keep them the same.

Then install it:

```sh
uv sync --project ~/.local/share/mixxx-harness-env
```

## 2. Try it without changing anything

```sh
uv run --frozen --project ~/.local/share/mixxx-harness-env python -m mixxx_harness plan
```

`plan` is a dry run: it prints what each mod would change and writes nothing. With no mods
yet it has nothing to say; that's fine.

## 3. Menu entries

Two entries: Mixxx itself, started through the harness, and the dashboard. Menu entries don't
understand `~`, so they use full paths. Replace `/home/you` with your home folder
(`echo $HOME` prints it), and check where uv is (`which uv`; usually `~/.local/bin/uv`).

**Mixxx.** A copy of Mixxx's own entry in `~/.local/share/applications` takes its place in the
menu, so the usual Mixxx icon now goes through the harness:

```sh
mkdir -p ~/.local/share/applications
cp /usr/share/applications/org.mixxx.Mixxx.desktop ~/.local/share/applications/
```

In the copy, change the `Exec=` line to:

```
Exec=/home/you/.local/bin/uv run --frozen --project /home/you/.local/share/mixxx-harness-env python -m mixxx_harness launch
```

**The dashboard.** Copy the icon from the harness repo
([`desktop/mixxx-harness-dashboard.svg`](../desktop/mixxx-harness-dashboard.svg)) to
`~/.local/share/icons/hicolor/scalable/apps/`, then save this as
`~/.local/share/applications/mixxx-harness-dashboard.desktop`:

```ini
[Desktop Entry]
Type=Application
Name=Mixxx Harness Dashboard
GenericName=Mixxx mods and launch progress
Exec=/home/you/.local/bin/uv run --frozen --project /home/you/.local/share/mixxx-harness-env python -m mixxx_harness dashboard
Icon=/home/you/.local/share/icons/hicolor/scalable/apps/mixxx-harness-dashboard.svg
Categories=AudioVideo;Audio;
```

Open Mixxx from the menu. Before it starts, the harness backs up your library to
`~/.local/state/mixxx-harness/backups/`; when you close Mixxx, it runs the mods again.

## 4. Add a mod

[`MODS.md`](../MODS.md) lists known mods. Each one needs two lines in your `pyproject.toml`:
its package name under `dependencies`, and where to get it under `[tool.uv.sources]`. For
example, mixxx-cue-guess:

```toml
dependencies = [
    "mixxx-harness",
    "PySide6-Essentials>=6.5",
    "mixxx-cue-guess",
]
...
[tool.uv.sources]
mixxx-harness = { git = "https://github.com/druppin/mixxx-harness", tag = "v0.6.0" }
mixxx-cue-guess = { git = "https://github.com/druppin/mixxx-cue-guess", tag = "v0.1.0" }
```

Use the mod's newest release for the tag (its GitHub page lists releases on the right). Then
run the same `uv sync --project ~/.local/share/mixxx-harness-env` and check what it would do
with the `plan` command from step 2. Close Mixxx before you sync.

Check the "Owns" column in MODS.md first: if two of your mods claim the same `tracks`,
`new_cues` or `other_crates`, the harness skips both.

To remove a mod, delete its two lines and sync again. To keep it installed but stop it
running, untick it on the dashboard.

## 5. Updates

Open the dashboard and press **Check for updates** on the Harness tab. It checks the harness
and every mod pinned with a `tag` as above, shows what's new in each, and **Install updates**
installs them all at once. Mixxx must be closed. If something breaks afterwards, **roll back**
undoes the last install. Reopen the dashboard after an update; Mixxx uses the new versions from
its next launch.

## If something goes wrong

- The dashboard's **Open log** shows what the harness did and why a mod was skipped.
- A mod that fails never stops Mixxx from starting; you get a desktop notification instead.
- Your library is backed up before every launch, in `~/.local/state/mixxx-harness/backups/`.
  To restore one, close Mixxx, copy it over `~/.mixxx/mixxxdb.sqlite`, and delete
  `mixxxdb.sqlite-wal` and `mixxxdb.sqlite-shm` next to it if they exist (they belong to the
  old file).
- To go back to plain Mixxx, delete `~/.local/share/applications/org.mixxx.Mixxx.desktop`
  (your copy; the original in `/usr/share/applications` is untouched).
