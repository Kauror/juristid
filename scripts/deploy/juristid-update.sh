#!/usr/bin/env bash
# Install one signed release, or put everything back (docs/adr/0273).
#
#   juristid-update.sh --config FILE --release-dir DIR [--check] [--again]
#   juristid-update.sh --config FILE --resume
#
# DIR holds release.json, release.json.sig and the image archive, and for a live server
# publication.json and publication.json.sig, unless UPDATE_SIGNATURES is 1. WHERE they came from proves
# nothing, and who else can write there does not matter: the files are first copied into a
# folder only this account can write to, the COPIES are verified (juristid-verify-release.sh),
# and only the copies are used after that. The archive is hashed, then loaded, and then the
# loaded image's id is compared with the signed one.
#
# THE ORDER
#
#   site open     copy, verify, load the image; the running version, the disk, the locks; the
#                 migrations the new version would run must be exactly the signed ones,
#                 and the running version has to be ready itself
#   site closed   stop every service that runs our image; back up and verify the set (level 2);
#                 migrate and run the recorded data steps; a trial start in a container nobody
#                 can reach
#   site open     start what ran before, on the new version, and watch it for half an hour
#
# GOING BACK
#
#   nothing changed yet          the previous version starts again
#   changed, never opened        the changed database is renamed and kept, the backup is restored
#                                as a new one and compared with its fingerprint, the previous
#                                version starts. Nobody could write in between: nothing is lost
#   opened, did not come up      the previous version starts on the SAME database, when it is
#                                proven there and no data step ran, and gets its own search
#                                index back. Otherwise a person decides
#
# Once the site has been opened no backup is restored here, ever: that would erase work.
#
# Only the database is put back, never stored files. So a data step in a signed release may ADD
# files; it never deletes or changes one (docs/adr/0273, rule 9). That is checked after the
# steps, and a person is needed when one did: the files' bytes are in the backup's own pool.
#
# A power cut leaves a journal; the next run reads it and finishes the way back (or, when the
# trial had passed, the opening) before anything else.
#
# Never changed by this script: the Compose file, containers' settings, secrets, timers, the
# scripts themselves. A release that needs newer host files waits (exit 3).
#
# When an administrator asked for it, `<state>/request` holds the request's id, and the app is
# told what became of it: watching, installed, went back, or a person is needed (lib.sh).
#
# EXIT STATUS
#   0   installed (with --check: may be installed; with --resume: nothing was unfinished)
#   1   refused; the site was not touched
#   3   waits: paused, host files too old, or another job holds a lock; the site was not touched
#   4   did not work; the previous version is running again
#   5   a person is needed: read the status file. No later run starts until NEEDS-A-PERSON goes
#   64  wrong arguments
#
# The settings file (root, 600; KEY=value, never executed): UPDATE_KEY_CLASS (live|test),
# UPDATE_SIGNERS_FILE, UPDATE_COMPOSE_FILE, UPDATE_DATA_ROOT, UPDATE_BACKUP_ROOT; optional
# UPDATE_COMPOSE_ENV_FILE, UPDATE_MINIMUM_FREE_GIB (10) and UPDATE_SIGNATURES (2; 1 for a live server
# with no test server before it, docs/adr/0287). Without the file there are no updates.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"
umask 077

usage() { sed -n '4,5p' "$0" >&2; exit 64; }

CONFIG="" RELEASE_DIR="" CHECK=0 AGAIN=0 RESUME=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --config) CONFIG="${2:-}"; shift 2 || usage ;;
    --release-dir) RELEASE_DIR="${2:-}"; shift 2 || usage ;;
    --check) CHECK=1; shift ;;
    --again) AGAIN=1; shift ;;
    --resume) RESUME=1; shift ;;
    *) usage ;;
  esac
done
[ -n "$CONFIG" ] || usage
if [ "$RESUME" = 1 ]; then [ -z "$RELEASE_DIR" ] || usage; else [ -n "$RELEASE_DIR" ] || usage; fi

refuse() { note "REFUSED $*"; exit 1; }
wait_for() { note "WAITS $*"; exit 3; }

# -- the settings --------------------------------------------------------------

[ -f "$CONFIG" ] || refuse "no settings file at $CONFIG: updates are off"
if [ "$(id -u)" = 0 ]; then
  case "$(stat -c '%a' "$CONFIG")" in 600 | 400) ;; *) refuse "$CONFIG must be mode 600" ;; esac
fi
setting() { update_setting "$CONFIG" "$1"; }
KEY_CLASS="$(setting UPDATE_KEY_CLASS)"
SIGNERS="$(setting UPDATE_SIGNERS_FILE)"
JURISTID_COMPOSE_FILE="$(setting UPDATE_COMPOSE_FILE)"
COMPOSE_ENV_FILE="$(setting UPDATE_COMPOSE_ENV_FILE)"
DATA_ROOT="$(setting UPDATE_DATA_ROOT)"
BACKUP_ROOT="$(setting UPDATE_BACKUP_ROOT)"
MINIMUM_FREE_GIB="$(setting UPDATE_MINIMUM_FREE_GIB)"
MINIMUM_FREE_GIB="${MINIMUM_FREE_GIB:-10}"
SIGNATURES="$(setting UPDATE_SIGNATURES)"
SIGNATURES="${SIGNATURES:-2}"
for name in KEY_CLASS SIGNERS JURISTID_COMPOSE_FILE DATA_ROOT BACKUP_ROOT; do
  [ -n "${!name}" ] || refuse "$CONFIG is not complete: updates are off"
