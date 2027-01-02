#!/usr/bin/env bash
# The updater's timer: what can be installed, and did an administrator ask for it? (docs/adr/0275)
#
#   juristid-update-tick.sh --config FILE
#
# Runs every minute (deploy/linux-server/juristid-update.timer):
#
#   1. finish an update that a power cut interrupted. That waits for nobody;
#   2. tell the app what became of the last request, until it has heard;
#   3. every 15 minutes, and just before an update, ask GitHub, without a login, for the releases tagged
#      `<class>-<sequence>`, and offer the app the newest one that is genuine, follows the
#      running version and is downloaded in full. The tag is only a hint: the signatures decide
#      (juristid-verify-release.sh). A release whose own return release is published too is
#      called off, and is not offered. A live server with UPDATE_SIGNATURES=1 reads the releases tagged
#      `test-<sequence>`, where the document GitHub signed for live servers lies (docs/adr/0287);
#   4. when a request is due, compare it with the release verified here, and run
#      juristid-update.sh, which checks everything again on its own copy.
#
# Nothing installs without a request. The updater reads three words from the app: the request's
# id, a sequence number and a fingerprint, and installs only a release it verified itself. A
# request waits while another job holds a lock or GitHub does not answer, until its time is up.
#
# WHO IS TOLD
#
# The command in UPDATE_NOTIFY, with the monitor's own arguments (-e -s -d -i): a version can be
# installed, installed, went back, needs a person, waits for IT, no contact for three days. The
# same thing at most once a day. A test server tells nobody; its status file says the same.
# Nothing is sent to GitHub.
#
# More settings, in the updater's file: UPDATE_REPOSITORY (owner/name), UPDATE_NOTIFY, and the
# hours of «tonight», UPDATE_NIGHT_FROM and UPDATE_NIGHT_UNTIL (HH:MM, the app's local time),
# which must stay clear of the nightly backup and the nightly jobs.
#
# EXIT STATUS: 0 nothing to do or done; 1 the settings are wrong; otherwise the updater's own.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"
umask 077

[ "$#" = 2 ] && [ "$1" = --config ] || { sed -n '4p' "$0" >&2; exit 64; }
CONFIG="$2"
[ -f "$CONFIG" ] || { note "no settings file at $CONFIG: updates are off"; exit 0; }
setting() { update_setting "$CONFIG" "$1"; }
KEY_CLASS="$(setting UPDATE_KEY_CLASS)"
SIGNERS="$(setting UPDATE_SIGNERS_FILE)"
DATA_ROOT="$(setting UPDATE_DATA_ROOT)"
BACKUP_ROOT="$(setting UPDATE_BACKUP_ROOT)"
REPOSITORY="$(setting UPDATE_REPOSITORY)"
NIGHT_FROM="$(setting UPDATE_NIGHT_FROM)"
NIGHT_UNTIL="$(setting UPDATE_NIGHT_UNTIL)"
NOTIFY="$(setting UPDATE_NOTIFY)"
MINIMUM_FREE_GIB="$(setting UPDATE_MINIMUM_FREE_GIB)"
SIGNATURES="$(setting UPDATE_SIGNATURES)"
clock='^([01][0-9]|2[0-3]):[0-5][0-9]$'
if ! [[ "$KEY_CLASS" =~ ^(live|test)$ && "$REPOSITORY" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ &&
  "$NIGHT_FROM" =~ $clock && "$NIGHT_UNTIL" =~ $clock && -d "$DATA_ROOT" &&
  "${MINIMUM_FREE_GIB:=10}" =~ ^[0-9]{1,5}$ && "$KEY_CLASS-${SIGNATURES:=2}" =~ ^(live-[12]|test-2)$ ]]; then
  note "$CONFIG is not complete: updates are off"
  exit 1
fi

STATE="$DATA_ROOT/update"
DOWNLOADS="$STATE/downloads"
mkdir -p "$STATE/told" "$DOWNLOADS"
chmod 700 "$STATE"
exec 8>"$STATE/tick.lock"
flock -n 8 || { note "another run is busy"; exit 0; }
NOW="${JURISTID_UPDATE_NOW:-$(date +%s)}"

