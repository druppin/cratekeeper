#!/bin/sh
# Install Cratekeeper on Linux: the steps of docs/SETUP.md, 1 to 3. No root needed.
#   curl -LsSf https://github.com/druppin/cratekeeper/releases/latest/download/install.sh | sh
# Safe to run again: an environment or menu entry that's already there is left as it is.
set -eu

version=v0.16.2  # scripts/release.sh bumps this

die() { echo "install: $*" >&2; exit 1; }

main() {
    env=$HOME/.local/share/cratekeeper-env
    apps=$HOME/.local/share/applications
    icon=$HOME/.local/share/icons/hicolor/scalable/apps/cratekeeper-dashboard.svg
    system_entry=${MIXXX_DESKTOP:-/usr/share/applications/org.mixxx.Mixxx.desktop}

    [ "$(uname -s)" = Linux ] || die "Linux only so far; see the README"
    [ "$(id -u)" != 0 ] || die "run this as yourself, not root"
    command -v curl >/dev/null || die "curl is needed"
    [ -f "$system_entry" ] || die "no $system_entry: install Mixxx 2.5.6 or 2.6.1 from your distribution's packages first (or set MIXXX_DESKTOP to its .desktop file)"
    [ -f "$HOME/.mixxx/mixxxdb.sqlite" ] || die "no Mixxx library yet: open Mixxx once, close it, and run this again"
    if pgrep -x mixxx >/dev/null; then die "close Mixxx first"; fi

    uv=$(command -v uv || echo "$HOME/.local/bin/uv")
    # These can't go into a menu entry's Exec line (or sed) as they are.
    case $HOME$uv in *[\"\`\$\\%\&\|]*) die "can't write menu entries for a path like $HOME or $uv; follow docs/SETUP.md" ;; esac
    if [ ! -x "$uv" ]; then
        echo "Installing uv (https://docs.astral.sh/uv/) to ~/.local/bin"
        installer=$(curl -LsSf https://astral.sh/uv/install.sh) || die "couldn't download uv"
        printf '%s\n' "$installer" | UV_INSTALL_DIR="$HOME/.local/bin" sh
    fi

    mkdir -p "$env" "$apps" "${icon%/*}"
    if [ -f "$env/pyproject.toml" ]; then
        echo "Keeping your $env/pyproject.toml (update from the dashboard)"
    else
        cat > "$env/pyproject.toml" <<TOML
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
override-dependencies = ["cratekeeper @ git+https://github.com/druppin/cratekeeper@$version"]

[tool.uv.sources]
cratekeeper = { git = "https://github.com/druppin/cratekeeper", tag = "$version" }
TOML
    fi
    "$uv" sync --project "$env" || die "uv couldn't install Cratekeeper; no menu entries were changed"
    echo "Dry run (writes nothing to your library):"
    "$uv" run --frozen --project "$env" python -m cratekeeper plan || die "the dry run failed; no menu entries were changed"

    run="\"$uv\" run --frozen --project \"$env\" python -m cratekeeper"
    [ -f "$icon" ] || curl -LsSf -o "$icon" \
        "https://raw.githubusercontent.com/druppin/cratekeeper/$version/desktop/cratekeeper-dashboard.svg" \
        || { rm -f "$icon"; echo "install: couldn't download the dashboard's icon; run this again to retry" >&2; }

    entry=$apps/cratekeeper-dashboard.desktop
    if [ -f "$entry" ]; then
        echo "Keeping your $entry"
    else
        cat > "$entry" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Cratekeeper Dashboard
GenericName=Mixxx mods and launch progress
Exec=$run dashboard
Icon=$icon
Categories=AudioVideo;Audio;
DESKTOP
    fi

    # Same file name as Mixxx's own entry, so it takes its place in the menu.
    entry=$apps/${system_entry##*/}
    if [ ! -f "$entry" ]; then
        sed "s|^Exec=.*|Exec=$run launch|" "$system_entry" > "$entry"
    elif ! grep -q '^Exec=.*cratekeeper launch' "$entry"; then
        echo "You have your own $entry, so it was left alone."
        echo "To start Mixxx through Cratekeeper, change its Exec line to:"
        echo "Exec=$run launch"
        return
    fi
    echo "Done. Open Mixxx from your menu as usual; mods are added from Cratekeeper Dashboard."
}

main  # last, so a download cut short runs nothing
