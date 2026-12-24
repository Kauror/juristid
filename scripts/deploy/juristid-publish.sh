#!/usr/bin/env bash
# The test server's half of «Avalda Koja serverile»: sign what runs here for the live servers (docs/adr/0280).
#
#   juristid-publish.sh --config FILE
#
# Runs every minute, after juristid-update-tick.sh. Without the three UPDATE_PUBLISH_… settings it does nothing,
# and on a live server it refuses. It
#
#   1. tells the app what may be published: the version that runs here, when every check below holds; and what is
#      published, which may be taken back;
#   2. takes a request from the app, checks everything again, decrypts the passphrase in memory, signs
#      publication.json with the publishing key, and starts publish-release.yml at GitHub with it;
#   3. looks whether GitHub did it, for ten minutes, and tells the app.
#
# WHAT IS CHECKED. The app's request is a number and a fingerprint, and decides nothing:
#
#   - the updater installed this version, its watching ended well, and nothing happened since;
#   - no update is half done or failed, nothing is paused, and no way back from the version is on offer;
#   - every running service of ours runs the very image the updater checked, and Docker restarted none;
#   - the app answers;
#   - GitHub signed the document for live servers, and it names the same version, commit and image as the
#     signed one that was installed here.
#
# A withdrawal needs no signature and none of those checks: it can only take an offer away. The app is told of the
# newest published version whatever this server is doing, and may ask for that one.
#
# WHAT IS SECRET: the publishing key (locked with the passphrase; one without is refused), the key that opens
# the passphrase, and a GitHub token that can only start workflows. Files of root's, mode 600. The passphrase
# is only ever in memory: in a folder of a memory file system, removed as soon as the signature is made.
#
# A power cut before GitHub was asked ends the request as failed: the passphrase is gone, and a person asks again.
#
# EXIT STATUS: 0 nothing to do or done; 1 the settings are wrong.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"
umask 077
# To stderr: what `offer` writes to stdout is for the app.
note() { printf '%s\n' "$*" >&2; }

[ "$#" = 2 ] && [ "$1" = --config ] || { sed -n '4p' "$0" >&2; exit 64; }
CONFIG="$2"
[ -f "$CONFIG" ] || exit 0
setting() { update_setting "$CONFIG" "$1"; }
KEY="$(setting UPDATE_PUBLISH_KEY_FILE)"
SEALING="$(setting UPDATE_PUBLISH_SEALING_KEY_FILE)"
TOKEN="$(setting UPDATE_PUBLISH_TOKEN_FILE)"
[ -n "$KEY$SEALING$TOKEN" ] || exit 0
SIGNERS="$(setting UPDATE_SIGNERS_FILE)"
DATA_ROOT="$(setting UPDATE_DATA_ROOT)"
REPOSITORY="$(setting UPDATE_REPOSITORY)"
MEMORY="${JURISTID_MEMORY_DIR:-/run}"
wrong() { note "publishing is off: $*"; exit 1; }

[ "$(setting UPDATE_KEY_CLASS)" = test ] && [ "$(instance_kind "$DATA_ROOT/config/juristid.env")" = test ] ||
  wrong "a version is published from a test server"
