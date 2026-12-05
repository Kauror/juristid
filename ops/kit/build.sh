#!/usr/bin/env bash
# ops/kit/build.sh — generate a release kit from version-controlled sources, reproducibly: the same sources and the same release.env
# give the same bytes (requirement 11). Nothing is read from the host or the network; nothing is timestamped from the clock.
#
#   bash ops/kit/build.sh --release r109 --state r108 --release-env PATH/release.env --out DIR
#     -> DIR/kit-r109/ (the kit, as it is copied to $REL on the host) and DIR/kit-r109.tar.gz + DIR/kit-r109.SHA256SUMS
#
# The kit:  lib.sh  d1-gates.sh  d2-migrate.sh  host-lock-check.sh  expected-state.env (= expected-state/<state>.state)  release.env (given)
#           acceptance/*  VERSION (kit name, source revision, target revision and image id, then the sha256 of every file)
# release.env must declare REL, REPO, PREVIOUS, KIT_TARGET_SHA (40 hex), KIT_TARGET_IMAGE, KIT_TARGET_IMAGE_ID (sha256:…) and
# KIT_EXPECTED_PLAN; build.sh refuses one that does not, so a kit can never be built for «main» or a short sha.
# The archive: entries sorted by name, mtime fixed at the source revision's commit time (or 0), owner/group 0, modes 755 for
# *.sh and 644 otherwise, gzip -n (no name, no time). Two builds of the same input are byte-identical (tests/e2e-kit.sh proves it).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REL_NAME=""; STATE=""; RENV=""; OUT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --release) REL_NAME="$2"; shift 2;;
    --state) STATE="$2"; shift 2;;
    --release-env) RENV="$2"; shift 2;;
    --out) OUT="$2"; shift 2;;
    *) echo "usage: $0 --release rNNN --state rNNN --release-env FILE --out DIR" >&2; exit 2;;
  esac
done
[[ "$REL_NAME" =~ ^r[0-9]+$ ]] || { echo "--release must be rNNN" >&2; exit 2; }
[ -f "$HERE/expected-state/$STATE.state" ] || { echo "no expected-state/$STATE.state" >&2; exit 2; }
[ -f "$RENV" ] || { echo "--release-env $RENV not found" >&2; exit 2; }
[ -n "$OUT" ] || { echo "--out is required" >&2; exit 2; }

# the release.env must pin exact identities (read in a subshell: nothing of it leaks into this script)
(
  set +u
  # shellcheck source=/dev/null
  source "$RENV"
  for v in REL REPO PREVIOUS KIT_TARGET_SHA KIT_TARGET_IMAGE KIT_TARGET_IMAGE_ID KIT_EXPECTED_PLAN; do
    [ -n "${!v:-}" ] || { echo "release.env does not set $v" >&2; exit 1; }
  done
  [[ "$KIT_TARGET_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "KIT_TARGET_SHA is not 40 hex" >&2; exit 1; }
  [[ "$PREVIOUS" =~ ^[0-9a-f]{40}$ ]] || { echo "PREVIOUS is not 40 hex" >&2; exit 1; }
  [[ "$KIT_TARGET_IMAGE_ID" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "KIT_TARGET_IMAGE_ID is not sha256:<64 hex>" >&2; exit 1; }
) || exit 1

SRC_REV="${KIT_SOURCE_REV:-$(git -C "$HERE" rev-parse HEAD 2> /dev/null || echo unknown)}"
EPOCH="${KIT_SOURCE_EPOCH:-$(git -C "$HERE" log -1 --format=%ct 2> /dev/null || echo 0)}"
NAME="kit-$REL_NAME"; K="$OUT/$NAME"
rm -rf "$K"; mkdir -p "$K/acceptance"
cp "$HERE/lib.sh" "$HERE/d1-gates.sh" "$HERE/d2-migrate.sh" "$HERE/host-lock-check.sh" "$K/"
cp "$HERE/expected-state/$STATE.state" "$K/expected-state.env"
tr -d '\r' < "$RENV" > "$K/release.env"
cp "$HERE"/acceptance/* "$K/acceptance/"
find "$K" -type f -exec sed -i 's/\r$//' {} +
# shellcheck source=/dev/null
TARGET_LINE="$(set +u; source "$RENV"; printf 'target=%s image=%s previous=%s' "$KIT_TARGET_SHA" "$KIT_TARGET_IMAGE_ID" "$PREVIOUS")"
{
  printf '%s source=%s state=%s %s\n' "$NAME" "$SRC_REV" "$STATE" "$TARGET_LINE"
  (cd "$K" && find . -type f ! -name VERSION -printf '%P\n' | LC_ALL=C sort | xargs -d '\n' sha256sum)
} > "$K/VERSION"
find "$K" -type f -name '*.sh' -exec chmod 755 {} +
find "$K" -type f ! -name '*.sh' -exec chmod 644 {} +
find "$K" -type d -exec chmod 755 {} +

tar --sort=name --mtime="@$EPOCH" --owner=0 --group=0 --numeric-owner --format=gnu -C "$OUT" -cf - "$NAME" | gzip -n -9 > "$OUT/$NAME.tar.gz"
(cd "$OUT" && sha256sum "$NAME.tar.gz" > "$NAME.SHA256SUMS")
cat "$OUT/$NAME.SHA256SUMS"