done
[[ "$MINIMUM_FREE_GIB" =~ ^[0-9]{1,5}$ ]] || refuse "UPDATE_MINIMUM_FREE_GIB is not a whole number"
[[ "$KEY_CLASS-$SIGNATURES" =~ ^(live-[12]|test-2)$ ]] || refuse "UPDATE_SIGNATURES is 2, or 1 on a live server"
[ -f "$JURISTID_COMPOSE_FILE" ] || refuse "no Compose file at $JURISTID_COMPOSE_FILE"
[ -d "$DATA_ROOT" ] && [ -d "$BACKUP_ROOT" ] || refuse "the data root or the backup root is not there"
for tool in docker jq flock gzip sha256sum timeout; do
  command -v "$tool" >/dev/null 2>&1 || refuse "$tool is not installed"
done
# A live server takes live releases and a test server test ones; a mistaken role takes none.
[ "$(instance_kind "$DATA_ROOT/config/juristid.env")" = "$KEY_CLASS" ] ||
  refuse "JURISTID_INSTANCE_ROLE and UPDATE_KEY_CLASS do not say the same"
tunnel_files="$(test_instance_tunnel_files "$DATA_ROOT/config/juristid.env" "$DATA_ROOT")"
[ -z "$tunnel_files" ] ||
  refuse "this is a test instance and $tunnel_files holds the public site's tunnel: move that folder off this server"
HOST_VERSION="$(cat "$SCRIPT_DIR/HOST_VERSION")"

JURISTID_PROJECT="$JURISTID_PRODUCTION_PROJECT"
require_known_project "$JURISTID_PROJECT"
IMAGE=juristid-main-web
ONE_OFF="$JURISTID_PROJECT-update-step"
STATE="$DATA_ROOT/update"
JOURNAL="$STATE/journal"
INSTALLED="$STATE/installed"
mkdir -p "$STATE/attempts"
chmod 700 "$STATE"

[ ! -e "$STATE/NEEDS-A-PERSON" ] || { note "a person is needed: $(head -n 1 "$STATE/NEEDS-A-PERSON")"; exit 5; }

# -- one update at a time, and nothing beside it ----------------------------------

# The nightly cycle's lock for the whole run, then the host lock (lib.sh, lock order).
lock_rc=0
take_cycle_lock update || lock_rc=$?
[ "$lock_rc" = 0 ] || wait_for "the cycle lock is held or cannot be taken ($(cycle_lock_owner))"
# Under the cycle lock no other update runs, so an update's host lock is a dead run's.
[[ "$(host_lock_owner)" != "owner=update pid="* ]] || release_host_lock

WORK=""
cleanup() {
  [ -z "$WORK" ] || rm -rf -- "$WORK"
  [[ "$(host_lock_owner)" != "owner=update pid=$$ "* ]] || release_host_lock
}
trap cleanup EXIT

# -- the journal ------------------------------------------------------------------

# Written whole and renamed, so a power cut leaves the old one or the new one.
PHASE="" SEQUENCE="" VERSION="" REVISION="" TARGET_TAG="" PREVIOUS_TAG="" PREVIOUS_REVISION=""
PREVIOUS_WORKS="" SEARCH_REBUILD="" SERVICES="" SET_DIR="" ATTEMPT="" KEPT_AS="" IMAGE_ID=""
JOURNAL_KEYS=(PHASE SEQUENCE VERSION REVISION TARGET_TAG PREVIOUS_TAG PREVIOUS_REVISION
  PREVIOUS_WORKS SEARCH_REBUILD SERVICES SET_DIR ATTEMPT KEPT_AS IMAGE_ID)
phase() {
  local key
  PHASE="$1"
  for key in "${JOURNAL_KEYS[@]}"; do printf '%s=%s\n' "$key" "${!key}"; done >"$JOURNAL.new"
  sync "$JOURNAL.new" 2>/dev/null || sync
  mv -f -- "$JOURNAL.new" "$JOURNAL"
  note "$(date -u +%FT%TZ) phase $PHASE"
}
read_journal() {
  local key value
  while IFS='=' read -r key value; do
    if [[ " ${JOURNAL_KEYS[*]} " == *" $key "* ]]; then printf -v "$key" '%s' "$value"; fi
  done <"$JOURNAL"
}

# The databases a way back left behind: whole copies of the data, which a person removes.
kept_databases() {
  sql postgres "SELECT datname FROM pg_database WHERE datname ~ '^juristid_(failed|partial)_' ORDER BY 1" 2>/dev/null || true
}