[[ "$REPOSITORY" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || wrong "UPDATE_REPOSITORY"
for file in "$KEY" "$SEALING" "$TOKEN"; do
  [ -f "$file" ] && [ -O "$file" ] && [[ "$(stat -c %a "$file")" =~ ^[46]00$ ]] ||
    wrong "a secret file is missing, or others can read it"
done
! ssh-keygen -y -P '' -f "$KEY" >/dev/null 2>&1 </dev/null || wrong "the publishing key has no passphrase"
[[ "$(stat -f -c %T "$MEMORY")" =~ ^(tmpfs|ramfs)$ ]] || wrong "$MEMORY is not in memory"

STATE="$DATA_ROOT/update"
MINE="$STATE/publish"
mkdir -p "$MINE"
exec 8>"$STATE/tick.lock"
flock -n 8 || exit 0
NOW="${JURISTID_UPDATE_NOW:-$(date +%s)}"
moment() { date -u -d "@$1" +%FT%TZ; }

SECRET=""
forget() { [ -z "$SECRET" ] || rm -rf -- "$SECRET"; SECRET=""; }
trap forget EXIT

# -- what runs here, and may it be published? ----------------------------------------------------

installed() { sed -n "s/^$1=//p" "$STATE/installed" 2>/dev/null || true; }
SEQUENCE="$(installed SEQUENCE)"
REVISION="$(installed REVISION)"
IMAGE_ID="$(installed IMAGE_ID)"
DIR="$MINE/${SEQUENCE:-0}"
LIVE="$DIR/live-release.json"

signed_by_github() {
  ssh-keygen -Y verify -f "$SIGNERS" -I "juristid-release-$1" -n "juristid-release-$1" -s "$2.sig" <"$2" >/dev/null 2>&1
}
# papers TAG CLASS FILE AS: a signed document of a release, fetched once. A bad one is not kept.
papers() {
  local file url="https://github.com/$REPOSITORY/releases/download/$1"
  for file in "" .sig; do
    [ -f "$4$file" ] || fetch "$url/$3$file" "$4$file" 65536 || { note "$1 is not complete"; return 1; }
  done
  signed_by_github "$2" "$4" || { rm -f -- "$4" "$4.sig"; note "$1: $3 has no signature of GitHub's"; return 1; }
}

services_are_as_installed() {
  local container image restarts state found=0
  while IFS='|' read -r container image; do
    [[ "$image" == juristid-main-web:* ]] || continue
    IFS='|' read -r image restarts state < <(docker inspect --format '{{.Image}}|{{.RestartCount}}|{{.State.Status}}' "$container")
    [ "$image" = "$IMAGE_ID" ] || { note "a service runs another image"; return 1; }
    [ "$restarts" = 0 ] && [ "$state" = running ] || { note "a service was restarted since it was opened"; return 1; }
    found=1
  done < <(docker ps --filter "label=com.docker.compose.project=$JURISTID_PRODUCTION_PROJECT" --format '{{.ID}}|{{.Image}}')
  [ "$found" = 1 ] || { note "nothing of ours runs"; return 1; }
}
answers() {
  local web
  web="$(stack_container web)"
  [ -n "$web" ] && timeout 60 docker exec "$web" python -c \
    "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=20)" </dev/null >/dev/null 2>&1 8>&-
}

# good: everything under WHAT IS CHECKED holds now.
good() {
  [[ "$SEQUENCE" =~ ^[1-9][0-9]{0,8}$ && "$IMAGE_ID" =~ ^sha256:[0-9a-f]{64}$ ]] ||
    { note "the updater has not installed what runs"; return 1; }
  [ ! -e "$STATE/journal" ] && [ ! -e "$STATE/NEEDS-A-PERSON" ] && [ ! -e "$STATE/PAUSED" ] ||
    { note "an update is unfinished, failed or paused"; return 1; }
  [[ "$(tail -n 1 "$STATE/history.log" 2>/dev/null)" == *" sequence=$SEQUENCE result=installed "* ]] ||
    { note "the last update is not this version's"; return 1; }
  [ "$(jq -r '.offer.is_return' "$STATE/report" 2>/dev/null)" != true ] ||
    { note "a way back from this version is on offer"; return 1; }
  mkdir -p "$DIR"
  papers "test-$SEQUENCE" test release.json "$DIR/release.json" &&
    papers "test-$SEQUENCE" live live-release.json "$LIVE" || return 1
  # shellcheck disable=SC2016 # $names belong to jq
  jq -e --slurpfile here "$DIR/release.json" --arg revision "$REVISION" --argjson sequence "$SEQUENCE" '
    def same: {sequence, version, revision, is_return, image};
    .key_class == "live" and $here[0].key_class == "test" and .sequence == $sequence and .revision == $revision
    and same == ($here[0] | same)' "$LIVE" >/dev/null || { note "the two signed documents are not of one version"; return 1; }
  services_are_as_installed || return 1
  answers || { note "the app does not answer"; return 1; }
}
fingerprint() { sha256sum <"$1" | cut -d' ' -f1; }

# -- what GitHub has ---------------------------------------------------------------------------------

# ask SEQUENCE: is it published now? Written to `seen`: when it was asked, and since when it is, or `no`.
ask() {
  local code at
  code="$(curl --silent --show-error --proto '=https' --connect-timeout 20 --max-time 60 --max-filesize 2000000 \
    --output "$MINE/tag.json" --write-out '%{http_code}' \
    "https://api.github.com/repos/$REPOSITORY/releases/tags/live-$1" 8>&-)" || return 1
  case "$code" in
    200) at="$(jq -r 'if .draft then "no" else .published_at end' "$MINE/tag.json")" ;;
    404) at=no ;;
    *) return 1 ;;
  esac
  printf '%s %s %s\n' "$NOW" "$1" "$at" >"$MINE/seen"
}
# live: the published live releases, newest first, as SEQUENCE and since when: the timer's last list, and what `ask`
# found out after it.
live() {
  local at="" sequence="" found="" listed
  listed="$(cat "$STATE/last-contact" 2>/dev/null || echo 0)"
  read -r at sequence found 2>/dev/null <"$MINE/seen" && [ "$at" -ge "$listed" ] || sequence=""
  {
    [ -z "$sequence" ] || [ "$found" = no ] || printf '%s %s\n' "$sequence" "$found"
    [ ! -f "$STATE/releases.json" ] ||
      jq -r '.[] | select(.draft | not) | "\(.tag_name) \(.published_at)"' "$STATE/releases.json" |
      sed -nE 's/^live-([1-9][0-9]{0,8}) /\1 /p' | { grep -v "^${sequence:-none} " || true; }
  } | sort -rn
}

