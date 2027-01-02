#!/usr/bin/env bash
#
# Run `manage.py export_all_data` beside the live stack without getting in its way
# (docs/adr/0268, docs/data-export.md).
#
# The export reads one moment of the database for as long as it runs. A migration
# would wait behind that, and every page behind the migration. So this takes the
# locks a release, the nightly cycle, the Lovable sync and the backup take, in
# their order, and refuses while any of them is held; and it starts only in hours
# that leave its whole time limit before the first job of the night.
#
# The export gets a container of its own, from the image the live `web` runs, with
# its own memory ceiling: running out of memory ends the export, not the register.
#
# With --requested it is the server's side of Haldus -> Eksport, run by cron every 20
# minutes (deploy/unraid-main/cron/juristid-export.cron): it deletes exports past their
# days (once an hour outside the export's hours), and makes one only when an administrator asked for it.
# With nothing to delete and nothing asked for, one question to the database container ends it
# (lib.sh `quick_export_sql`, docs/adr/0288). What keeps an export from
# starting (the hour, a held lock) is then no failure: the request waits for the next firing.
#
# For a test only: JURISTID_HOST_LOCK, JURISTID_CYCLE_LOCK, JURISTID_EXPORT_NOW
# (epoch seconds).
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

readonly CONTAINER="juristid-data-export"
readonly WEB="juristid-main-web"
#: The account the application runs as in its image.
readonly APP_USER=10001
readonly LIMIT_SECONDS=7200
#: Tallinn hours it may start in. The last start plus the limit is 22:00; the
#: nightly backup is the first job after that.
readonly FIRST_HOUR=8
readonly LAST_HOUR=19

usage() {
  cat <<'USAGE'
Usage:
  juristid-export.sh --compose-file PATH --data-root DIR --backup-root DIR
                     --out DIR --by ADDRESS --reason TEXT
                     [--project NAME] [--memory SIZE] [--reserve-gb N] [--zip-mb N]
  juristid-export.sh --requested --compose-file PATH --data-root DIR --backup-root DIR
                     [--project NAME] [--memory SIZE] [--reserve-gb N] [--zip-mb N]

  --out          an existing folder, outside --data-root's appdata and --backup-root;
                 the export goes to <out>/juristid-eksport, readable by nobody else
  --by           the sign-in address of an account administrator
  --reason       why; kept in the security log
  --memory       the container's ceiling (default 2g)
  --reserve-gb   stop rather than leave less than this free (default 20)
  --zip-mb       ZIP files of about this size (default 1000); 0 leaves the plain folder
USAGE
}

JURISTID_PROJECT="$JURISTID_PRODUCTION_PROJECT"
DATA_ROOT=""
BACKUP_ROOT=""
OUT=""
BY=""
REASON=""
MEMORY=2g
RESERVE_GB=20
ZIP_MB=1000
REQUESTED=0
while [ $# -gt 0 ]; do
  case "$1" in
    --project) JURISTID_PROJECT="${2:-}"; shift 2 ;;
    --compose-file) JURISTID_COMPOSE_FILE="${2:-}"; shift 2 ;;
    --data-root) DATA_ROOT="${2:-}"; shift 2 ;;
    --backup-root) BACKUP_ROOT="${2:-}"; shift 2 ;;
    --requested) REQUESTED=1; shift ;;
    --out) OUT="${2:-}"; shift 2 ;;
    --by) BY="${2:-}"; shift 2 ;;
    --reason) REASON="${2:-}"; shift 2 ;;
    --memory) MEMORY="${2:-}"; shift 2 ;;
    --reserve-gb) RESERVE_GB="${2:-}"; shift 2 ;;
    --zip-mb) ZIP_MB="${2:-}"; shift 2 ;;
    -h | --help) usage; exit 0 ;;
    *) usage >&2; die "unknown argument: $1" ;;
  esac
done

require_known_project "$JURISTID_PROJECT"
needed=(JURISTID_COMPOSE_FILE DATA_ROOT BACKUP_ROOT)
if [ "$REQUESTED" = 0 ]; then
  needed+=(OUT BY REASON)
elif [ -n "$OUT$BY$REASON" ]; then
  usage >&2
  die "--requested takes no --out, --by or --reason: the request has them"
fi
for given in "${needed[@]}"; do
  [ -n "${!given}" ] || { usage >&2; die "$given is missing"; }
done
[[ "$MEMORY" =~ ^[1-9][0-9]*[mg]$ ]] || die "--memory is a number and m or g, not '$MEMORY'"
[[ "$RESERVE_GB" =~ ^[0-9]+$ ]] || die "--reserve-gb is a whole number, not '$RESERVE_GB'"
[[ "$ZIP_MB" =~ ^[0-9]+$ ]] || die "--zip-mb is a whole number, not '$ZIP_MB'"
require_file "$JURISTID_COMPOSE_FILE" "compose file"
require_directory "$DATA_ROOT" "data root"
require_directory "$BACKUP_ROOT" "backup root"
require_command docker "the export runs in a container"
if [ "$REQUESTED" = 1 ]; then
  # Where the running application looks for them. No application or no folder: nothing to do.
  OUT="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/srv/eksport"}}{{.Source}}{{end}}{{end}}' "$WEB" 2>/dev/null)" || OUT=""
  [ -n "$OUT" ] || exit 0
fi
require_directory "$OUT" "output folder"

# One folder has several names on this host: /mnt/user/x is also /mnt/disk1/x.
# So what is compared is the path below the disk.
below_the_disk() {
  local path
  path="$(cd -- "$1" && pwd -P)"
  printf '%s/' "$path" | sed -E 's#^/mnt/[^/]+/#/#'
}
out_below="$(below_the_disk "$OUT")"
for kept in "$DATA_ROOT/.." "$BACKUP_ROOT"; do
  kept_below="$(below_the_disk "$kept")"
  case "$out_below" in
    "$kept_below"*) die "$OUT is inside $kept, which is copied every night. The export is restricted content and must not be copied with it; choose another folder." ;;
  esac