# finish RESULT STEP: the status file, which is all a person without access is ever told.
finish() {
  jq -n --arg version "$VERSION" --arg sequence "$SEQUENCE" --arg result "$1" --arg step "$2" \
    --arg at "$(date -u +%FT%TZ)" --arg kept "$(kept_databases)" \
    '{version: $version, sequence: ($sequence | tonumber), result: $result, step: $step, at: $at,
      kept_databases: ($kept | split("\n") | map(select(. != "")))}' \
    >"$STATE/status.json.new"
  mv -f -- "$STATE/status.json.new" "$STATE/status.json"
  printf '%s %s sequence=%s result=%s step=%s\n' "$(date -u +%FT%TZ)" "$VERSION" "$SEQUENCE" "$1" "$2" \
    >>"$STATE/history.log"
  note "RESULT $1 (${2:-})"
}

person_needed() {
  write_answer "$STATE" FAILED
  printf '%s %s: %s\n' "$(date -u +%FT%TZ)" "$VERSION" "$1" >"$STATE/NEEDS-A-PERSON"
  finish needs-a-person "$1"
  exit 5
}

# -- Docker -------------------------------------------------------------------------

export JURISTID_DATA_ROOT="$DATA_ROOT"
export JURISTID_ENV_FILE="$DATA_ROOT/config/juristid.env"
export JURISTID_MIGRATE_ENV_FILE="$DATA_ROOT/config/juristid-migrate.env"
# Compose's own variable, so the backup and its verification read the same file.
[ -z "$COMPOSE_ENV_FILE" ] || export COMPOSE_ENV_FILES="$COMPOSE_ENV_FILE"

# stack TAG ARGS… : Compose with our image at TAG. fd 7 (the cycle lock) stays ours.
stack() {
  local tag="$1"
  shift
  JURISTID_IMAGE_TAG="$tag" docker compose -p "$JURISTID_PROJECT" -f "$JURISTID_COMPOSE_FILE" "$@" 7>&-
}

# once TAG SECONDS SERVICE COMMAND… : one named container that runs COMMAND and goes. It gets no
# network alias and no port, so nobody reaches it. One that outlives its time is removed.
once() {
  local tag="$1" seconds="$2" service="$3" rc=0 profile=()
  shift 3
  [ "$service" != migrate ] || profile=(--profile ops)
  docker rm -f "$ONE_OFF" >/dev/null 2>&1 || true
  JURISTID_IMAGE_TAG="$tag" timeout --kill-after=30 "$seconds" \
    docker compose -p "$JURISTID_PROJECT" -f "$JURISTID_COMPOSE_FILE" ${profile[@]+"${profile[@]}"} \
    run --rm --no-deps -T --name "$ONE_OFF" "$service" "$@" 7>&- || rc=$?
  docker rm -f "$ONE_OFF" >/dev/null 2>&1 || true
  return "$rc"
}

# sql DATABASE STATEMENT, as the bootstrap superuser over the container's own socket.
sql() {
  stack "$PREVIOUS_TAG" exec -T db psql -X -U juristid -d "$1" -At -v ON_ERROR_STOP=1 -c "$2" </dev/null
}

# «service container image» of every container of the stack that is up or restarting, one-off
# ones marked. More arguments are more filters.
running_containers() {
  docker ps "$@" --filter "label=com.docker.compose.project=$JURISTID_PROJECT" --format \
    '{{.Label "com.docker.compose.oneoff"}}|{{.Label "com.docker.compose.service"}}|{{.Names}}|{{.Image}}'
}

# answers TAG: does `web` answer?
answers() {
  stack "$1" exec -T web python -c \
    "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=20)" \
    </dev/null >/dev/null 2>&1
}

# all_run TAG: is everything that ran before up, on TAG, and not restarting?
all_run() {
  local service image names
  names="$(running_containers --filter status=running)" || return 1
  for service in $SERVICES; do
    image="$(awk -F'|' -v s="$service" '$1 != "True" && $2 == s {print $4}' <<<"$names")"
    [ "$image" = "$IMAGE:$1" ] || { note "$service runs ${image:-nothing}, not $IMAGE:$1"; return 1; }
  done
}

# start_version TAG: what ran before, on TAG. Nothing else is started.
start_version() {
  local waited=0
  # A power cut while Compose replaced a container leaves it under a name with twelve digits in
  # front, and Compose would start it so. What looks for it by name would not find it.
  docker ps -a --filter "label=com.docker.compose.project=$JURISTID_PROJECT" --format '{{.Names}}|{{.Image}}' |
    awk -F'|' -v i="$IMAGE:" '$1 ~ /^[0-9a-f]+_/ && index($2, i) == 1 {print $1}' |
    xargs -r docker rm -f >/dev/null || return 1
  # shellcheck disable=SC2086 # a list of service names
  stack "$1" up -d --no-build --no-deps $SERVICES || return 1
  until answers "$1"; do
    [ "$waited" -lt "${JURISTID_UPDATE_START_SECONDS:-300}" ] || return 1
    sleep 5
    waited=$((waited + 5))
  done
  all_run "$1"
}