# offer: the version that runs here, as the app is told of it. Fails when it may not be published.
offer() {
  local before=""
  [ -f "$STATE/releases.json" ] && good || return 1
  read -r before _ < <(live) || true
  [ -z "$before" ] || [ "$before" -lt "$SEQUENCE" ] || { note "live-$before is published already"; return 1; }
  if [ -n "$before" ]; then
    papers "live-$before" live release.json "$MINE/live-$before.json" || return 1
    before="$(jq -r .revision "$MINE/live-$before.json")"
  fi
  openssl pkey -in "$SEALING" -pubout -out "$MINE/sealing.pub" 2>/dev/null || { note "the sealing key cannot be read"; return 1; }
  # What a live server has not had yet. A return names no changes.
  # shellcheck disable=SC2016 # $names belong to jq
  jq --ascii-output --arg fingerprint "$(fingerprint "$LIVE")" --arg before "$before" --rawfile sealing "$MINE/sealing.pub" '
    {sequence, version, is_return, fingerprint: $fingerprint, sealing_key: $sealing,
      changes: (if .is_return then [] else (.changes | map(.revision) | index($before)) as $until
        | .changes[0:($until // (.changes | length))] | map(.lines[]) end)}' "$LIVE"
}
# published: the newest live release, which may be taken back whatever this server is doing. Fails when there is none.
published() {
  local sequence="" at="" paper
  read -r sequence at < <(live) || true
  [ -n "$sequence" ] || return 1
  paper="$MINE/live-$sequence.json"
  papers "live-$sequence" live release.json "$paper" || return 1
  # shellcheck disable=SC2016 # $names belong to jq
  jq --arg fingerprint "$(fingerprint "$paper")" --arg at "$at" '{sequence, version, fingerprint: $fingerprint, published_at: $at}' "$paper"
}
OFFERED="" PUBLISHED=""
# report: tell the app, when it changed and every quarter of an hour.
report() {
  if offer >"$MINE/may-publish"; then OFFERED=1; else echo null >"$MINE/may-publish"; fi
  if published >"$MINE/may-withdraw"; then
    PUBLISHED="$(jq -r '"\(.sequence) \(.fingerprint)"' "$MINE/may-withdraw")"
  else
    echo null >"$MINE/may-withdraw"
  fi
  jq --slurp --ascii-output '{offer: .[0], published: .[1]}' "$MINE/may-publish" "$MINE/may-withdraw" >"$MINE/offer.new"
  printf '%s' "$NOW" >"$MINE/looked"
  if cmp -s "$MINE/offer.new" "$MINE/offer" && [ "$((NOW - $(cat "$MINE/told" 2>/dev/null || echo 0)))" -lt 890 ]; then
    return 0
  fi
  app_command publishing <"$MINE/offer.new" >/dev/null 2>"$MINE/errors" ||
    { note "the app was not told: $(tail -n 1 "$MINE/errors")"; return 1; }
  mv -f -- "$MINE/offer.new" "$MINE/offer"
  printf '%s' "$NOW" >"$MINE/told"
}

# -- the request at hand ---------------------------------------------------------------------------

# `open` holds it from before it is taken until its end is written to `answer`: ID KIND SEQUENCE PHASE TIME.
# `answer` stays until the app has it: ID STATE REASON.
put() { printf '%s\n' "$2" >"$MINE/$1.new"; sync "$MINE/$1.new" 2>/dev/null || sync; mv -f -- "$MINE/$1.new" "$MINE/$1"; }
end() {
  note "the request ended: $2 ${3:--}"
  put answer "$1 $2 ${3:--}"
  rm -f -- "$MINE/open"
}
tell_answer() {
  local id state reason rc=0 also=()
  [ -s "$MINE/answer" ] || return 0
  read -r id state reason <"$MINE/answer"
  [ "$reason" = - ] || also=(--reason "$reason")
  app_command publish-result "$id" "$state" ${also[@]+"${also[@]}"} </dev/null >/dev/null 2>"$MINE/errors" || rc=$?
  [ "$rc" = 0 ] || [ "$rc" = 3 ] || { note "the app could not be told yet"; return 0; }
  rm -f -- "$MINE/answer"
}

# sign ID SEALED URGENT: publication.json and its signature in $DIR. 2: the passphrase does not open the key.
sign() {
  local paper="$DIR/publication.json" rc=0
  SECRET="$(mktemp -d "$MEMORY/juristid-publish.XXXXXX")"
  base64 -d <<<"$2" 2>/dev/null | openssl pkeyutl -decrypt -inkey "$SEALING" -pkeyopt rsa_padding_mode:oaep \
    -pkeyopt rsa_oaep_md:sha256 -pkeyopt rsa_mgf1_md:sha256 >"$SECRET/both" 2>/dev/null ||
    { note "the passphrase could not be opened"; return 1; }
  # It was typed for this request and for no other.
  [ "$(head -n 1 "$SECRET/both")" = "$1" ] || { note "the passphrase belongs to another request"; return 1; }
  tail -n +2 "$SECRET/both" >"$SECRET/word"
  # shellcheck disable=SC2016 # $names belong to jq
  jq -n --sort-keys --ascii-output --indent 2 --arg at "$(moment "$NOW")" --arg sha "$(fingerprint "$LIVE")" \
    --argjson sequence "$SEQUENCE" --argjson urgent "$3" \
    '{format: 1, key_class: "live", published_at: $at, release_sha256: $sha, sequence: $sequence, urgent: $urgent}' >"$paper"
  rm -f -- "$paper.sig"
  with_word() { SSH_ASKPASS="$SCRIPT_DIR/juristid-askpass.sh" SSH_ASKPASS_REQUIRE=force JURISTID_PASSPHRASE_FILE="$SECRET/word" "$@" </dev/null >/dev/null 2>&1; }
  with_word ssh-keygen -y -f "$KEY" || rc=2
  [ "$rc" != 0 ] || with_word ssh-keygen -q -Y sign -f "$KEY" -n juristid-publish-live "$paper" || rc=1
  forget
  [ "$rc" = 0 ] || { note "nothing was signed"; return "$rc"; }
  ssh-keygen -Y verify -f "$SIGNERS" -I juristid-publish-live -n juristid-publish-live -s "$paper.sig" <"$paper" >/dev/null 2>&1 ||
    { note "the publishing key is not one $SIGNERS lists"; return 1; }
}

# dispatch KIND SEQUENCE: start the workflow. The token goes to curl through a pipe.
dispatch() {
  local token paper=/dev/null signature=/dev/null
  token="$(tr -d '\r\n' <"$TOKEN")"
  [[ "$token" =~ ^[A-Za-z0-9_]{20,255}$ ]] || { note "the GitHub token cannot be read"; return 1; }
  [ "$1" != PUBLISH ] || { paper="$DIR/publication.json" signature="$paper.sig"; }
  # shellcheck disable=SC2016 # $names belong to jq
  jq -n --arg action "$(tr '[:upper:]' '[:lower:]' <<<"$1")" --arg sequence "$2" --rawfile paper "$paper" --rawfile signature "$signature" \
    '{ref: "main", inputs: {action: $action, sequence: $sequence, publication: $paper, signature: $signature}}' >"$MINE/dispatch.json"
  curl --fail --silent --show-error --proto '=https' --connect-timeout 20 --max-time 60 --output /dev/null \
    --config <(printf 'header = "Authorization: Bearer %s"\n' "$token") --header 'Accept: application/vnd.github+json' \
    --data-binary "@$MINE/dispatch.json" \
    "https://api.github.com/repos/$REPOSITORY/actions/workflows/publish-release.yml/dispatches" 8>&-
}

# handle ID KIND SEQUENCE FINGERPRINT URGENT
handle() {
  local sealed rc=0
  put open "$1 $2 $3 taken $NOW"
  sealed="$(app_command publish-take "$1" </dev/null 2>"$MINE/errors")" || rc=$?
  if [ "$rc" = 3 ]; then rm -f -- "$MINE/open"; return; fi
  # Not reached: it may be taken or not. If it is not, it is asked again in a minute.
  [ "$rc" = 0 ] || { end "$1" FAILED; return; }
  if [ "$2" = WITHDRAW ]; then
    [ "$3 $4" = "$PUBLISHED" ] || { note "sequence $3 is not what is published"; end "$1" FAILED; return; }
  else
    [ "$3" = "$SEQUENCE" ] && [ -n "$OFFERED" ] && [ "$4" = "$(fingerprint "$LIVE")" ] ||
      { note "sequence $3 is not what may be published"; end "$1" FAILED; return; }
    sign "$1" "$sealed" "$5" || rc=$?
    forget
    case "$rc" in 0) ;; 2) end "$1" FAILED PASSPHRASE; return ;; *) end "$1" FAILED; return ;; esac
  fi
  put open "$1 $2 $3 sent $NOW"
  dispatch "$2" "$3" || { end "$1" FAILED NO_CONTACT; return; }
  note "GitHub was asked: $2 $3"
}

ASKED=""
if [ -s "$MINE/open" ]; then
  read -r id kind sequence phase at <"$MINE/open"
  if [ "$phase" = taken ]; then
    end "$id" FAILED
  elif ask "$sequence"; then
    read -r _ _ found <"$MINE/seen"
    if { [ "$kind" = PUBLISH ] && [ "$found" != no ]; } || { [ "$kind" = WITHDRAW ] && [ "$found" = no ]; }; then
      end "$id" DONE
    fi
  fi
  [ ! -s "$MINE/open" ] || [ "$((NOW - at))" -lt 600 ] || end "$id" FAILED LATE
elif [ ! -s "$MINE/answer" ]; then
  database="$(stack_container db)"
  waiting="$([ -z "$database" ] || timeout 60 docker exec "$database" psql -X -U juristid -d juristid -At -c \
    "SELECT count(*) FROM version_update_publication WHERE state = 'WAITING'" </dev/null 2>/dev/null 8>&- || true)"
  if [ "$waiting" = 1 ]; then
    ASKED="$(app_command publish-due </dev/null 2>"$MINE/errors")" || { note "the app could not be asked"; ASKED=""; }
  fi
fi

if [ -n "$ASKED" ] || [ -s "$MINE/answer" ] || [ "$((NOW - $(cat "$MINE/looked" 2>/dev/null || echo 0)))" -ge 290 ]; then
  report || true
fi
if [[ "$ASKED" =~ ^([0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12})\ (PUBLISH|WITHDRAW)\ ([1-9][0-9]{0,8})\ ([0-9a-f]{64})\ (true|false)$ ]]; then
  handle "${BASH_REMATCH[1]}" "${BASH_REMATCH[3]}" "${BASH_REMATCH[4]}" "${BASH_REMATCH[5]}" "${BASH_REMATCH[6]}"
elif [ -n "$ASKED" ] && [ "$ASKED" != NOTHING ]; then
  note "the app's answer cannot be read"
fi
tell_answer
