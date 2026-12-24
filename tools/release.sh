#!/usr/bin/env bash
# Make an espSim release: the version in espsim/__init__.py, a release commit and tag, the source archive
# (espSim-VERSION.tar.xz, without espOS: a separate, private project) with its SHA-256, and a GitHub release
# on this repository with the notes from CHANGELOG.md's section for the version.
#
#   tools/release.sh 0.2.0             all of it (needs a clean tree on master, gh logged in)
#   tools/release.sh 0.2.0 --dry-run   only the archive, in dist/ (nothing committed, tagged, pushed or published)
#   tools/release.sh 0.2.0 --dry-run --with-espos   the same with espOS in it, for your own use only
#
# The archive is what start.sh sets up: the first run installs the toolchains and builds the engine.
set -euo pipefail
ROOT="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
cd "$ROOT"
# espSim's own Rust (start.sh installs it there), for the prebuilt engine
[ -x tools/rust/cargo/bin/cargo ] && export RUSTUP_HOME="$ROOT/tools/rust/rustup" CARGO_HOME="$ROOT/tools/rust/cargo" PATH="$ROOT/tools/rust/cargo/bin:$PATH"
VERSION="${1:-}"; DRY=0; WITH_ESPOS=0
for a in "${@:2}"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --with-espos) WITH_ESPOS=1 ;;     # espOS is a separate, private project: only in an archive you keep yourself
    *) echo "unknown option: $a"; exit 2 ;;
  esac
done
[ "$WITH_ESPOS" = 1 ] && [ "$DRY" = 0 ] && { echo "--with-espos only with --dry-run: published espSim releases never carry espOS"; exit 2; }
if ! [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "usage: tools/release.sh X.Y.Z [--dry-run [--with-espos]]"; exit 2
fi
TAG="v$VERSION"
NAME="espSim-$VERSION"
DIST="$ROOT/dist"

notes() {   # CHANGELOG.md's section for this version, without its heading
  awk -v v="$VERSION" '
    $0 ~ "^## " { if (found) exit; if (index($0, "## " v) == 1) { found = 1; next } }
    found { print }' CHANGELOG.md
}

if [ "$DRY" = 0 ]; then
  [ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "the tree has uncommitted changes: commit them first"; exit 1; }
  [ "$(git rev-parse --abbrev-ref HEAD)" = master ] || { echo "release from master"; exit 1; }
  git rev-parse -q --verify "refs/tags/$TAG" >/dev/null && { echo "$TAG exists already"; exit 1; }
  [ -n "$(notes | tr -d '[:space:]')" ] || { echo "CHANGELOG.md has no section '## $VERSION': write the notes first"; exit 1; }
  command -v gh >/dev/null && gh auth status >/dev/null 2>&1 || { echo "gh is not logged in (gh auth login)"; exit 1; }
  sed -i "s/^__version__ = \".*\"/__version__ = \"$VERSION\"/" espsim/__init__.py
  if ! git diff --quiet espsim/__init__.py; then
    git add espsim/__init__.py
    git commit -q -m "Release $VERSION"
  fi
  git tag -a "$TAG" -m "espSim $VERSION"
fi

# the archive: the tagged tree (HEAD in a dry run), and espOS at the commit the tree points to
rm -rf "$DIST/$NAME" && mkdir -p "$DIST"
REF=$([ "$DRY" = 0 ] && echo "$TAG" || echo HEAD)
git archive --worktree-attributes --format=tar --prefix="$NAME/" "$REF" | tar -x -C "$DIST"
if [ "$WITH_ESPOS" = 1 ] && [ -e examples/espos/.git ] && [ -n "$(ls -A examples/espos 2>/dev/null)" ]; then
  sub=$(git ls-tree "$REF" examples/espos | awk '{print $3}')
  (cd examples/espos && git archive --format=tar --prefix="$NAME/examples/espos/" "$sub") | tar -x -C "$DIST"
  echo "espOS included (examples/espos at ${sub:0:12})"
else
  echo "espOS left out (a separate, private project): the archive has espSim's own examples"
fi
rm -f "$DIST/$NAME/.gitmodules"                   # an archive is no git checkout: start.sh does not fetch anything
# the engine, prebuilt: whoever unpacks it needs no Rust (glibc 2.34 or newer: Ubuntu 22.04, Debian 12 and later)
if [ "${ESPSIM_NO_PREBUILT:-0}" != 1 ]; then
  ( cd engine/esp32sim && cargo build --release -p esp32sim -q ) || { echo "engine build failed"; exit 1; }
  mkdir -p "$DIST/$NAME/engine/prebuilt"
  strip -o "$DIST/$NAME/engine/prebuilt/esp32sim" engine/esp32sim/target/release/esp32sim
  echo "$(git rev-parse "$REF:engine/esp32sim")" > "$DIST/$NAME/engine/prebuilt/SOURCE"
  echo "prebuilt engine: $(du -h "$DIST/$NAME/engine/prebuilt/esp32sim" | cut -f1) (engine tree $(cut -c1-12 "$DIST/$NAME/engine/prebuilt/SOURCE"))"
fi
(cd "$DIST" && tar -cJf "$NAME.tar.xz" "$NAME" && sha256sum "$NAME.tar.xz" > "$NAME.tar.xz.sha256")
rm -rf "$DIST/$NAME"
echo "archive: $DIST/$NAME.tar.xz ($(du -h "$DIST/$NAME.tar.xz" | cut -f1))"
[ "$DRY" = 1 ] && exit 0

git push -q origin master "$TAG"
notes > "$DIST/$NAME-notes.md"
gh release create "$TAG" "$DIST/$NAME.tar.xz" "$DIST/$NAME.tar.xz.sha256" --title "espSim $VERSION" \
  --notes-file "$DIST/$NAME-notes.md"
echo "released $TAG"