# watch_version TAG: half an hour with people on it. Three bad looks in a row, a minute apart,
# are a failure; one is a busy moment.
watch_version() {
  local bad=0 end=$((SECONDS + ${JURISTID_UPDATE_WATCH_SECONDS:-1800}))
  while [ "$SECONDS" -lt "$end" ]; do
    sleep "${JURISTID_UPDATE_LOOK_SECONDS:-60}"
    if answers "$1" && all_run "$1"; then bad=0; else bad=$((bad + 1)); fi
    [ "$bad" -lt 3 ] || return 1
  done
}

stop_services() {
  local names service
  names="$(running_containers | awk -F'|' '$1 != "True" {print $2 "|" $3}')"
  for service in $SERVICES; do
    awk -F'|' -v s="$service" '$1 == s {print $2}' <<<"$names"
  done | xargs -r docker stop -t 60 >/dev/null || return 1
  # Nothing of ours may still write: the backup is the last word. Docker's list can name a container for a
  # moment after `docker stop` said that it has ended, so it gets a few seconds.
  local waited=0
  while :; do
    names="$(running_containers)" || return 1
    [[ "$names" == *"|$IMAGE:"* ]] || return 0
    [ "$waited" -lt "${JURISTID_UPDATE_STOP_SECONDS:-15}" ] || { echo "still running:" "$names" >&2; return 1; }
    sleep 1; waited=$((waited + 1))
  done
}

# -- going back -----------------------------------------------------------------------

# The database as the backup has it, under its own name, beside the changed one. `--create`
# brings the owner, the grants and the settings of the database itself, which a restore into an
# empty one would lose.
restore_database() {
  local exists
  [ -n "$KEPT_AS" ] || { KEPT_AS="juristid_failed_${SEQUENCE}_$(date -u +%Y%m%d%H%M%S)"; phase restoring; }
  exists="$(sql postgres "SELECT count(*) FROM pg_database WHERE datname = 'juristid'")" || return 1
  if [ "$exists" = 1 ]; then
    local name="$KEPT_AS"
    # Renamed already in an interrupted run: what is there now is a half restored one.
    if [ "$(sql postgres "SELECT count(*) FROM pg_database WHERE datname = '$KEPT_AS'")" = 1 ]; then
      name="juristid_partial_$(date -u +%Y%m%d%H%M%S)"
    fi
    sql postgres "ALTER DATABASE juristid WITH ALLOW_CONNECTIONS false" || return 1
    sql postgres "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE datname = 'juristid'" || return 1
    sql postgres "ALTER DATABASE juristid RENAME TO $name" || return 1
  fi
  (cd -- "$SET_DIR" && sha256sum --quiet -c SHA256SUMS) || return 1
  stack "$PREVIOUS_TAG" exec -T db pg_restore --no-password -U juristid -d postgres --create \
    --exit-on-error <"$SET_DIR/database.dump" || return 1
  # A dump carries no planner statistics; without them the first hours would be slow.
  sql juristid "ANALYZE" >/dev/null || return 1
  # Through a file of the container's own: its account may not reopen the pipe on stdin.
  once "$PREVIOUS_TAG" 1800 web sh -c 'cat >/tmp/before.json && exec python manage.py recovery_fingerprint --skip-evidence-bytes --compare /tmp/before.json' \
    <"$ATTEMPT/fingerprint.json" >"$ATTEMPT/fingerprint-after.txt" 2>&1
}

# Every stored file with its size and time; and whether all that were there before the data steps
# still are, unchanged. Without data steps there is no list and nothing to ask.
stored_files() { (cd -- "$DATA_ROOT/evidence" && find . -type f -printf '%P %s %T@\n') | LC_ALL=C sort; }
files_intact() {
  [ -f "$ATTEMPT/files-before" ] || return 0
  stored_files >"$ATTEMPT/files-after" || return 1
  [ -z "$(LC_ALL=C comm -23 "$ATTEMPT/files-before" "$ATTEMPT/files-after")" ]
}

# go_back WHY: from whatever phase the journal says, to the previous version. Never returns.
go_back() {
  local why="$1"
  note "GOING BACK: $why"
  printf '%s\n' "$SEQUENCE" >>"$STATE/failed"
  case "$PHASE" in
    changing | restoring)
      # A start that half worked before a power cut must not hold the database.
      stop_services || person_needed "$why; the services could not be stopped for the restore"
      files_intact ||
        person_needed "$why; a data step deleted or changed stored files. The site is closed; their bytes are in the backup's pool"
      restore_database ||
        person_needed "$why; the backup could not be restored. The site is closed; the set is $SET_DIR"
      phase restored
      ;;
    opening | watching | stepping-back)
      [ "$PREVIOUS_WORKS" = true ] ||
        person_needed "$why; the previous version is not proven on this data, and no backup is restored after opening"
      phase stepping-back # From here an interrupted run does not try the new version again.
      stop_services || person_needed "$why; the services could not be stopped"
      ;;
  esac
  start_version "$PREVIOUS_TAG" || person_needed "$why; the previous version did not start"
  # The index on this database was built for the new version. The site is open meanwhile, and a
  # search that finds less is no reason to close it.
  if [ "$PHASE" = stepping-back ] && [ "$SEARCH_REBUILD" = true ]; then
    once "$PREVIOUS_TAG" 3600 web python manage.py rebuild_search_index </dev/null ||
      why="$why; the search index could not be rebuilt for the previous version"
  fi
  write_answer "$STATE" WENT_BACK
  rm -f -- "$JOURNAL"
  finish went-back "$why"
  exit 4
}

