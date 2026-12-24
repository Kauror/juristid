#!/usr/bin/env bash
# The updater's timer: is there an approved release, and is it time? (docs/adr/0274)
#
#   juristid-update-tick.sh --config FILE
#
# Runs every 15 minutes (deploy/linux-server/juristid-update.timer) and does at most one thing:
#
#   1. finish an update that a power cut interrupted;
#   2. ask GitHub, without a login, for the releases tagged `<class>-<sequence>`, and take the
#      newest one that is genuine and follows the running version. The tag is only a hint: the
#      signature decides (juristid-verify-release.sh). A release is passed over when its own
#      return release is approved too: that is how an update is called off;
#   3. download its archive ahead of time;
#   4. when it is time, run juristid-update.sh, which checks everything again on its own copy.
#
# WHEN
#
#   urgent     at once, day or night
#   chosen     from the chosen time, for two hours; missed, it goes with the ordinary ones,
#              unless it changes data: then it waits for a new release, and somebody is told
#   ordinary   between UPDATE_NIGHT_FROM and UPDATE_NIGHT_UNTIL (local time, HH:MM), which must
#              stay clear of the nightly backup and the nightly jobs
#
# WHO IS TOLD
#
# The command in UPDATE_NOTIFY, with the monitor's own arguments (-e -s -d -i): installed, went
# back, needs a person, waits for IT, missed its time, no contact for three days. The same thing at most once a
# day. A test server tells nobody; its status file says the same. Nothing is sent to GitHub.
#
# More settings, in the updater's file: UPDATE_REPOSITORY (owner/name), UPDATE_NIGHT_FROM,
# UPDATE_NIGHT_UNTIL, UPDATE_NOTIFY.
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
clock='^([01][0-9]|2[0-3]):[0-5][0-9]$'
if ! [[ "$KEY_CLASS" =~ ^(live|test)$ && "$REPOSITORY" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ &&
  "$NIGHT_FROM" =~ $clock && "$NIGHT_UNTIL" =~ $clock && -d "$DATA_ROOT" &&
  "${MINIMUM_FREE_GIB:=10}" =~ ^[0-9]{1,5}$ ]]; then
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
  local rc=0 last
  "$SCRIPT_DIR/juristid-update.sh" --config "$CONFIG" "$@" 8>&- >"$STATE/last-run.log" 2>&1 || rc=$?
  cat "$STATE/last-run.log"
  last="$(grep -E '^(RESULT|REFUSED|WAITS|release refused:|a person)' "$STATE/last-run.log" | tail -n 1 || true)"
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

if [ -e "$STATE/NEEDS-A-PERSON" ]; then
  tell needs-a-person CRIT "a person is still needed. $(head -n 1 "$STATE/NEEDS-A-PERSON")"
  exit 0
fi
[ ! -e "$STATE/journal" ] || update --resume
[ ! -e "$STATE/PAUSED" ] || { note "paused"; exit 0; }

# -- 2. the newest release that fits ---------------------------------------------------------

[ -f "$STATE/installed" ] || { note "$STATE/installed is not there: the installation is not finished"; exit 1; }
INSTALLED="$(sed -n 's/^SEQUENCE=//p' "$STATE/installed")"
RUNNING="$(sed -n 's/^REVISION=//p' "$STATE/installed")"

# fetch URL FILE BYTES: over HTTPS only, redirects too, and never more than BYTES.
fetch() {
  rm -f -- "$2.part"
  curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --retry 2 \
    --connect-timeout 20 --max-time 3600 --max-filesize "$3" --output "$2.part" "$1" 8>&- || return 1
  [ "$(wc -c <"$2.part")" -le "$3" ] || return 1
  mv -f -- "$2.part" "$2"
}
# genuine SEQUENCE REVISION: may it follow REVISION here? The verifier's own status.
genuine() {
  local rc=0 published=()
  [ "$KEY_CLASS" = test ] || published=(--publication "$DOWNLOADS/$1/publication.json"
    --publication-signature "$DOWNLOADS/$1/publication.json.sig")
  "$SCRIPT_DIR/juristid-verify-release.sh" --release "$DOWNLOADS/$1/release.json" \
    --signature "$DOWNLOADS/$1/release.json.sig" --signers "$SIGNERS" --key-class "$KEY_CLASS" \
    --installed-sequence "$INSTALLED" --running-revision "$2" \
    --host-version "$(cat "$SCRIPT_DIR/HOST_VERSION")" ${published[@]+"${published[@]}"} >"$STATE/verify.log" 2>&1 || rc=$?
  # The tag it came under has to be its own.
  if [ "$rc" = 0 ] && [ "$(jq -r .sequence "$DOWNLOADS/$1/release.json")" != "$1" ]; then rc=1; fi
  return "$rc"
}
field() { jq -r "$1" "$DOWNLOADS/$SEQUENCE/release.json"; }

if fetch "https://api.github.com/repos/$REPOSITORY/releases?per_page=100" "$STATE/releases.json" 20000000 &&
  tags="$(jq -r '.[] | select(.draft | not) | .tag_name' "$STATE/releases.json" 2>/dev/null)"; then
  printf '%s' "$NOW" >"$STATE/last-contact"
