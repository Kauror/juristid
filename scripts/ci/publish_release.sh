#!/usr/bin/env bash
# Publish a version for the live servers, take one back, or offer the test server the way back (docs/adr/0280).
#
#   publish_release.sh publish N PUBLICATION SIGNATURE DIR
#   publish_release.sh withdraw N
#   publish_release.sh return N DIR
#
# publish: `live-N` is made from the files of `test-N` and the test server's signed publication.json. The check is the
#   live server's own (juristid-verify-release.sh), so what it would refuse is not published.
# withdraw: `live-N` goes. A server that has installed it keeps it. It can be published again, with a new signature:
#   one older than half an hour is refused.
# return: `test-N+1` is made from the return documents that were signed together with N, and the image they name. A test
#   server then offers it, and publishes it like any version.
#
# Needs gh with GH_TOKEN and GH_REPO. DIR is empty, for the files. Nothing here has a key.
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
SIGNERS="${SIGNERS:-$ROOT/deploy/release-signers}"
refuse() { echo "refused: $*" >&2; exit 1; }
[ "$#" -ge 2 ] || refuse "which action, and which release?"
action="$1" sequence="$2"
[[ "$sequence" =~ ^[1-9][0-9]{0,8}$ ]] || refuse "the release is a number"

# The published releases of CLASS, newest first.
released() {
  gh api --paginate "repos/$GH_REPO/releases?per_page=100" -q '.[] | select(.draft | not) | .tag_name' |
    sed -nE "s/^$1-([1-9][0-9]{0,8})\$/\1/p" | sort -rn
}
# verify CLASS DOCUMENT INSTALLED ARGS… : as a server of CLASS would, over the first version it may follow.
verify() {
  local class="$1" document="$2" installed="$3"
  shift 3
  bash "$ROOT/scripts/deploy/juristid-verify-release.sh" --release "$document" --signature "$document.sig" --signers "$SIGNERS" \
    --key-class "$class" --installed-sequence "$installed" --running-revision "$(jq -r '.follows[0]' "$document")" \
    --host-version 9999 "$@"
}
# fresh PUBLICATION: signed within half an hour. It and its signature are public once they were used, so without this
# anybody who may start the workflow could send them again after the version was taken back.
fresh() {
  local now at
  now="${JURISTID_UPDATE_NOW:-$(date +%s)}"
  at="$(jq -r '.published_at | fromdate' "$1" 2>/dev/null)" && [[ "$at" =~ ^[0-9]{1,12}$ ]] || refuse "when it was signed cannot be read"
  [ "$at" -le $((now + 60)) ] || refuse "it is signed in the future: look at the test server's clock"
  [ "$at" -ge $((now - 1800)) ] || refuse "it was signed more than half an hour ago: publish it again from the test server"
}
same='{sequence, version, revision, is_return, image}'

case "$action" in
  publish)
    [ "$#" = 5 ] || refuse "publish N PUBLICATION SIGNATURE DIR"
    publication="$3" signature="$4" dir="$5"
    newest="$(released live)"
    newest="${newest%%$'\n'*}"
    [ -z "$newest" ] || [ "$newest" -lt "$sequence" ] || refuse "live-$newest is published already"
    gh release download "test-$sequence" -D "$dir/from"
    mkdir "$dir/to"
    cp "$dir/from/live-release.json" "$dir/to/release.json"
    cp "$dir/from/live-release.json.sig" "$dir/to/release.json.sig"
    cp "$publication" "$dir/to/publication.json"
    cp "$signature" "$dir/to/publication.json.sig"
    [ "$(jq -r .sequence "$dir/to/release.json")" = "$sequence" ] || refuse "its document is of another release"
    archive="$(jq -r .image.archive "$dir/to/release.json")"
    [[ "$archive" =~ ^juristid-main-web-[0-9a-f]{12}\.tar\.gz$ ]] || refuse "the archive's name"
    cp "$dir/from/$archive" "$dir/to/$archive"
    verify live "$dir/to/release.json" $((sequence - 1)) --publication "$dir/to/publication.json" \
      --publication-signature "$dir/to/publication.json.sig" --archive "$dir/to/$archive"
    fresh "$dir/to/publication.json"
    # A tag left by one that was taken back is used again.
    gh release create "live-$sequence" --target main --latest=false --title "$(jq -r .version "$dir/to/release.json")" \
      --notes "Published for the live servers, with both signatures." "$dir"/to/*
    ;;
  withdraw)
    gh release delete "live-$sequence" --yes
    ;;
  return)
    [ "$#" = 3 ] || refuse "return N DIR"
    dir="$3"
    next=$((sequence + 1))
    newest="$(released test)"
    [ "${newest%%$'\n'*}" = "$sequence" ] || refuse "test-$sequence is not the newest release"
    gh release download "test-$sequence" -D "$dir/from" -p '*.json' -p '*.sig'
    [ -f "$dir/from/test-return.json" ] && [ -f "$dir/from/live-return.json" ] || refuse "test-$sequence was signed without a way back"
    mkdir "$dir/to"
    cp "$dir/from/test-return.json" "$dir/to/release.json"
    cp "$dir/from/test-return.json.sig" "$dir/to/release.json.sig"
    [ "$(jq -r '"\(.sequence) \(.is_return)"' "$dir/to/release.json")" = "$next true" ] || refuse "its document is not the way back"
    cp "$dir/from/live-return.json" "$dir/to/live-release.json"
    cp "$dir/from/live-return.json.sig" "$dir/to/live-release.json.sig"
    ssh-keygen -Y verify -f "$SIGNERS" -I juristid-release-live -n juristid-release-live \
      -s "$dir/to/live-release.json.sig" <"$dir/to/live-release.json" >/dev/null || refuse "no valid live signature"
    [ "$(jq -cS "$same" "$dir/to/live-release.json")" = "$(jq -cS "$same" "$dir/to/release.json")" ] ||
      refuse "the two documents are not of one version"
    archive="$(jq -r .image.archive "$dir/to/release.json")"
    [[ "$archive" =~ ^juristid-main-web-[0-9a-f]{12}\.tar\.gz$ ]] || refuse "the archive's name"
    holder="$(gh api --paginate "repos/$GH_REPO/releases?per_page=100" \
      -q ".[] | select(.draft | not) | select(.tag_name | test(\"^test-\")) | select(any(.assets[]; .name == \"$archive\")) | .tag_name")"
    holder="${holder%%$'\n'*}"
    [ -n "$holder" ] || refuse "no release holds $archive"
    gh release download "$holder" -D "$dir/to" -p "$archive"
    verify test "$dir/to/release.json" "$sequence" --archive "$dir/to/$archive"
    gh release create "test-$next" --target main --latest=false --title "$(jq -r .version "$dir/to/release.json"), the way back, for the test server" \
      --notes "Signed by GitHub together with test-$sequence." "$dir"/to/*
    ;;
  *) refuse "publish, withdraw or return" ;;
esac