# open_site: never returns. The release counts as installed when the watch has passed.
open_site() {
  phase opening
  start_version "$TARGET_TAG" || go_back "the new version did not come up"
  phase watching
  write_answer "$STATE" WATCHING
  send_answer "$STATE" || note "the app could not be told yet"
  watch_version "$TARGET_TAG" || go_back "the new version stopped answering"
  printf 'SEQUENCE=%s\nREVISION=%s\nVERSION=%s\nPREVIOUS_TAG=%s\n' \
    "$SEQUENCE" "$REVISION" "$VERSION" "$PREVIOUS_TAG" >"$INSTALLED.new"
  printf 'INSTALLED_AT=%s\nIMAGE_ID=%s\n' "$(date -u +%FT%TZ)" "$IMAGE_ID" >>"$INSTALLED.new"
  mv -f -- "$INSTALLED.new" "$INSTALLED"
  write_answer "$STATE" INSTALLED
  rm -f -- "$JOURNAL"
  finish installed ""
  exit 0
}

# -- an interrupted run comes first -----------------------------------------------------

if [ -e "$JOURNAL" ]; then
  read_journal
  [ -d "$ATTEMPT" ] || person_needed "an unfinished update whose folder is gone"
  exec > >(tee -a "$ATTEMPT/log") 2>&1
  note "an update to $VERSION was interrupted in phase $PHASE"
  take_host_lock update || wait_for "the host lock is held ($(host_lock_owner))"
  # After a power cut the database repairs itself first. Nothing is judged before it answers.
  waited=0
  until sql postgres "SELECT 1" >/dev/null 2>&1; do
    [ "$waited" -lt "${JURISTID_UPDATE_DATABASE_SECONDS:-600}" ] ||
      wait_for "the database does not answer, and an update to $VERSION is unfinished"
    sleep 5
    waited=$((waited + 5))
  done
  case "$PHASE" in opening | watching) open_site ;; esac
  go_back "interrupted in phase $PHASE"
fi
[ "$RESUME" = 0 ] || { note "nothing was unfinished"; exit 0; }
[ ! -e "$STATE/PAUSED" ] || wait_for "paused ($STATE/PAUSED)"

# -- 1. our own copy, and whether it is genuine --------------------------------------------

WORK="$(mktemp -d "$STATE/work.XXXXXX")"
take_copy() {
  [ -f "$RELEASE_DIR/$1" ] && [ ! -L "$RELEASE_DIR/$1" ] || refuse "$1 is not in the release folder"
  cp -- "$RELEASE_DIR/$1" "$WORK/$1"
}
field() { jq -r "$1" "$WORK/release.json"; }

[ -f "$INSTALLED" ] || refuse "$INSTALLED is not there: the installation is not finished"
INSTALLED_SEQUENCE="$(sed -n 's/^SEQUENCE=//p' "$INSTALLED")"
PREVIOUS_REVISION="$(sed -n 's/^REVISION=//p' "$INSTALLED")"
PUBLISHED=()
verify() {
  local rc=0
  "$SCRIPT_DIR/juristid-verify-release.sh" --release "$WORK/release.json" \
    --signature "$WORK/release.json.sig" --signers "$SIGNERS" --key-class "$KEY_CLASS" \
    --installed-sequence "$INSTALLED_SEQUENCE" --running-revision "$PREVIOUS_REVISION" \
    --host-version "$HOST_VERSION" ${PUBLISHED[@]+"${PUBLISHED[@]}"} "$@" || rc=$?
  case "$rc" in 0) ;; 3) exit 3 ;; *) exit 1 ;; esac
}
take_copy release.json
take_copy release.json.sig
if [ "$SIGNATURES" = 1 ]; then
  PUBLISHED=(--signatures 1)
elif [ "$KEY_CLASS" = live ]; then
  take_copy publication.json
  take_copy publication.json.sig
  PUBLISHED=(--publication "$WORK/publication.json" --publication-signature "$WORK/publication.json.sig")
fi
verify
SEQUENCE="$(field .sequence)"
if [ "$AGAIN" = 0 ] && grep -qx "$SEQUENCE" "$STATE/failed" 2>/dev/null; then
  refuse "sequence $SEQUENCE did not work here before (--again tries it once more)"
fi
ARCHIVE="$(field .image.archive)"
take_copy "$ARCHIVE"
verify --archive "$WORK/$ARCHIVE"