done
# The share the historical corpus is in. The host's own backup to a USB disk copies it
# every night and keeps the old copies.
case "$out_below" in
  /juristid-main/*) die "$OUT is in the juristid-main share, which is copied to the USB backup every night. The export is restricted content and must not be copied with it; choose another folder." ;;
esac

now="${JURISTID_EXPORT_NOW:-$(date -u +%s)}"
clock="$(tallinn_clock "$now")"
hour="${clock:11:2}"
hour=$((10#$hour))
outside_hours=0
if [ "$hour" -lt "$FIRST_HOUR" ] || [ "$hour" -gt "$LAST_HOUR" ]; then outside_hours=1; fi

if [ "$REQUESTED" = 1 ]; then
  # No export starts at night: then one question an hour, for the exports that are past
  # their days. The hour's first firing asks it, so this is the cron line's interval.
  if [ "$outside_hours" = 1 ] && [ "$((10#${clock:14:2}))" -ge 20 ]; then exit 0; fi
  # Docker makes a missing folder as root's, and the application has to write here.
  install -d -m 0700 -o "$APP_USER" -g "$APP_USER" "$OUT"
  # NOTHING, and every folder there is a finished export's: this firing has no work.
  if quick="$(quick_ask "$(quick_export_sql)" -c default_transaction_read_only=on)"; then
    idle=0
    case "$quick" in NOTHING | "NOTHING "*) idle=1 ;; esac
    for path in "$OUT"/juristid-eksport-*; do
      [ -e "$path" ] || [ -L "$path" ] || continue
      case "$quick " in *" ${path##*/} "*) ;; *) idle=0 ;; esac
    done
    if [ "$idle" = 1 ]; then exit 0; fi
  else
    note "the quick question failed; asking the application"
  fi
  answer="$(docker exec "$WEB" python manage.py data_export_requests poll </dev/null)" \
    || die "$WEB did not say whether an export is asked for"
  case "$answer" in
    DUE) ;;
    NOTHING) exit 0 ;;
    *) die "unexpected answer about requested exports: $answer" ;;
  esac
fi

# What stops an export that a person started is an error they read. A requested one waits.
not_now() {
  if [ "$REQUESTED" = 1 ]; then
    note "waits: $1"
    exit 0
  fi
  die "$1"
}

if [ "$outside_hours" = 1 ]; then
  not_now "it is ${clock:11:5} in Tallinn. An export starts between $FIRST_HOUR:00 and $LAST_HOUR:59, so that it cannot meet the night's backup, sync and cycle."
fi

# Lock order as everywhere (lib.sh): the cycle's lock, then the host lock.
lock_rc=0
take_cycle_lock data-export || lock_rc=$?
case "$lock_rc" in
  0) ;;
  1) not_now "a release, a restore or the nightly cycle is running ($(cycle_lock_owner)). Nothing was exported." ;;
  *) die "could not take $JURISTID_CYCLE_LOCK (is flock installed?). Nothing was exported." ;;
esac
take_host_lock data-export || not_now "another operation holds $JURISTID_HOST_LOCK ($(host_lock_owner)). Nothing was exported."

OVERRIDE=""
STARTED=0
finish() {
  # The container first: while it reads, the locks stay.
  if [ "$STARTED" = 1 ]; then
    docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
    if [ "$REQUESTED" = 1 ]; then
      # A killed export cannot write down that it ended. The next firing deletes what it left.
      docker exec "$WEB" python manage.py data_export_requests interrupted </dev/null >/dev/null 2>&1 || true
    fi
    # A killed export cannot say this itself.
    for left in "$OUT"/juristid-eksport/*.pooleli; do
      [ ! -d "$left" ] || note "UNFINISHED AND CONFIDENTIAL, delete it: $left"
    done
  fi
  [ -z "$OVERRIDE" ] || rm -f -- "$OVERRIDE"
  release_host_lock
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# The code that belongs to the live schema, whatever tag this shell would resolve.
image="$(docker inspect -f '{{.Config.Image}}' "$WEB")" || die "$WEB is not there to take the image from"
case "$image" in
  juristid-main-web:?*) ;;
  *) die "$WEB runs '$image', which is not a release image" ;;
esac
export JURISTID_IMAGE_TAG="${image#*:}"

OVERRIDE="$(mktemp)"
printf 'services:\n  web:\n    mem_limit: %s\n    memswap_limit: %s\n' "$MEMORY" "$MEMORY" >"$OVERRIDE"

if [ "$REQUESTED" = 1 ]; then
  # The service's own mount is the folder.
  volume=()
  task=(data_export_requests run-next)
else
  install -d -m 0700 -o "$APP_USER" -g "$APP_USER" "$OUT/juristid-eksport"
  volume=(-v "$OUT/juristid-eksport:/eksport")
  task=(export_all_data --out /eksport --by "$BY" --reason "$REASON")
fi

note "image $image, memory $MEMORY, at most $((LIMIT_SECONDS / 60)) minutes"
STARTED=1
juristid_compose -f "$OVERRIDE" run --rm --no-deps -T --name "$CONTAINER" \
  "${volume[@]}" web \
  timeout -k 30 "$LIMIT_SECONDS" nice -n 19 \
  python manage.py "${task[@]}" --reserve-gb "$RESERVE_GB" --zip-mb "$ZIP_MB" </dev/null
STARTED=0
if [ "$REQUESTED" = 1 ]; then
  note "The requested export is in $OUT"
else
  note "The export is in $OUT/juristid-eksport"
fi
