#!/usr/bin/env bash
# Is this release.json one this server may install? (docs/adr/0272)
#
#   juristid-verify-release.sh --release FILE --signature FILE --signers FILE
#       --key-class live|test --installed-sequence N --running-revision SHA
#       --host-version N [--publication FILE --publication-signature FILE]
#       [--archive FILE] [--loaded-image-id sha256:HEX]
#
# In this order, and the first failure ends it:
#
#   1. the signature, over the file's exact bytes, by a key in --signers for this server's
#      class. Nothing in the file is read before that. The class is in the signature's
#      namespace and in the signer's name, so a test signature is not a live one even if a
#      key were listed under the wrong name. A live server wants a second one, by another key:
#      publication.json, which names exactly this release.json. The first says GitHub built it
#      from main, the second that it ran on the test server and a person published it there;
#   2. the shape: every field, and no other (the rules of scripts/ci/release_json.py);
#   3. this server: its class, a sequence number above the installed one, a running version
#      the release may follow, host files new enough;
#   4. with --archive, its size and SHA-256; with --loaded-image-id, the loaded image.
#
# Exit 0 and one line; 1 refused, with the reason; 3 when only the host files are too old, which
# waits for IT and is not an attack or a fault; 64 for wrong arguments. When it may be
# installed is the updater's question, not this one's.
#
# Reads files only: no Docker, no network. Needs ssh-keygen (OpenSSH 8.2+), jq and sha256sum.
set -euo pipefail

usage() { sed -n '4,7p' "$0" >&2; exit 64; }
refuse() { echo "release refused: $*" >&2; exit 1; }

RELEASE="" SIGNATURE="" SIGNERS="" CLASS="" INSTALLED="" RUNNING="" HOST="" ARCHIVE="" LOADED=""
PUBLICATION="" PUBLICATION_SIGNATURE=""
while [ "$#" -gt 0 ]; do
  [ "$#" -ge 2 ] || usage
  case "$1" in
    --release) RELEASE="$2" ;;
    --signature) SIGNATURE="$2" ;;
    --signers) SIGNERS="$2" ;;
    --key-class) CLASS="$2" ;;
    --installed-sequence) INSTALLED="$2" ;;
    --running-revision) RUNNING="$2" ;;
    --host-version) HOST="$2" ;;
    --publication) PUBLICATION="$2" ;;
    --publication-signature) PUBLICATION_SIGNATURE="$2" ;;
    --archive) ARCHIVE="$2" ;;
    --loaded-image-id) LOADED="$2" ;;
    *) usage ;;
  esac
  shift 2
done
case "$CLASS" in live | test) ;; *) usage ;; esac
[[ "$INSTALLED" =~ ^(0|[1-9][0-9]{0,8})$ ]] || usage
[[ "$HOST" =~ ^[1-9][0-9]{0,3}$ ]] || usage
[[ "$RUNNING" =~ ^[0-9a-f]{40}$ ]] || usage
needed=("$RELEASE" "$SIGNATURE" "$SIGNERS")
if [ "$CLASS" = live ]; then
  needed+=("$PUBLICATION" "$PUBLICATION_SIGNATURE")
elif [ -n "$PUBLICATION$PUBLICATION_SIGNATURE" ]; then
  usage # a test server is where a release is published from
fi
for file in "${needed[@]}"; do
  [ -f "$file" ] || refuse "missing file: ${file:-(not named)}"
done
for tool in ssh-keygen jq sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || refuse "$tool is not installed"
done
[ "$(wc -c <"$RELEASE")" -le 65536 ] || refuse "release.json is larger than 64 KiB"
[ "$CLASS" = test ] || [ "$(wc -c <"$PUBLICATION")" -le 4096 ] || refuse "publication.json is larger than 4 KiB"

# One copy, so the bytes that were signed are the bytes that are read.
WORK="$(mktemp -d)"
trap 'rm -rf -- "$WORK"' EXIT
cp -- "$RELEASE" "$WORK/release.json"
DOC="$WORK/release.json"

# -- 1. the signature
ssh-keygen -Y verify -f "$SIGNERS" -I "juristid-release-$CLASS" -n "juristid-release-$CLASS" \
  -s "$SIGNATURE" <"$DOC" >/dev/null 2>&1 ||
  refuse "no valid $CLASS signature"