VERSION="$(field .version)"
REVISION="$(field .revision)"
TARGET_TAG="${REVISION:0:12}"
# The rule of a return release (scripts/ci/release_json.py, make_return).
PREVIOUS_WORKS="$(field '.data_steps == [] and (.migrations == [] or .previous_works_on_schema)')"
IS_RETURN="$(field .is_return)"
SEARCH_REBUILD="$(field .search_rebuild)"
field '.migrations[]' | sort >"$WORK/signed-migrations"

# -- 2. what runs now --------------------------------------------------------------------

containers="$(running_containers)"
! grep -q '^True|' <<<"$containers" || wait_for "a one-off container of the stack is running"
SERVICES="$(awk -F'|' -v i="$IMAGE:" 'index($4, i) == 1 {print $2}' <<<"$containers" | sort | tr '\n' ' ')"
SERVICES="${SERVICES% }"
[[ " $SERVICES " == *" web "* ]] || refuse "web is not running: this is not a stack to update"
tags="$(awk -F'|' -v i="$IMAGE:" 'index($4, i) == 1 {print substr($4, length(i) + 1)}' <<<"$containers" | sort -u)"
[ "$(wc -l <<<"$tags")" = 1 ] || refuse "the services run different versions: $(tr '\n' ' ' <<<"$tags")"
PREVIOUS_TAG="$tags"
actual="$(stack "$PREVIOUS_TAG" exec -T web cat /app/GIT_SHA </dev/null | tr -d '\r\n')"
[ "$actual" = "$PREVIOUS_REVISION" ] || refuse "web runs ${actual:0:12}, the records say ${PREVIOUS_REVISION:0:12}"

# Room for the image, the set and, on a way back, a second database.
database_kib="$(($(sql postgres "SELECT pg_database_size('juristid')") / 1024))"
needed_kib=$((MINIMUM_FREE_GIB * 1024 * 1024 + 2 * database_kib))
for root in "$DATA_ROOT" "$BACKUP_ROOT"; do
  [ "$(free_kib "$root")" -ge "$needed_kib" ] ||
    refuse "not enough free space at $root. Databases kept from earlier attempts: $(kept_databases | tr '\n' ' ')"
done

owner="$(sql juristid "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()")"
case "$(db_role_cutover_state "$DATA_ROOT/config" "$owner")" in
  single) MIGRATOR=web ;;
  split) MIGRATOR=migrate ;;
  *) refuse "the database's roles are not in a state a migration may start from" ;;
esac

# -- 3. the image, and the migrations it would run --------------------------------------------

# Docker's own name for the image is the digest of its configuration, which is what is signed. A
# new Docker (29, containerd image store) calls it by the digest of its manifest instead. That
# counts as the same image when the archive we just verified holds that manifest, and the
# manifest names the signed configuration.
archive_manifest="$(tar -xzOf "$WORK/$ARCHIVE" index.json 2>/dev/null |
  jq -r 'if (.manifests | length) == 1 then .manifests[0].digest else "" end' 2>/dev/null)" || archive_manifest=""
if [[ "$archive_manifest" =~ ^sha256:[0-9a-f]{64}$ ]] &&
  tar -xzOf "$WORK/$ARCHIVE" "blobs/sha256/${archive_manifest#sha256:}" >"$WORK/manifest" 2>/dev/null; then
  [ "sha256:$(sha256sum <"$WORK/manifest" | cut -d' ' -f1)" = "$archive_manifest" ] &&
    [ "$(jq -r '.config.digest // empty' "$WORK/manifest" 2>/dev/null)" = "$(field .image.id)" ] || archive_manifest=""
else
  archive_manifest=""
fi
image_id() {
  local id
  id="$(docker image inspect --format '{{.Id}}' "$IMAGE:$TARGET_TAG" 2>/dev/null)" || return 1
  if [ -n "$archive_manifest" ] && [ "$id" = "$archive_manifest" ]; then id="$(field .image.id)"; fi
  printf '%s\n' "$id"
}
# An attempt a quarter of an hour ago may have loaded the very same image.
if [ "$(image_id || true)" != "$(field .image.id)" ]; then
  printf '%s\n' "$TARGET_TAG" >>"$STATE/loaded"
  gzip -dc -- "$WORK/$ARCHIVE" | docker load >/dev/null || refuse "the image could not be loaded"
fi
loaded="$(image_id)" || refuse "the archive did not hold $IMAGE:$TARGET_TAG"
[ -n "$loaded" ] || refuse "the loaded image has no id"
verify --loaded-image-id "$loaded"
# Docker's own id of the image just checked: what a container of it names (juristid-publish.sh).
IMAGE_ID="$(docker image inspect --format '{{.Id}}' "$IMAGE:$TARGET_TAG")"
rm -f -- "${WORK:?}/$ARCHIVE"

once "$TARGET_TAG" 600 web python manage.py showmigrations --plan --no-color </dev/null \
  >"$WORK/plan" 2>"$WORK/plan-errors" || refuse "the new version could not read the database's migrations"