# tell KEY SEVERITY TEXT: at most once a day for one KEY.
tell() {
  local importance=normal told="$STATE/told/$1" last
  note "$2 $3"
  last="$(cat "$told" 2>/dev/null || echo 0)"
  [ "$((NOW - last))" -ge 86400 ] || return 0
  [ "$(instance_kind "$DATA_ROOT/config/juristid.env")" != test ] || return 0
  case "$2" in CRIT) importance=alert ;; WARN) importance=warning ;; esac
  if [ -n "$NOTIFY" ] && [ -x "$NOTIFY" ] &&
    timeout 60 "$NOTIFY" -e "Juristid update" -s "$2 $1" -d "$3" -i "$importance" >/dev/null 2>&1 8>&-; then
    printf '%s' "$NOW" >"$told"
  else
    note "WARNING: the message could not be sent"
  fi
}

# update ARGS… : run the updater, tell how it ended, and end with it.
update() {
  local rc=0 last why=-
  "$SCRIPT_DIR/juristid-update.sh" --config "$CONFIG" "$@" 8>&- >"$STATE/last-run.log" 2>&1 || rc=$?
  cat "$STATE/last-run.log"
  rm -f -- "$STATE/looked" # so the next run says at once what can be installed now
  last="$(grep -E '^(RESULT|REFUSED|WAITS|release refused:|a person)' "$STATE/last-run.log" | tail -n 1 || true)"
  if [ ! -e "$STATE/journal" ] && [ ! -s "$STATE/answer" ]; then
    case "$last" in *"not enough free space"*) why=SPACE ;; WAITS*" lock is held"*) why=BUSY ;; esac
    write_answer "$STATE" NOT_STARTED "$why"
  fi
  send_answer "$STATE" || note "the app could not be told yet"
  case "$rc" in
    0) [[ "$last" != "RESULT installed"* ]] || { tell "installed-${SEQUENCE:-resumed}" INFO "${VERSION:-the interrupted version} is installed"; tidy; } ;;
    3) # The next run asks again. With an update half done the site may be closed meanwhile.
      [ ! -e "$STATE/journal" ] || tell unfinished CRIT "an update is unfinished and has to wait. $last" ;;
    4) tell "back-${SEQUENCE:-resumed}" WARN "the previous version is running again. $last" ;;
    5) tell needs-a-person CRIT "a person is needed. $last" ;;
    *) tell "refused-${SEQUENCE:-resumed}" WARN "the update did not start. $last" ;;
  esac
  exit "$rc"
}