else
  [ -f "$STATE/last-contact" ] || printf '%s' "$NOW" >"$STATE/last-contact"
  silent=$(((NOW - $(cat "$STATE/last-contact")) / 86400))
  [ "$silent" -lt 3 ] || tell no-contact WARN "no contact with GitHub for $silent days"
  note "GitHub did not answer"
  exit 0
fi

SEQUENCE="" passed=() chosen=0 files=(release.json release.json.sig)
[ "$KEY_CLASS" = test ] || files+=(publication.json publication.json.sig)
for SEQUENCE in $(sed -nE "s/^$KEY_CLASS-([1-9][0-9]{0,8})\$/\1/p" <<<"$tags" | sort -rnu | head -n 20); do
  [ "$SEQUENCE" -gt "$INSTALLED" ] || break
  ! grep -qx "$SEQUENCE" "$STATE/failed" 2>/dev/null || continue
  mkdir -p "$DOWNLOADS/$SEQUENCE"
  for file in "${files[@]}"; do
    [ -f "$DOWNLOADS/$SEQUENCE/$file" ] ||
      fetch "https://github.com/$REPOSITORY/releases/download/$KEY_CLASS-$SEQUENCE/$file" \
        "$DOWNLOADS/$SEQUENCE/$file" 65536 || { note "sequence $SEQUENCE is not complete yet"; continue 2; }
  done
  rc=0
  genuine "$SEQUENCE" "$RUNNING" || rc=$?
  if [ "$rc" = 3 ]; then
    tell "host-files-$SEQUENCE" WARN "an update waits for IT: newer host files are needed. $(tail -n 1 "$STATE/verify.log")"
    exit 0
  elif [ "$rc" != 0 ]; then
    note "passed over $SEQUENCE: $(tail -n 1 "$STATE/verify.log")"
    if grep -qE "no valid ($KEY_CLASS|publication) signature" "$STATE/verify.log"; then
      tell "signature-$SEQUENCE" CRIT "release $SEQUENCE has no valid signature and is not installed"
      rm -rf -- "${DOWNLOADS:?}/$SEQUENCE" # fetched again next time, in case it was cut short
    else
      passed+=("$SEQUENCE")
    fi
    continue
  fi
  chosen=1
  for newer in ${passed[@]+"${passed[@]}"}; do
    if genuine "$newer" "$(field .revision)" &&
      [ "$(jq -r .is_return "$DOWNLOADS/$newer/release.json")" = true ]; then
      note "sequence $SEQUENCE is called off by its return, $newer"
      chosen=0
    fi
  done
  [ "$chosen" = 0 ] || break
done
[ "$chosen" = 1 ] || { note "nothing to install"; exit 0; }

# -- 3. its archive, ahead of time --------------------------------------------------------------

VERSION="$(field .version)"
ARCHIVE="$(field .image.archive)"
BYTES="$(field .image.archive_bytes)"
if [ ! -f "$DOWNLOADS/$SEQUENCE/$ARCHIVE" ]; then
  if [ "$(free_kib "$DOWNLOADS")" -lt $((MINIMUM_FREE_GIB * 1024 * 1024 + 2 * BYTES / 1024)) ]; then
    tell "space-$SEQUENCE" WARN "$VERSION cannot be downloaded: not enough free space"
    exit 0
  fi
  fetch "https://github.com/$REPOSITORY/releases/download/$KEY_CLASS-$SEQUENCE/$ARCHIVE" \
    "$DOWNLOADS/$SEQUENCE/$ARCHIVE" "$BYTES" || { note "$VERSION could not be downloaded yet"; exit 0; }
fi

# -- 4. is it time? ---------------------------------------------------------------------------------

minutes() { printf '%s' "$((10#${1%:*} * 60 + 10#${1#*:}))"; }
is_night() {
  local now from until
  now="$(minutes "$(date -d "@$NOW" +%H:%M)")"
  from="$(minutes "$NIGHT_FROM")"
  until="$(minutes "$NIGHT_UNTIL")"
  if [ "$from" -le "$until" ]; then
    [ "$now" -ge "$from" ] && [ "$now" -lt "$until" ]
  else
    [ "$now" -ge "$from" ] || [ "$now" -lt "$until" ]
  fi
}
is_time() {
  local at
  case "$(field .kind)" in
    urgent) return 0 ;;
    ordinary) is_night ;;
    chosen)
      at="$(date -d "$(field .not_before)" +%s)"
      [ "$NOW" -ge "$at" ] || return 1
      [ "$NOW" -ge $((at + 7200)) ] || return 0
      if [ "$(field '.data_steps | length')" != 0 ]; then
        tell "missed-$SEQUENCE" WARN "$VERSION changes data and missed its chosen time. It waits for a new release with a new time"
        return 1
      fi
      is_night
      ;;
    *) return 1 ;;
  esac
}
is_time || { note "$VERSION waits for its time"; exit 0; }
update --release-dir "$DOWNLOADS/$SEQUENCE"