sed -nE 's/^\[ \] +([a-z0-9_]+\.[0-9a-z_]+).*/\1/p' "$WORK/plan" | sort >"$WORK/planned-migrations"
# After a way back, or a return release, the database keeps the newer version's migrations, and
# the next release signs them again. The new version's own plan marks them applied ([X]). What is
# planned has to be exactly what is signed and not applied yet.
sed -nE 's/^\[X\] +([a-z0-9_]+\.[0-9a-z_]+).*/\1/p' "$WORK/plan" | sort |
  comm -12 "$WORK/signed-migrations" - >"$WORK/applied-already"
[ ! -s "$WORK/applied-already" ] || note "applied here already: $(tr '\n' ' ' <"$WORK/applied-already")"
comm -23 "$WORK/signed-migrations" "$WORK/applied-already" >"$WORK/to-apply"
cmp -s "$WORK/planned-migrations" "$WORK/to-apply" ||
  refuse "the migrations here are not the signed ones: $(tr '\n' ' ' <"$WORK/planned-migrations")"

# A version that is not ready before the update would make the new one's trial start fail too:
# better to say so than to close the site for nothing. Not asked before an urgent release, which
# may be the repair, or a return, nor when the running version is older than its database.
# With one signature nobody can mark a release urgent, so the reason is written down and the trial
# start decides: a repair must be able to get in, and one that is none goes back by itself.
urgent=false
[ ! -f "$WORK/publication.json" ] || urgent="$(jq -r .urgent "$WORK/publication.json")"
if [ "$urgent" = false ] && [ "$IS_RETURN" = false ] && [ ! -s "$WORK/applied-already" ] &&
  ! once "$PREVIOUS_TAG" 600 web python manage.py deployment_readiness --quiet </dev/null >"$WORK/ready" 2>&1; then
  unready="the running version is not ready itself: $(sed -nE 's/^ +- //p' "$WORK/ready" | head -n 1 | cut -c1-300)"
  [ "$SIGNATURES" = 1 ] || refuse "$unready"
  note "WARNING: $unready"
fi

# The release's own checks, from its own image: the pages people open, read as they would and with nothing kept
# (docs/adr/0287). Where the database stays as it is they run now too, beside the version people are using, so that a page
# that does not open, or a check that is wrong, closes nothing. A return is never held back by them: what runs is worse.
own_checks='[ ! -f app/core/management/commands/release_checks.py ] || python manage.py release_checks'
[ "$IS_RETURN" = false ] || own_checks=true
if [ "$IS_RETURN" = false ] && [ ! -s "$WORK/to-apply" ] && [ "$(field '.data_steps | length')" = 0 ]; then
  once "$TARGET_TAG" 600 web sh -c "$own_checks" </dev/null || refuse "a page does not open in the new version (above)"
fi

if [ "$CHECK" = 1 ]; then
  note "MAY BE INSTALLED $VERSION over ${PREVIOUS_REVISION:0:12}; services: $SERVICES"
  exit 0
fi

# -- 4. the site closes --------------------------------------------------------------------------

# A run a person started in Haldus lives in the web process (app/ai_helpers/background.py, its
# lock); it ends by itself within 20 minutes, and stopping the site would cut it off.
[ "$(sql juristid "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database
  WHERE d.datname = current_database() AND l.locktype = 'advisory' AND l.classid = 26520266")" = 0 ] ||
  wait_for "an AI helper is running"