if [ "$CLASS" = live ]; then
  cp -- "$PUBLICATION" "$WORK/publication.json"
  PAPER="$WORK/publication.json"
  # One key under both names would make two signatures out of one.
  listed() { awk -v name="juristid-$1-live" 'index("," $1 ",", "," name ",")' "$SIGNERS" | grep -oE 'AAAA[A-Za-z0-9+/=]+' | sort -u || true; }
  [ -z "$({ listed release; listed publish; } | sort | uniq -d)" ] || refuse "one key is listed for both signatures"
  ssh-keygen -Y verify -f "$SIGNERS" -I juristid-publish-live -n juristid-publish-live \
    -s "$PUBLICATION_SIGNATURE" <"$PAPER" >/dev/null 2>&1 ||
    refuse "no valid publication signature"
  jq --sort-keys --ascii-output --indent 2 . "$PAPER" >"$WORK/again.json" 2>/dev/null || refuse "publication.json is not JSON"
  cmp -s "$PAPER" "$WORK/again.json" || refuse "publication.json is not in the form it is written in"
  [ "$(jq -r '
    type == "object"
    and keys == ["format", "key_class", "published_at", "release_sha256", "sequence", "urgent"]
    and .format == 1 and .key_class == "live" and (.urgent | type) == "boolean"
    and (.published_at | type == "string" and (. as $t | try (fromdateiso8601 | todateiso8601 == $t) catch false))
    ' "$PAPER" 2>/dev/null)" = true ] || refuse "publication.json has another shape"
  [ "$(jq -r .release_sha256 "$PAPER")" = "$(sha256sum <"$DOC" | cut -d' ' -f1)" ] ||
    refuse "publication.json is for another release"
fi

# -- 2. the shape
#
# jq keeps the last of two equal keys, so the file must be exactly what the builder writes:
# sorted, two spaces, one document. A repeated key or a trailing byte is then a difference.
jq --sort-keys --ascii-output --indent 2 . "$DOC" >"$WORK/again.json" 2>/dev/null || refuse "not JSON"
cmp -s "$DOC" "$WORK/again.json" || refuse "not in the form the builder writes"
# shellcheck disable=SC2016 # $names belong to jq
bad="$(jq -r '
  def whole($low; $high): type == "number" and . == floor and . >= $low and . <= $high;
  def text($shape): type == "string" and test("\\A(?:" + $shape + ")\\z");
  def flag: type == "boolean";
  def texts($shape): type == "array" and all(.[]; text($shape)) and (unique | length) == length;
  def moment: text("20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
    and (. as $t | try (fromdateiso8601 | todateiso8601 == $t) catch false);
  def unseen: . < 32 or (. >= 127 and . <= 159) or (. >= 8203 and . <= 8207)
    or (. >= 8232 and . <= 8238) or (. >= 8288 and . <= 8303)
    or (. >= 55296 and . <= 57343) or . == 65279;
  def line: type == "string" and length >= 1 and length <= 2000 and (explode | all(.[]; unseen | not));
  def change: type == "object" and keys == ["lines","revision","version"]
    and (.version | text("r[1-9][0-9]{0,4}(-[a-z0-9]{1,16})?")) and (.revision | text("[0-9a-f]{40}"))
    and (.lines | type) == "array" and all(.lines[]; line);
  def step: type == "array" and length >= 1 and (.[0] | text("[a-z][a-z0-9_]*"))
    and all(.[1:][]; text("[A-Za-z0-9_.,:=/@-]{1,200}"));
  if type != "object" then "not an object"
  elif keys != ["changes","data_steps","follows","format","host_version","image","is_return","key_class",
      "kind","migrations","not_before","previous_works_on_schema","revision","search_rebuild",
      "sequence","version"] then "keys differ"
  elif (.image | type) != "object" or (.image | keys) !=
      ["archive","archive_bytes","archive_sha256","id","tag"] then "image: keys differ"
  elif (.revision | text("[0-9a-f]{40}")) | not then "revision"
  else
    .revision as $revision | $revision[0:12] as $short |
    [ (if (.changes | type) == "array" and (.changes | length >= 1 and length <= 20)
        and all(.changes[]; change) and .changes[0].revision == $revision
        and (.changes | map(.revision) | unique | length) == (.changes | length)
        then empty else "changes" end),
      (if .format | whole(1; 1) then empty else "format" end),
      (if .key_class | IN("test", "live") then empty else "key_class" end),
      (if .sequence | whole(1; 999999999) then empty else "sequence" end),
      (if .version | text("r[1-9][0-9]{0,4}(-[a-z0-9]{1,16})?") then empty else "version" end),
      (if .kind | IN("ordinary", "chosen", "urgent") then empty else "kind" end),
      (if .is_return | flag then empty else "is_return" end),
      (if .kind == "chosen" then (.not_before | moment) else .not_before == null end
        | if . then empty else "not_before" end),
      (if (.follows | texts("[0-9a-f]{40}")) and (.follows | length >= 1)
        and (.follows | index($revision) == null) then empty else "follows" end),
      (if .image.id | text("sha256:[0-9a-f]{64}") then empty else "image.id" end),
      (if .image.tag == "juristid-main-web:" + $short then empty else "image.tag" end),
      (if .image.archive == "juristid-main-web-" + $short + ".tar.gz" then empty
        else "image.archive" end),
      (if .image.archive_sha256 | text("[0-9a-f]{64}") then empty else "image.archive_sha256" end),
      (if .image.archive_bytes | whole(1; 20000000000) then empty else "image.archive_bytes" end),
      (if .migrations | texts("[a-z][a-z0-9_]*\\.[0-9]{4}_[a-z0-9_]+") then empty
        else "migrations" end),
      (if .previous_works_on_schema | flag then empty else "previous_works_on_schema" end),
      (if (.data_steps | type) == "array" and all(.data_steps[]; step) then empty
        else "data_steps" end),
      (if .search_rebuild | flag then empty else "search_rebuild" end),
      (if .host_version | whole(1; 9999) then empty else "host_version" end),
      (if .is_return == true and (.kind != "urgent" or .migrations != [] or .data_steps != [])
        then "a return is urgent and changes no data" else empty end),
      (if .kind == "ordinary" and .migrations != [] and .previous_works_on_schema != true
        then "the previous version is not proven on the new schema" else empty end),
      (if .kind == "ordinary" and .data_steps != []
        then "a release that changes data is not an ordinary one" else empty end)
    ] | join("; ")
  end' "$DOC" 2>/dev/null)" || refuse "the document cannot be judged"
[ -z "$bad" ] || refuse "$bad"
field() { jq -r "$1" "$DOC"; }

# -- 3. this server
[ "$(field .key_class)" = "$CLASS" ] || refuse "it is for a $(field .key_class) server, this is a $CLASS one"
sequence="$(field .sequence)"
[ "$CLASS" = test ] || [ "$(jq -r .sequence "$PAPER")" = "$sequence" ] || refuse "publication.json is for another release"
[ "$sequence" -gt "$INSTALLED" ] || refuse "sequence $sequence is not above the installed $INSTALLED"
[ "$(jq -r --arg r "$RUNNING" '.follows | index($r) != null' "$DOC")" = true ] ||
  refuse "it does not follow the running version ${RUNNING:0:12}"

# -- 4. the image
if [ -n "$ARCHIVE" ]; then
  [ -f "$ARCHIVE" ] || refuse "missing archive"
  [ "$(wc -c <"$ARCHIVE" | tr -d ' ')" = "$(field .image.archive_bytes)" ] || refuse "the archive has another size"
  actual="$(sha256sum <"$ARCHIVE" | cut -d' ' -f1)"
  [ "$actual" = "$(field .image.archive_sha256)" ] || refuse "the archive hashes to $actual"
fi
if [ -n "$LOADED" ]; then
  [ "$LOADED" = "$(field .image.id)" ] || refuse "the loaded image is $LOADED"
fi

needs="$(field .host_version)"
if [ "$needs" -gt "$HOST" ]; then
  echo "release waits: it needs host files version $needs, this server has $HOST" >&2
  exit 3
fi
echo "release $(field .version) sequence $sequence $(field .kind) $(field .revision) may be installed"