# After a good update: the downloads, and the images this updater loaded itself, except the
# running one and the one before it. A test server keeps the last two of the updater's own
# backup sets; on a live one the backup's own retention decides.
tidy() {
  local tag set current previous
  rm -rf -- "${DOWNLOADS:?}"
  current="$(sed -n 's/^REVISION=//p' "$STATE/installed" | cut -c 1-12)"
  previous="$(sed -n 's/^PREVIOUS_TAG=//p' "$STATE/installed")"
  [ ! -f "$STATE/loaded" ] || while IFS= read -r tag; do
    [[ "$tag" =~ ^[0-9a-f]{12}$ ]] || continue
    [ "$tag" = "$current" ] || [ "$tag" = "$previous" ] ||
      docker image rm "juristid-main-web:$tag" </dev/null >/dev/null 2>&1 || true
  done < <(sort -u "$STATE/loaded")
  [ "$KEY_CLASS" = test ] && [ -f "$STATE/sets" ] || return 0
  while IFS= read -r set; do
    [[ "$set" == "$BACKUP_ROOT"/sets/* && "${set##*/}" =~ ^[0-9]{8}T[0-9]{6}Z$ ]] || continue
    rm -rf -- "$set"
  done < <(head -n -2 "$STATE/sets")
}

# -- 1. what is unfinished ---------------------------------------------------------------

# With a person needed, or a pause, nothing is offered and nothing starts.
HALTED=""
if [ -e "$STATE/NEEDS-A-PERSON" ]; then
  tell needs-a-person CRIT "a person is still needed. $(head -n 1 "$STATE/NEEDS-A-PERSON")"
  HALTED=1
elif [ -e "$STATE/journal" ]; then
  update --resume
fi
[ ! -e "$STATE/PAUSED" ] || { note "paused"; HALTED=1; }

[ -f "$STATE/installed" ] || { note "$STATE/installed is not there: the installation is not finished"; exit 1; }
installed() { sed -n "s/^$1=//p" "$STATE/installed"; }
INSTALLED="$(installed SEQUENCE)"
RUNNING="$(installed REVISION)"

# -- 2. what became of the last request ------------------------------------------------------

# Taken, and then the power went before anything was changed.
if [ -s "$STATE/request" ] && [ ! -s "$STATE/answer" ] && [ ! -e "$STATE/journal" ]; then
  write_answer "$STATE" NOT_STARTED
fi
send_answer "$STATE" || note "the app could not be told yet"

# A small question every minute, so that `manage.py` starts only when there is something to do.
database="$(stack_container db)"
DUE="$([ -z "$database" ] || timeout 60 docker exec "$database" psql -X -U juristid -d juristid -At -c \
  "SELECT count(*) FROM version_update_updaterequest WHERE state = 'PENDING' AND not_before <= now()" \
  </dev/null 2>/dev/null 8>&- || true)"
[ "$DUE" = 1 ] || DUE=""

# The app says which one it is, and ends one whose time is up; WAITING is the reason it then
# shows. This comes before GitHub is asked: behind a long job, or with an app that does not
# answer, a request would otherwise cost a call every minute, and GitHub allows an address 60
# an hour without a login.
WAITING="" ASKED=""
if [ -n "$DUE" ]; then
  if ! cycle_lock_is_free ||
    { [ -d "$JURISTID_HOST_LOCK" ] && ! host_lock_is_stale && [[ "$(host_lock_owner)" != "owner=update "* ]]; }; then
    WAITING=BUSY
  elif [ -e "$STATE/no-answer" ]; then
    WAITING=NO_CONTACT
  fi
  ASKED="$(app_command due ${WAITING:+--waiting "$WAITING"} </dev/null 2>"$STATE/due-errors")" ||
    { note "the app could not be asked: $(tail -n 1 "$STATE/due-errors")"; ASKED=NOTHING; }
  if [ "$ASKED" = NOTHING ]; then
    DUE=""
  elif [ -n "$HALTED" ] || [ "$WAITING" = BUSY ]; then
    note "a request waits: ${WAITING:-halted}"
    DUE=""
  fi
fi

# -- 3. what can be installed ------------------------------------------------------------------

PAPERS=(release.json release.json.sig) TAGGED="$KEY_CLASS" PREFIX=""
if [ "$SIGNATURES" = 1 ]; then
  TAGGED=test PREFIX=live- # a file's name there; here it is release.json
elif [ "$KEY_CLASS" = live ]; then
  PAPERS+=(publication.json publication.json.sig)
fi
# genuine SEQUENCE REVISION: may it follow REVISION here? The verifier's own status.
genuine() {
  local rc=0 dir="$DOWNLOADS/$1" also=()
  if [ "$SIGNATURES" = 1 ]; then
    also=(--signatures 1)
  elif [ "$KEY_CLASS" = live ]; then
    also=(--publication "$dir/publication.json" --publication-signature "$dir/publication.json.sig")
  fi
  "$SCRIPT_DIR/juristid-verify-release.sh" --release "$dir/release.json" \
    --signature "$dir/release.json.sig" --signers "$SIGNERS" --key-class "$KEY_CLASS" \
    --installed-sequence "$INSTALLED" --running-revision "$2" \
    --host-version "$(cat "$SCRIPT_DIR/HOST_VERSION")" ${also[@]+"${also[@]}"} >"$STATE/verify.log" 2>&1 || rc=$?
  # The tag it came under has to be its own.
  if [ "$rc" != 1 ] && [ "$(jq -r .sequence "$dir/release.json")" != "$1" ]; then rc=1; fi
  return "$rc"
}
field() { jq -r "$2" "$DOWNLOADS/$1/release.json"; }

# archive SEQUENCE: its image archive is here, or is fetched now.
archive() {
  local name bytes
  name="$(field "$1" .image.archive)"
  bytes="$(field "$1" .image.archive_bytes)"
  [ ! -f "$DOWNLOADS/$1/$name" ] || return 0
  if [ "$(free_kib "$DOWNLOADS")" -lt $((MINIMUM_FREE_GIB * 1024 * 1024 + 2 * bytes / 1024)) ]; then
    tell "space-$1" WARN "$(field "$1" .version) cannot be downloaded: not enough free space"
    return 1
  fi
  fetch "https://github.com/$REPOSITORY/releases/download/$TAGGED-$1/$name" \
    "$DOWNLOADS/$1/$name" "$bytes" || { note "sequence $1 could not be downloaded yet"; return 1; }
}

# look: every release that fits the running version, newest first, into FITS. The ones that only
# wait for newer host files go into WAITS_FOR_IT as well. 1 when GitHub did not answer.
FITS=() WAITS_FOR_IT=" "
look() {
  local tags silent sequence file rc newer called_off passed=()
  if fetch "https://api.github.com/repos/$REPOSITORY/releases?per_page=100" "$STATE/releases.json" 20000000 &&
    tags="$(jq -r '.[] | select(.draft | not) | .tag_name' "$STATE/releases.json" 2>/dev/null)"; then
    printf '%s' "$NOW" >"$STATE/last-contact"
  else
    [ -f "$STATE/last-contact" ] || printf '%s' "$NOW" >"$STATE/last-contact"
    silent=$(((NOW - $(cat "$STATE/last-contact")) / 86400))
    [ "$silent" -lt 3 ] || tell no-contact WARN "no contact with GitHub for $silent days"
    note "GitHub did not answer"
    return 1
  fi
  for sequence in $(sed -nE "s/^$TAGGED-([1-9][0-9]{0,8})\$/\1/p" <<<"$tags" | sort -rnu | head -n 20); do
    [ "$sequence" -gt "$INSTALLED" ] || break
    ! grep -qx "$sequence" "$STATE/failed" 2>/dev/null || continue
    mkdir -p "$DOWNLOADS/$sequence"
    for file in "${PAPERS[@]}"; do
      [ -f "$DOWNLOADS/$sequence/$file" ] ||
        fetch "https://github.com/$REPOSITORY/releases/download/$TAGGED-$sequence/$PREFIX$file" \
          "$DOWNLOADS/$sequence/$file" 65536 || { note "sequence $sequence is not complete yet"; continue 2; }
    done
    rc=0
    genuine "$sequence" "$RUNNING" || rc=$?
    if [ "$rc" = 3 ]; then
      WAITS_FOR_IT+="$sequence "
    elif [ "$rc" != 0 ]; then
      note "passed over $sequence: $(tail -n 1 "$STATE/verify.log")"
      if grep -qE "no valid ($KEY_CLASS|publication) signature" "$STATE/verify.log"; then
        tell "signature-$sequence" CRIT "release $sequence has no valid signature and is not offered"
        rm -rf -- "${DOWNLOADS:?}/$sequence" # fetched again next time, in case it was cut short
      else
        passed+=("$sequence")
      fi
      continue
    fi
    called_off=0
    for newer in ${passed[@]+"${passed[@]}"}; do
      if genuine "$newer" "$(field "$sequence" .revision)" && [ "$(field "$newer" .is_return)" = true ]; then
        note "sequence $sequence is called off by its return, $newer"
        called_off=1
      fi
    done
    [ "$called_off" = 1 ] || FITS+=("$sequence")
  done
}

OFFER="$(cat "$STATE/offer" 2>/dev/null || true)"
looked="$(cat "$STATE/looked" 2>/dev/null || echo 0)"
silent_at="$(cat "$STATE/no-answer" 2>/dev/null || echo 0)"
if [ -n "$DUE" ] && [ "$((NOW - silent_at))" -lt 290 ]; then
  note "a request waits: GitHub did not answer, and is asked again in a few minutes"
  DUE=""
elif [ -z "$HALTED" ] && { [ -n "$DUE" ] || [ "$((NOW - looked))" -ge 890 ]; }; then
  printf '%s' "$NOW" >"$STATE/looked"
  if look; then
    rm -f -- "$STATE/no-answer"
    before="$OFFER" OFFER=""
    for SEQUENCE in ${FITS[@]+"${FITS[@]}"}; do
      [[ "$WAITS_FOR_IT" == *" $SEQUENCE "* ]] || archive "$SEQUENCE" || continue
      OFFER="$SEQUENCE"
      break
    done
    printf '%s' "$OFFER" >"$STATE/offer"
    if [ -z "$OFFER" ]; then
      note "nothing to install"
    elif [[ "$WAITS_FOR_IT" == *" $OFFER "* ]]; then
      tell "host-files-$OFFER" WARN "$(field "$OFFER" .version) waits for IT: newer host files are needed"
    elif [ "$OFFER" != "$before" ]; then
      tell "offered-$OFFER" INFO "$(field "$OFFER" .version) can be installed: an administrator starts it in the app"
    fi
  else
    printf '%s' "$NOW" >"$STATE/no-answer"
    DUE=""
  fi
fi
# What was offered an hour ago may be installed, or have failed, by now.
if [ -n "$HALTED" ] || [ -z "$OFFER" ] || [ "$OFFER" -le "$INSTALLED" ] ||
  [ ! -f "$DOWNLOADS/$OFFER/release.json" ] || grep -qx "$OFFER" "$STATE/failed" 2>/dev/null; then
  OFFER=""
fi

fingerprint() { sha256sum <"$DOWNLOADS/$1/release.json" | cut -d' ' -f1; }
moment() { date -u -d "@$1" +%FT%TZ; }
offer() {
  [ -n "$OFFER" ] || { printf 'null'; return; }
  local dir="$DOWNLOADS/$OFFER" waits=false paper=/dev/null
  [ ! -f "$dir/publication.json" ] || paper="$dir/publication.json"
  [ "$(field "$OFFER" .host_version)" -le "$(cat "$SCRIPT_DIR/HOST_VERSION")" ] || waits=true
  # The administrator reads every version's changes down to the running one. A return takes some
  # away, and names none.
  # shellcheck disable=SC2016 # $names belong to jq
  jq --arg fingerprint "$(fingerprint "$OFFER")" --arg running "$RUNNING" --argjson waits "$waits" \
    --arg here "$(moment "$(stat -c %Y "$dir/release.json")")" --slurpfile paper "$paper" '
    {sequence, version, is_return, fingerprint: $fingerprint, needs_host_files: $waits,
      published_at: ($paper[0].published_at // $here), urgent: ($paper[0].urgent // false),
      night_allowed: (.data_steps == [] and (.migrations == [] or .previous_works_on_schema)),
      changes: (if .is_return then [] else
        (.changes | map(.revision) | index($running)) as $older
        | .changes[0:($older // (.changes | length))] | map(.lines[]) end)}' "$dir/release.json"
}
contact=null
[ ! -f "$STATE/releases.json" ] || contact="\"$(moment "$(cat "$STATE/last-contact")")\""
at="$(installed INSTALLED_AT)"
# shellcheck disable=SC2016 # $names belong to jq
offer | jq --ascii-output --arg version "$(installed VERSION)" --arg at "$at" --argjson contact "$contact" \
  --arg from "$NIGHT_FROM" --arg until "$NIGHT_UNTIL" '
  {running: {version: $version, installed_at: (if $at == "" then null else $at end)},
    contact_at: $contact, night_from: $from, night_until: $until, offer: .}' >"$STATE/report.new"
if ! cmp -s "$STATE/report.new" "$STATE/report" ||
  [ "$((NOW - $(cat "$STATE/reported" 2>/dev/null || echo 0)))" -ge 890 ]; then
  if app_command report <"$STATE/report.new" >/dev/null 2>"$STATE/report-errors"; then
    mv -f -- "$STATE/report.new" "$STATE/report"
    printf '%s' "$NOW" >"$STATE/reported"
  else
    note "the app did not take the report: $(tail -n 1 "$STATE/report-errors")"
  fi
fi

# -- 4. the request ---------------------------------------------------------------------------------

[ -n "$DUE" ] || exit 0
[[ "$ASKED" =~ ^([0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12})\ ([1-9][0-9]{0,8})\ ([0-9a-f]{64})$ ]] ||
  { note "the app's answer cannot be read"; exit 0; }
ID="${BASH_REMATCH[1]}" SEQUENCE="${BASH_REMATCH[3]}" FINGERPRINT="${BASH_REMATCH[4]}"

printf '%s' "$ID" >"$STATE/request"
# decline REASON TEXT: it does not start, and the app is told why.
decline() {
  note "the request is declined: $2"
  write_answer "$STATE" NOT_STARTED "$1"
  send_answer "$STATE" || note "the app could not be told yet"
  exit 0
}
# Still published, still fits, and the very release that was on the page.
[[ " ${FITS[*]-} " == *" $SEQUENCE "* && "$WAITS_FOR_IT" != *" $SEQUENCE "* ]] ||
  decline WITHDRAWN "sequence $SEQUENCE is not one to install any more"
[ "$(fingerprint "$SEQUENCE")" = "$FINGERPRINT" ] || decline WITHDRAWN "sequence $SEQUENCE is another release now"
archive "$SEQUENCE" || decline NO_CONTACT "its archive is not here"
VERSION="$(field "$SEQUENCE" .version)"
rc=0
app_command start "$ID" </dev/null >/dev/null 2>"$STATE/due-errors" || rc=$?
if [ "$rc" = 3 ]; then
  rm -f -- "$STATE/request"
  note "the request was cancelled"
  exit 0
fi
# Not reached: whether it was taken is not known, so the next run says it did not start.
[ "$rc" = 0 ] || { note "the app could not be reached"; exit 0; }
update --release-dir "$DOWNLOADS/$SEQUENCE"