take_host_lock update || wait_for "the host lock is held ($(host_lock_owner))"
ATTEMPT="$(mktemp -d "$STATE/attempts/$SEQUENCE-$(date -u +%Y%m%dT%H%M%SZ).XXXXXX")"
cp -- "$WORK"/*.json "$WORK"/*.json.sig "$WORK/plan" "$ATTEMPT/"
exec > >(tee -a "$ATTEMPT/log") 2>&1
note "$(date -u +%FT%TZ) $VERSION sequence $SEQUENCE over ${PREVIOUS_REVISION:0:12}; services: $SERVICES"

phase closing
stop_services || go_back "the services did not stop"
once "$PREVIOUS_TAG" 1800 web python manage.py recovery_fingerprint --skip-evidence-bytes </dev/null \
  >"$ATTEMPT/fingerprint.json" 2>"$ATTEMPT/fingerprint-errors.txt" || go_back "the fingerprint failed"

JURISTID_HOST_LOCK_FROM_UPDATE=1 JURISTID_UPDATE_REVISION="$PREVIOUS_REVISION" \
  bash "$SCRIPT_DIR/juristid-backup.sh" --project "$JURISTID_PROJECT" \
  --compose-file "$JURISTID_COMPOSE_FILE" --data-root "$DATA_ROOT" --backup-root "$BACKUP_ROOT" \
  >"$ATTEMPT/backup.txt" 2>&1 </dev/null || go_back "the backup failed"
SET_DIR="$(sed -nE 's/^  backup set   (.+)$/\1/p' "$ATTEMPT/backup.txt" | head -n 1)"
[ -n "$SET_DIR" ] && [ -f "$SET_DIR/database.dump" ] || go_back "the backup left no set"
printf '%s\n' "$SET_DIR" >>"$STATE/sets"
bash "$SCRIPT_DIR/juristid-verify-backup.sh" --project "$JURISTID_PROJECT" \
  --compose-file "$JURISTID_COMPOSE_FILE" --set "$SET_DIR" --backup-root "$BACKUP_ROOT" --level 2 --record \
  >"$ATTEMPT/verify.txt" 2>&1 </dev/null || go_back "the backup did not verify"
phase backed-up

# -- 5. the changes, and the trial start ----------------------------------------------------------

manage() { # SECONDS SERVICE COMMAND…
  local seconds="$1" service="$2"
  shift 2
  note "$(date -u +%FT%TZ) manage.py $*"
  once "$TARGET_TAG" "$seconds" "$service" python manage.py "$@" </dev/null
}
if [ -s "$WORK/signed-migrations" ] || [ "$(field '.data_steps | length')" != 0 ] || [ "$SEARCH_REBUILD" = true ]; then
  phase changing
fi
if [ -s "$WORK/signed-migrations" ]; then
  manage 3600 "$MIGRATOR" migrate --no-input || go_back "a migration failed"
  if [ "$MIGRATOR" = migrate ]; then
    manage 600 migrate database_roles --apply-runtime-grants || go_back "the runtime's grants failed"
  fi
fi
# What the ChatGPT connection's roles may read is a list in the code, and a new table may belong on it: the new
# version's own list is set again, without a password, so the roles keep theirs. After the database-role cutover
# `web` may not do this; the start-up check below then says so before the site opens (docs/adr/0287).
if [ -s "$WORK/signed-migrations" ] && [ "$MIGRATOR" = web ]; then
  while read -r service command variable; do
    [[ " $SERVICES " == *" $service "* ]] || continue
    limit="$(sed -n "s/^$variable=//p" "$DATA_ROOT/config/juristid-$service.env" 2>/dev/null | tail -n 1)" || limit=""
    [[ "$limit" =~ ^[1-9][0-9]{0,4}$ ]] || limit=""
    manage 600 web "$command" --apply ${limit:+--statement-timeout-seconds "$limit"} || go_back "$command failed"
  done <<'ROLES'
mcp mcp_db_role MCP_CALL_TIMEOUT_SECONDS
mcp-writer mcp_writer_db_role MCP_WRITE_CALL_TIMEOUT_SECONDS
ROLES
fi
if [ "$(field '.data_steps | length')" != 0 ]; then
  stored_files >"$ATTEMPT/files-before.new" || go_back "the stored files could not be listed"
  mv -- "$ATTEMPT/files-before.new" "$ATTEMPT/files-before"
fi
while IFS= read -r step; do
  [ -n "$step" ] || continue
  mapfile -t words < <(jq -r '.[]' <<<"$step")
  manage 3600 web "${words[@]}" || go_back "the data step ${words[0]} failed"
done < <(field '.data_steps[] | tojson')
files_intact || go_back "a data step broke the rule for stored files"
rm -f -- "$ATTEMPT/files-before" "$ATTEMPT/files-after"
if [ "$SEARCH_REBUILD" = true ]; then
  manage 3600 web rebuild_search_index || go_back "the search index could not be rebuilt"
fi

# The checks that stop `web` from serving, then readiness, then the real server on an address
# only its own container has. A return runs on a database newer than itself, which readiness
# is there to refuse; the checks and the server still have to pass.
readiness='python manage.py deployment_readiness --quiet'
[ "$IS_RETURN" = false ] || readiness=true
trial="set -e
python manage.py check --deploy --database default --fail-level ERROR
$readiness
$own_checks
gunicorn config.wsgi:application --bind 127.0.0.1:8000 --workers 1 --timeout 60 & server=\$!
python - <<'PY'
import json, sys, time, urllib.error, urllib.request

class Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args): return None

def get(path):
    request = urllib.request.Request('http://127.0.0.1:8000' + path, headers={'X-Forwarded-Proto': 'https'})
    try:
        with urllib.request.build_opener(Stay).open(request, timeout=30) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as answer:
        return answer.code, b''

for _ in range(60):
    try:
        status, body = get('/healthz')
        break
    except OSError:
        time.sleep(2)
else:
    sys.exit('the server did not answer')
if status != 200 or json.loads(body)['status'] != 'ok':
    sys.exit('healthz answered %s' % status)
status, _ = get('/')
if status >= 500:
    sys.exit('the front page answered %s' % status)
print('trial start passed')
PY
kill \$server"
note "$(date -u +%FT%TZ) trial start"
once "$TARGET_TAG" 900 web sh -c "$trial" </dev/null || go_back "the trial start failed"
for service in mcp mcp-writer; do
  [[ " $SERVICES " != *" $service "* ]] ||
    once "$TARGET_TAG" 300 "$service" python manage.py check --fail-level ERROR </dev/null ||
    go_back "$service would not start"
done

# -- 6. the site opens -------------------------------------------------------------------------------

open_site
