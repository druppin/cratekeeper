#!/usr/bin/env bash
# Release Cratekeeper:  scripts/release.sh 0.12.0 "what it adds"
# Needs a "## 0.12.0 (date)" section in CHANGELOG.md (may be uncommitted) and an otherwise clean tree.
# Bumps pyproject.toml and the version the docs and scripts/install.sh pin, relocks, runs the tests,
# commits, tags vX.Y.Z, pushes, and makes the GitHub Release (the update button only sees Releases)
# with install.sh attached.
set -euo pipefail
cd "$(dirname "$0")/.."
v=${1:?usage: scripts/release.sh X.Y.Z "title"} title=${2:?usage: scripts/release.sh X.Y.Z "title"}
die() { echo "release: $*" >&2; exit 1; }

[[ $v =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "version is X.Y.Z, no v: $v"
[[ $(git branch --show-current) == main ]] || die "not on main"
git rev-parse -q --verify "refs/tags/v$v" >/dev/null && die "v$v is already tagged"
grep -q "^## $v (" CHANGELOG.md || die "CHANGELOG.md has no '## $v (date)' section"
[[ -z $(git status --porcelain --untracked-files=no -- . ':!CHANGELOG.md') ]] || die "uncommitted changes besides CHANGELOG.md"

sed -i -E "s/^version = \"[0-9.]+\"/version = \"$v\"/" pyproject.toml
# Only Cratekeeper's own pins: mods' versions in these files stay as they are.
sed -i -E -e "s#(druppin/cratekeeper@)v[0-9.]+#\1v$v#g" \
          -e "s#(druppin/cratekeeper\", tag = \")v[0-9.]+#\1v$v#g" README.md MODS.md docs/SETUP.md
sed -i -E "s/^version=v[0-9.]+/version=v$v/" scripts/install.sh
uv lock -q
QT_QPA_PLATFORM=offscreen uv run python -m unittest discover -q tests || die "tests failed; nothing committed (git diff shows the bump)"

git add CHANGELOG.md pyproject.toml uv.lock README.md MODS.md docs/SETUP.md scripts/install.sh
git commit -q -m "v$v: $title"
git tag "v$v"
git push -q origin main "v$v"
awk -v h="## $v (" 'index($0, h) == 1 {f = 1; next} /^## / {f = 0} f' CHANGELOG.md \
    | gh release create "v$v" scripts/install.sh --verify-tag --title "v$v: $title" --notes-file -
