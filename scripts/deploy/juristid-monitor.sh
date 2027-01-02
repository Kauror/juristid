#!/usr/bin/env bash
#
# Run the read-only checks the runbooks already name, and tell somebody when
# one fails. Nothing here repairs, rebuilds or writes to the application: every
# command below is one the runbooks document as safe to run at any time. What
# it writes: its own state files, and the application containers' logs it
# keeps under MONITOR_APP_LOG_DIR. What it restarts: only a tunnel container
# (`mcp-tunnel`, `tunnel`) that stayed unhealthy for two checks in a row, at
# most once in six hours, and it says so (quality audit 2026-11, QA26-OPS-06).
#
# WHY THIS EXISTS
#
# The 2026-10-29 security and resilience review found that every check the
# system has — container health, `/healthz`, `production_status`, the backup
# age check, the Lovable sync ledger, the audit tables — ends in an exit code,
# a log line or a page that nobody is pushed to read. The host's own watchdog
# calls Unraid's `notify`, but knows half the Juristid containers and nothing
# of the application. This wrapper is the one place the application's checks
# become notifications, through the same `notify` the host already uses.
#
# TIERS
#
#   --tier fast     every 15 minutes: containers (restarting an unhealthy
#                   tunnel), /healthz, the database, the «Uus teema» reader,
#                   free space, keeping the application logs, an optional
#                   heartbeat ping
#   --tier daily    once a day: backup age against the RPO, unfinished
#                   backup runs, the nightly dump's age, the Lovable sync's
#                   last scheduled night, the nightly cycle's last night
#                   (docs/adr/0229 §6), production_status, the database
#                   roles of web and every worker (drift, not the known
#                   pre-cutover state), log error counts, authentication
#                   failure counts, and the update watch's verdict
#                   (docs/adr/0242) when it is configured; and, once per
#                   release, how its first night went (docs/adr/0229)
#   --tier weekly   once a week: evidence integrity (structural), a level-2
#                   verification of the newest set, and an INFO digest: the
#                   week's nights, backup freshness, the checks still
#                   failing, the update watch and the host's versions
#   --tier logs     only keep the application logs: a release runs it before
#                   it recreates the containers (their logs die with them)
#
# Every finished run writes `last-run-<tier>` in --state-dir; the host
# watchdog reads `last-run-fast` to tell when the monitor itself has stopped.
# A run that cannot start (environment file missing or open, a setting
# absent) sends «CRIT monitor», at most once in six hours.
#
# ONE MESSAGE PER TRANSITION
#
# A check that fails sends one message when it starts failing and one when it
# recovers, never one per run; a WARN that persists is repeated once a day. The
# state lives in --state-dir, one small file per check. A dry run prints what
# it would send and touches no state.
#
# WHAT A MESSAGE MAY CARRY
#
# A check's name, a container's name, a count, an age, a size, the first line
# of a log that names no record. Never a Matter, a person, an address, a
# secret, a path under the evidence tree, or a traceback body.
#
# THE NUMBERS THAT ARE DECISIONS
#
# The RPO (`MONITOR_RPO_HOURS`) has no default: the age check it feeds refuses
# to invent one (docs/open-decisions.md), and so does this. The other
# thresholds default to the values the review proposed and are overridable in
# the environment file.
#
# EXIT STATUS
#
#   0  the checks ran (whatever they found — findings are notifications)
#   1  the wrapper itself could not run (arguments, environment file, tools)

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

TIER=""
ENV_FILE=""
STATE_DIR=""
DRY_RUN=0

usage() {
  cat <<'USAGE'
usage: juristid-monitor.sh --tier fast|daily|weekly|logs --env-file PATH --state-dir DIR [--dry-run]

The environment file (root, mode 600) names the deployment and the thresholds:

  MONITOR_PROJECT            Compose project (default juristid-main)
  MONITOR_COMPOSE_FILE       the Compose file (required)
  MONITOR_DATA_ROOT          the appdata root holding evidence/ (required)
  MONITOR_BACKUP_ROOT        the backup root holding sets/ (required)
  MONITOR_HEALTHZ_URL        the public /healthz (optional; skipped if empty)
  MONITOR_DUMP_DIR           the host's nightly pg_dump directory (optional)
  MONITOR_SYNC_LOG_DIR       the Lovable sync's log directory (optional)
  MONITOR_NIGHTLY_DIR        the nightly cycle's directory, nightly/ (optional; set it
                             when the cycle is installed — then a night that never
                             started is reported)
  MONITOR_APPDATA_BACKUP_DIR the Unraid Appdata Backup tree (optional)
  MONITOR_HEARTBEAT_URL      a dead-man's-switch URL to ping after a fast run (optional)
  MONITOR_UPDATE_WATCH_URL   the GitHub API URL of the open `update-watch` issue list
  MONITOR_AI_ENV_FILE        optional: the env file with the model key, for the update assessment
                             (optional; docs/adr/0242 — read-only, public, nothing is sent)
  MONITOR_APP_LOG_DIR        where the application logs are kept (default: MONITOR_DATA_ROOT/app-logs, 30 days)
  MONITOR_MCP_PROFILE_ON     1 while the mcp profile is meant to be running (default 0)
  MONITOR_SCANNER_PROFILE_ON 1 while the scanner profile is meant to be running (default 0; docs/adr/0270)
  MONITOR_RPO_HOURS          the backup age limit — required for --tier daily, no default
  MONITOR_FREE_GIB_WARN      free space warning (default 20)
  MONITOR_FREE_GIB_CRIT      free space critical (default 5)
  MONITOR_ERRORS_WARN        log error lines per container per day before a WARN (default 0)
  MONITOR_GATE_FAIL_WARN     failed gate attempts per day before a WARN (default 20)
  MONITOR_LOCKED_OUT_WARN    gate lockouts per day before a WARN (default 3)
  MONITOR_STEP_UP_FAIL_WARN  administrator step-up failures per day before a WARN (default 3)
  MONITOR_NOTIFY             the notify command (default /usr/local/emhttp/webGui/scripts/notify)
USAGE
}

while [ $# -gt 0 ]; do
  case "$1" in
    --tier) TIER="${2:-}"; shift 2 ;;
    --env-file) ENV_FILE="${2:-}"; shift 2 ;;
    --state-dir) STATE_DIR="${2:-}"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h | --help) usage; exit 0 ;;
    *) usage >&2; die "unknown argument: $1" ;;
  esac
done

case "$TIER" in
  fast | daily | weekly | logs) : ;;
  *) usage >&2; die "--tier must be fast, daily, weekly or logs" ;;
esac
[ -n "$ENV_FILE" ] || { usage >&2; die "--env-file is required"; }
[ -n "$STATE_DIR" ] || { usage >&2; die "--state-dir is required"; }

#: A monitor that cannot run must not look like a healthy one (quality audit
#: QA26-OPS-05): every alarm below depends on this script, and cron discards its
#: output. Once its arguments are known, a refusal is also sent — at most once
#: in six hours, so a broken setup does not alert every 15 minutes.
monitor_cannot_run() {
  local reason="$1" notifier marker
  notifier="${MONITOR_NOTIFY:-${JURISTID_MONITOR_NOTIFY:-/usr/local/emhttp/webGui/scripts/notify}}"
  marker="$STATE_DIR/monitor-cannot-run"
  if [ "$DRY_RUN" != 1 ] && [ -x "$notifier" ] &&
    { [ ! -e "$marker" ] || [ -n "$(find "$marker" -mmin +360 2>/dev/null)" ]; }; then
    "$notifier" -e "Juristid monitor" -s "CRIT monitor" -d "the $TIER check could not run: $reason" -i alert >/dev/null 2>&1 || true
    mkdir -p "$STATE_DIR" 2>/dev/null && touch "$marker" 2>/dev/null || true
  fi
  die "$reason"
}

[ -f "$ENV_FILE" ] || monitor_cannot_run "$ENV_FILE does not exist"

# Root-owned and private on the host. Only checked where this runs as root: a
# non-root test harness cannot hold a mode-600 file on every filesystem, and
# cannot read root's file either way.
if [ "$(id -u)" = 0 ]; then
  mode="$(stat -c '%a' "$ENV_FILE" 2>/dev/null || echo '')"
  case "$mode" in
    600 | 400 | '') : ;;
    *) monitor_cannot_run "$ENV_FILE is mode $mode; it must be 600" ;;
  esac
fi

# Read KEY=value lines only; never `source`, which would execute the file.
monitor_setting() {
  local key="$1" line
  line="$(grep -E "^${key}=" "$ENV_FILE" | tail -n 1 || true)"
  printf '%s' "${line#"${key}="}"
}

MONITOR_PROJECT="$(monitor_setting MONITOR_PROJECT)"
MONITOR_PROJECT="${MONITOR_PROJECT:-juristid-main}"
MONITOR_COMPOSE_FILE="$(monitor_setting MONITOR_COMPOSE_FILE)"
MONITOR_DATA_ROOT="$(monitor_setting MONITOR_DATA_ROOT)"
MONITOR_BACKUP_ROOT="$(monitor_setting MONITOR_BACKUP_ROOT)"
MONITOR_HEALTHZ_URL="$(monitor_setting MONITOR_HEALTHZ_URL)"
MONITOR_DUMP_DIR="$(monitor_setting MONITOR_DUMP_DIR)"
MONITOR_SYNC_LOG_DIR="$(monitor_setting MONITOR_SYNC_LOG_DIR)"
MONITOR_NIGHTLY_DIR="$(monitor_setting MONITOR_NIGHTLY_DIR)"
MONITOR_APPDATA_BACKUP_DIR="$(monitor_setting MONITOR_APPDATA_BACKUP_DIR)"
MONITOR_HEARTBEAT_URL="$(monitor_setting MONITOR_HEARTBEAT_URL)"
MONITOR_UPDATE_WATCH_URL="$(monitor_setting MONITOR_UPDATE_WATCH_URL)"
MONITOR_AI_ENV_FILE="$(monitor_setting MONITOR_AI_ENV_FILE)"
MONITOR_MCP_PROFILE_ON="$(monitor_setting MONITOR_MCP_PROFILE_ON)"
MONITOR_SCANNER_PROFILE_ON="$(monitor_setting MONITOR_SCANNER_PROFILE_ON)"
MONITOR_RPO_HOURS="$(monitor_setting MONITOR_RPO_HOURS)"
MONITOR_FREE_GIB_WARN="$(monitor_setting MONITOR_FREE_GIB_WARN)"
MONITOR_FREE_GIB_CRIT="$(monitor_setting MONITOR_FREE_GIB_CRIT)"
MONITOR_ERRORS_WARN="$(monitor_setting MONITOR_ERRORS_WARN)"
MONITOR_GATE_FAIL_WARN="$(monitor_setting MONITOR_GATE_FAIL_WARN)"
MONITOR_LOCKED_OUT_WARN="$(monitor_setting MONITOR_LOCKED_OUT_WARN)"
MONITOR_STEP_UP_FAIL_WARN="$(monitor_setting MONITOR_STEP_UP_FAIL_WARN)"
MONITOR_NOTIFY="$(monitor_setting MONITOR_NOTIFY)"
MONITOR_NOTIFY="${MONITOR_NOTIFY:-${JURISTID_MONITOR_NOTIFY:-/usr/local/emhttp/webGui/scripts/notify}}"
MONITOR_FREE_GIB_WARN="${MONITOR_FREE_GIB_WARN:-20}"
MONITOR_FREE_GIB_CRIT="${MONITOR_FREE_GIB_CRIT:-5}"
MONITOR_ERRORS_WARN="${MONITOR_ERRORS_WARN:-0}"
MONITOR_GATE_FAIL_WARN="${MONITOR_GATE_FAIL_WARN:-20}"
MONITOR_LOCKED_OUT_WARN="${MONITOR_LOCKED_OUT_WARN:-3}"
MONITOR_STEP_UP_FAIL_WARN="${MONITOR_STEP_UP_FAIL_WARN:-3}"
MONITOR_MCP_PROFILE_ON="${MONITOR_MCP_PROFILE_ON:-0}"
MONITOR_SCANNER_PROFILE_ON="${MONITOR_SCANNER_PROFILE_ON:-0}"

[ -n "$MONITOR_COMPOSE_FILE" ] || monitor_cannot_run "$ENV_FILE sets no MONITOR_COMPOSE_FILE"
[ -n "$MONITOR_DATA_ROOT" ] || monitor_cannot_run "$ENV_FILE sets no MONITOR_DATA_ROOT"
[ -n "$MONITOR_BACKUP_ROOT" ] || monitor_cannot_run "$ENV_FILE sets no MONITOR_BACKUP_ROOT"
# A test instance alerts nobody and reports to nobody (docs/adr/0271): no check, no
# heartbeat, no reading of the update list. `logs` stays: a release runs it before it
# replaces the containers, and it only copies their logs aside. Only exactly `test`: with a
# role that is a mistake everything is checked, and the mistake is reported.
INSTANCE_KIND="$(instance_kind "$MONITOR_DATA_ROOT/config/juristid.env")"
if [ "$TIER" != logs ] && [ "$INSTANCE_KIND" = test ]; then
  note "Juristid monitor, tier $TIER: not the live instance, nothing checked or sent"
  exit 0
fi
if [ "$TIER" = daily ]; then
  case "$MONITOR_RPO_HOURS" in
    '' | *[!0-9]*) monitor_cannot_run "$ENV_FILE sets no MONITOR_RPO_HOURS. The backup age limit is the RPO, a decision (docs/open-decisions.md); it has no default here either." ;;
  esac
fi
#: Where the application containers' logs are kept past a release (QA26-OPS-04).
MONITOR_APP_LOG_DIR="$(monitor_setting MONITOR_APP_LOG_DIR)"
MONITOR_APP_LOG_DIR="${MONITOR_APP_LOG_DIR:-$MONITOR_DATA_ROOT/app-logs}"
MONITOR_APP_LOG_DAYS=30
require_known_project "$MONITOR_PROJECT"
require_command docker "the checks read the Compose stack"
JURISTID_PROJECT="$MONITOR_PROJECT"
JURISTID_COMPOSE_FILE="$MONITOR_COMPOSE_FILE"

mkdir -p "$STATE_DIR"

# -- notifications -----------------------------------------------------------

#: Severity → Unraid importance.
importance_of() {
  case "$1" in
    CRIT) printf 'alert' ;;
    WARN) printf 'warning' ;;
    *) printf 'normal' ;;
  esac
}

#: One line per notification, kept in the state directory (TQ-D1-04): cron
#: discards this script's output, so without it nothing on the host says what
#: was sent, when, or that `notify` refused it. Severity, key and the notifier's
#: exit status only, never the message. Unraid's `notify` exits 0 once it has
#: stored the message, whatever its agents (Telegram) then did: `notify_rc=0`
#: proves the hand-over to Unraid, not delivery to a person (docs/alerts.md).
SENT_LOG_KEEP=500
record_sent() {
  local severity="$1" key="$2" outcome="$3" log="$STATE_DIR/sent.log" lines
  printf '%s %s %s %s\n' "$(date -u +%FT%TZ)" "$severity" "$key" "$outcome" >>"$log" 2>/dev/null || return 0
  lines="$(wc -l <"$log" 2>/dev/null || printf '0')"
  if [ "${lines:-0}" -gt $((SENT_LOG_KEEP * 2)) ]; then
    if tail -n "$SENT_LOG_KEEP" "$log" >"$log.tmp" 2>/dev/null; then
      mv -f "$log.tmp" "$log" 2>/dev/null || rm -f "$log.tmp"
    else
      rm -f "$log.tmp"
    fi
  fi
}

send() {
  local severity="$1" key="$2" message="$3" rc
  if [ "$DRY_RUN" = 1 ]; then
    note "DRY-RUN notify [$severity] $key: $message"
    return 0
  fi
  if [ -x "$MONITOR_NOTIFY" ]; then
    rc=0
    "$MONITOR_NOTIFY" -e "Juristid monitor" -s "$severity $key" -d "$message" -i "$(importance_of "$severity")" >/dev/null 2>&1 || rc=$?
    [ "$rc" = 0 ] || note "WARNING: notify failed for $key"
    record_sent "$severity" "$key" "notify_rc=$rc"
    return "$rc"
  else
    note "WARNING: $MONITOR_NOTIFY is not executable; would have sent [$severity] $key: $message"
    record_sent "$severity" "$key" "notify_missing"
    return 1
  fi
}

#: Send, unless the notifier refused this key and severity less than an hour ago. The empty
#: file `refused-<severity>-<key>` is the time of that refusal; a message that went clears them.
send_or_hold() {
  local severity="$1" key="$2" message="$3" refused="$STATE_DIR/refused-$1-$2"
  if [ -n "$(find "$refused" -mmin -60 2>/dev/null)" ]; then
    note "$severity $key: refused less than an hour ago, not sent again yet"
    return 1
  fi
  if send "$severity" "$key" "$message"; then
    rm -f -- "$STATE_DIR/refused-WARN-$key" "$STATE_DIR/refused-CRIT-$key" "$STATE_DIR/refused-recovered-$key"
    return 0
  fi
  touch "$refused"
  return 1
}

#: Record a verdict and notify on the transition. `ok` after a failure sends a
#: recovery; a WARN or CRIT that persists is repeated once a day, not per run. A day is 23
#: hours here: the daily run may come a few seconds earlier than yesterday's. A message the
#: notifier refused leaves the state as it was, so a later run sends it again: at most once
#: an hour for the same key and severity, because one of its channels may have delivered it.
report() {
  local key="$1" severity="$2" message="$3" state previous
  state="$STATE_DIR/$key"
  previous="$(cat "$state" 2>/dev/null || printf 'ok')"
  note "$severity $key: $message"
  if [ "$DRY_RUN" = 1 ]; then
    [ "$severity" = ok ] && [ "$previous" = ok ] || send "$severity" "$key" "$message"
    return 0
  fi
  if [ "$severity" != "$previous" ]; then
    if [ "$severity" = ok ]; then
      send_or_hold recovered "$key" "$message" || return 0
    else
      send_or_hold "$severity" "$key" "$message" || return 0
    fi
    printf '%s\n' "$severity" > "$state"
    return 0
  fi
  if [ "$severity" != ok ] && [ -n "$(find "$state" -mmin +1380 2>/dev/null)" ]; then
    send_or_hold "$severity" "$key" "$message (still)" || return 0
    touch "$state"
  fi
}

#: INFO never has a transition: it is sent whenever it is produced.
inform() {
  local key="$1" message="$2"
  note "INFO $key: $message"
  send INFO "$key" "$message" || true
}

# -- helpers -------------------------------------------------------------------

container_name() {
  printf '%s-%s' "$MONITOR_PROJECT" "$1"
}

#: The containers this deployment must have running: the always-on ones, and
#: the AI-access trio only while the profile is meant to be on. The two parser
#: containers (r96, docs/adr/0230) are always on: a stopped `intake-parser`
#: hands every uploaded file back unread, a stopped `batch-parser` leaves the
#: nightly document reads unread. Watched like the other application services
#: (running and not unhealthy) and never restarted by the monitor.
expected_containers() {
  printf '%s\n' db web intake-reader worker tunnel
  printf '%s\n' intake-parser batch-parser
  if [ "$MONITOR_MCP_PROFILE_ON" = 1 ]; then
    printf '%s\n' mcp mcp-writer mcp-tunnel
  fi
  if [ "$MONITOR_SCANNER_PROFILE_ON" = 1 ]; then
    printf '%s\n' file-scanner clamav
  fi
}

free_gib_at() {
  local kib
  kib="$(free_kib "$1" 2>/dev/null || printf 0)"
  printf '%s' $((kib / 1024 / 1024))
}

newest_file_age_hours() {
  # The newest regular file in a directory, by mtime; prints the age in hours
  # or nothing when the directory holds no file.
  local directory="$1" newest
  newest="$(find "$directory" -maxdepth 1 -type f -printf '%T@ %p\n' 2>/dev/null | sort -n | tail -n 1 | cut -d' ' -f2- || true)"
  [ -n "$newest" ] || return 0
  printf '%s' $(( ( $(date +%s) - $(stat -c %Y "$newest") ) / 3600 ))
}

# -- fast ----------------------------------------------------------------------

#: The containers the monitor may restart on its own: the two tunnels, which hold
#: no data and only reconnect. `mcp-tunnel` stayed unhealthy 0.5–12 h three
#: times in 14 days after a db/mcp restart until a person restarted it (quality
#: audit QA26-OPS-06). Restarted after two unhealthy runs in a row (~30 min), at
#: most once in six hours each; every restart is sent.
SELF_HEALING="mcp-tunnel tunnel"

heal() {
  local service="$1" name="$2" count_file="$STATE_DIR/unhealthy-$1" stamp="$STATE_DIR/restarted-$1" count
  count=$(( $(cat "$count_file" 2>/dev/null || printf 0) + 1 ))
  if [ "$DRY_RUN" = 1 ]; then
    note "DRY-RUN $service unhealthy (run $count); would restart after 2"
    return 1
  fi
  printf '%s\n' "$count" > "$count_file"
  [ "$count" -ge 2 ] || return 1
  if [ -e "$stamp" ] && [ -z "$(find "$stamp" -mmin +360 2>/dev/null)" ]; then
    return 1
  fi
  touch "$stamp"
  rm -f -- "$count_file"
  if docker restart "$name" >/dev/null 2>&1; then
    inform restarted "$service was unhealthy for two checks in a row and was restarted. If it stays unhealthy, see docs/mcp/OPERATIONS.md."
    return 0
  fi
  inform restarted "$service was unhealthy for two checks in a row; restarting it failed."
  return 1
}

#: The virus check's containers run although this monitor was not told to watch them: a
#: stop of either would then be said by nobody.
check_scanner_watched() {
  local service running=""
  if [ "$MONITOR_SCANNER_PROFILE_ON" != 1 ]; then
    for service in file-scanner clamav; do
      [ "$(docker inspect -f '{{.State.Status}}' "$(container_name "$service")" 2>/dev/null || true)" != running ] || running="$running $service"
    done
  fi
  if [ -n "$running" ]; then
    report scanner_watch WARN "running but not watched:$running. Set MONITOR_SCANNER_PROFILE_ON=1 in the monitor's settings file."
  else
    report scanner_watch ok "the virus check is watched, or does not run here"
  fi
}

#: An update (docs/adr/0273) closes the site on purpose. While it runs, and for at most two
#: hours after it began, nothing is said about the services it stops or about the site. It
#: runs only when its live process holds the host lock; a journal alone is an interrupted one.
#: The two hours count from the attempt's own folder, so resuming does not start them again.
UPDATE_QUIET_SECONDS=7200
UPDATED_SERVICES=" web intake-reader worker intake-parser batch-parser mcp mcp-writer file-scanner "
update_is_running() {
  local state="$MONITOR_DATA_ROOT/update" owner pid stamp began now
  [ -f "$state/journal" ] && [ ! -e "$state/NEEDS-A-PERSON" ] || return 1
  owner="$(host_lock_owner)"
  [[ "$owner" =~ ^owner=update\ pid=([0-9]+)\  ]] || return 1
  pid="${BASH_REMATCH[1]}"
  grep -qaF 'juristid-update.sh' "/proc/$pid/cmdline" 2>/dev/null || return 1
  stamp="$(sed -nE 's/^ATTEMPT=.*-([0-9]{8})T([0-9]{2})([0-9]{2})([0-9]{2})Z\.[^/]*$/\1 \2:\3:\4/p' "$state/journal")"
  [ -n "$stamp" ] && began="$(date -u -d "$stamp" +%s 2>/dev/null)" || return 1
  now="${JURISTID_MONITOR_NOW:-$(date -u +%s)}"
  [ "$now" -ge "$began" ] && [ $((now - began)) -lt "$UPDATE_QUIET_SECONDS" ]
}

check_containers() {
  local service name state down="" updating=0
  ! update_is_running || updating=1
  while read -r service; do
    if [ "$updating" = 1 ] && [[ "$UPDATED_SERVICES" == *" $service "* ]]; then continue; fi
    name="$(container_name "$service")"
    state="$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$name" 2>/dev/null || printf 'absent none')"
    case "$state" in
      "running healthy" | "running none" | "running starting")
        [ "$DRY_RUN" = 1 ] || rm -f -- "$STATE_DIR/unhealthy-$service"
        ;;
      "running unhealthy")
        # Still reported until it is healthy again; the restart is sent on its own.
        if [[ " $SELF_HEALING " == *" $service "* ]] && heal "$service" "$name"; then
          down="$down $service(restarted)"
        else
          down="$down $service(${state// //})"
        fi
        ;;
      *) down="$down $service(${state// //})" ;;
    esac
  done < <(expected_containers)
  if [ -n "$down" ]; then
    report containers CRIT "not running or unhealthy:$down. See deploy/unraid-main/README.md, Everyday operations (the stack's ps and logs)."
  elif [ "$updating" = 1 ]; then
    note "an update is running: nothing is said about the services it stops"
  else
    report containers ok "every expected container is running"
  fi
}

#: The role decides what may reach outside and whether this monitor speaks at all, so a
#: value that is neither is an alarm of its own. The value is never repeated.
check_instance_role() {
  if [ "$INSTANCE_KIND" = unknown ]; then
    report instance_role CRIT "JURISTID_INSTANCE_ROLE in config/juristid.env is neither live nor test, or the file cannot be read. The nightly cycle and the sync do not run until it is corrected; the backup does. docs/adr/0271."
  else
    report instance_role ok "the instance role is $INSTANCE_KIND"
  fi
}

check_healthz() {
  [ -n "$MONITOR_HEALTHZ_URL" ] || return 0
  if update_is_running; then note "an update is running: the site is not asked"; return 0; fi
  local code body
  body="$(mktemp)"
  code="$(curl -s -o "$body" -w '%{http_code}' --max-time 25 "$MONITOR_HEALTHZ_URL" 2>/dev/null || printf '000')"
  if [ "$code" = 200 ] && grep -q '"ok"' "$body"; then
    report healthz ok "HTTP 200 ok"
  else
    report healthz CRIT "HTTP $code. 503 = database (RECOVERY.md Scenario B); 000 or 5xx = tunnel or web (RECOVERY.md, Cloudflare tunnel recovery)."
  fi
  rm -f -- "$body"
}

check_database() {
  # As the db container's own healthcheck: name the role and the database. Without
  # them pg_isready connects as the caller (root), which PostgreSQL logs as
  # «FATAL: role "root" does not exist» every 15 minutes while still answering
  # "accepting connections" (first-night verification 26.11.2026, N3).
  if docker exec "$(container_name db)" pg_isready -q -U juristid -d juristid >/dev/null 2>&1; then
    report db ok "pg_isready"
  else
    report db CRIT "pg_isready failed in $(container_name db)."
  fi
}

#: The mark the «Uus teema» reader leaves each time round its loop
#: (app/documents/extraction/heartbeat.py). Docker's own probe asks for it every six
#: hours only, because that probe starts Django; this reads the file's time and starts
#: nothing. One file may take minutes, never fifteen. No mark says nothing here: the
#: container has just started, or `containers` tells that it is down.
INTAKE_MARK=/tmp/juristid-intake-reader.heartbeat
INTAKE_MARK_MAX_SECONDS=900
check_intake_reader() {
  local times left now
  if update_is_running; then return 0; fi
  # shellcheck disable=SC2016 # $1 is the container's shell's
  times="$(docker exec "$(container_name intake-reader)" sh -c 'stat -c %Y "$1" && date +%s' sh "$INTAKE_MARK" 2>/dev/null || true)"
  [[ "$times" =~ ^([0-9]+)[[:space:]]+([0-9]+)[[:space:]]*$ ]] || return 0
  left="${BASH_REMATCH[1]}" now="${BASH_REMATCH[2]}"
  if [ $((now - left)) -ge "$INTAKE_MARK_MAX_SECONDS" ]; then
    report intake_reader WARN "the reader of files chosen on «Uus teema» has stood still for $(((now - left) / 60)) minutes. See deploy/unraid-main/README.md, Everyday operations (the stack's ps and logs)."
  else
    report intake_reader ok "the reader of files chosen on «Uus teema» is working"
  fi
}

#: The three helpers inside `worker` (app/core/worker_processes.py, docs/adr/0284). Docker
#: sees one container, so a helper that keeps ending would be said by nobody: their parent
#: starts it again and the container stays up. It leaves one line per helper, «<state>
#: <failures in a row>»; this reads them and starts nothing. Whether the work itself is done
#: is `check_worker`'s question, asked by the container's own healthcheck. No line says
#: nothing here: the container has just started, or `containers` tells that it is down.
WORKER_STATE=/tmp/juristid-worker
WORKER_FAILING_AFTER=3
check_worker() {
  local lines helper state failures down=""
  if update_is_running; then return 0; fi
  # shellcheck disable=SC2016 # $1 is the container's shell's
  lines="$(docker exec "$(container_name worker)" sh -c 'cd "$1" && for f in *; do echo "$f $(cat "$f")"; done' sh "$WORKER_STATE" 2>/dev/null </dev/null || true)"
  [ -n "$lines" ] || return 0
  while read -r helper state failures; do
    [[ "$failures" =~ ^[0-9]+$ ]] || continue
    [ "$failures" -lt "$WORKER_FAILING_AFTER" ] || down="$down $helper($state, $failures failed starts)"
  done <<<"$lines"
  if [ -n "$down" ]; then
    report worker CRIT "a helper in the worker container does not stay up:$down. The others go on. See deploy/unraid-main/README.md, Everyday operations."
  else
    report worker ok "the helpers in the worker container stay up"
  fi
}

check_space() {
  local tree free worst="" severity=ok
  for tree in "$MONITOR_DATA_ROOT" "$MONITOR_BACKUP_ROOT"; do
    [ -d "$tree" ] || continue
    free="$(free_gib_at "$tree")"
    if [ "$free" -lt "$MONITOR_FREE_GIB_CRIT" ]; then
      severity=CRIT; worst="$worst $tree=${free}GiB"
    elif [ "$free" -lt "$MONITOR_FREE_GIB_WARN" ] && [ "$severity" != CRIT ]; then
      severity=WARN; worst="$worst $tree=${free}GiB"
    fi
  done
  if [ "$severity" = ok ]; then
    report space ok "free space above ${MONITOR_FREE_GIB_WARN} GiB on the data and backup roots"
  else
    report space "$severity" "free space low:$worst (warn ${MONITOR_FREE_GIB_WARN}, critical ${MONITOR_FREE_GIB_CRIT}). The deploy preflight refuses below 2 GiB."
  fi
}

#: The application containers whose logs are kept. The parsers' lines are
#: metadata only (`parser child mime=… seconds=… peak_rss_mb=…`, PARSER-ISOLATION.md).
APP_LOG_SERVICES="web intake-reader worker mcp mcp-writer intake-parser batch-parser file-scanner"

#: Append each application container's log since the last collection to
#: `<service>-<UTC day>.log` under MONITOR_APP_LOG_DIR, with Docker's own
#: timestamps, and drop files older than MONITOR_APP_LOG_DAYS. A container's
#: log dies with the container at every release; collected every 15 minutes
#: (and by a release before it recreates them, `--tier logs`), the history
#: survives (quality audit QA26-OPS-04). Nothing leaves the host.
collect_logs() {
  local service name since_file since until day
  [ "$DRY_RUN" = 1 ] && { note "DRY-RUN collect logs into $MONITOR_APP_LOG_DIR"; return 0; }
  mkdir -p "$MONITOR_APP_LOG_DIR" && chmod 0700 "$MONITOR_APP_LOG_DIR" 2>/dev/null || true
  until="$(date -u +%FT%T.%NZ)"
  day="$(date -u +%Y%m%d)"
  for service in $APP_LOG_SERVICES; do
    name="$(container_name "$service")"
    docker inspect -f '{{.State.Status}}' "$name" >/dev/null 2>&1 || continue
    since_file="$STATE_DIR/logs-since-$service"
    since="$(cat "$since_file" 2>/dev/null || printf '1h')"
    if docker logs --timestamps --since "$since" --until "$until" "$name" >>"$MONITOR_APP_LOG_DIR/$service-$day.log" 2>&1; then
      printf '%s\n' "$until" > "$since_file"
    fi
    chmod 0600 "$MONITOR_APP_LOG_DIR/$service-$day.log" 2>/dev/null || true
  done
  find "$MONITOR_APP_LOG_DIR" -maxdepth 1 -type f -name '*.log' -mtime +"$MONITOR_APP_LOG_DAYS" -delete 2>/dev/null || true
}

heartbeat() {
  [ -n "$MONITOR_HEARTBEAT_URL" ] || return 0
  [ "$DRY_RUN" = 1 ] && { note "DRY-RUN heartbeat ping"; return 0; }
  curl -fsS -m 10 -o /dev/null "$MONITOR_HEARTBEAT_URL" >/dev/null 2>&1 || note "WARNING: heartbeat ping failed"
}

# -- daily ---------------------------------------------------------------------

check_backup_age() {
  local output status
  output="$(bash "$SCRIPT_DIR/juristid-check-backup-age.sh" --backup-root "$MONITOR_BACKUP_ROOT" --max-age-hours "$MONITOR_RPO_HOURS" 2>&1)" && status=0 || status=$?
  case "$status" in
    0) report backup_age ok "$(printf '%s\n' "$output" | grep '^OK:' | head -n 1)" ;;
    3) report backup_age WARN "$(printf '%s\n' "$output" | grep '^CRITICAL:' | head -n 1) RECOVERY.md, Has a backup been taken lately?" ;;
    2) report backup_age CRIT "$(printf '%s\n' "$output" | grep '^CRITICAL:' | head -n 1)" ;;
    *) report backup_age WARN "the age check could not run (exit $status)." ;;
  esac
}

check_partials() {
  local count
  count="$(find "$MONITOR_BACKUP_ROOT/sets" -maxdepth 1 -mindepth 1 -type d -name '*.partial' 2>/dev/null | wc -l | tr -d ' ')"
  if [ "$count" -gt 0 ]; then
    report partials WARN "$count unfinished backup run(s) under sets/. They are not backups; look at them (RECOVERY.md)."
  else
    report partials ok "no unfinished backup run"
  fi
}

#: The host job's database dump by the name juristid-retention.sh knows, not the small
#: `-globals-` file beside it. Nothing when the folder holds no such name.
DUMP_MIN_BYTES=1024
newest_database_dump() {
  find "$MONITOR_DUMP_DIR" -maxdepth 1 -type f -name 'juristid-main-db-juristid-*.sql.gz' 2>/dev/null | sort | tail -n 1
}

check_dump_age() {
  [ -n "$MONITOR_DUMP_DIR" ] || return 0
  local age newest
  age="$(newest_file_age_hours "$MONITOR_DUMP_DIR")"
  if [ -z "$age" ]; then
    report dump_age WARN "no nightly dump in $MONITOR_DUMP_DIR."
  elif [ "$age" -gt 26 ]; then
    report dump_age WARN "the newest nightly dump is ${age}h old; read the dump job's log on the host."
  elif newest="$(newest_database_dump)" && [ -n "$newest" ] && [ "$(wc -c <"$newest")" -lt "$DUMP_MIN_BYTES" ]; then
    report dump_age WARN "the newest nightly dump ($(basename -- "$newest")) is nearly empty; read the dump job's log on the host."
  else
    report dump_age ok "newest nightly dump ${age}h old"
  fi
}

#: The scheduled sync fires at 21:15 and 22:15 UTC and only the one at Tallinn
#: midnight runs; the other logs NOT_DUE and leaves without «END». The night to
#: judge is the newest log that ran (« run») or failed (« FAIL »); a firing that
#: was not due is not a night (quality audit QA26-ARCH-04: in summer time, and
#: whenever the sync is off, the newest log is always a NOT_DUE one). A sync
#: that is paused or off on purpose is said so, never «did not finish».
check_lovable() {
  [ -n "$MONITOR_SYNC_LOG_DIR" ] || return 0
  local newest latest age first path
  latest="$(find "$MONITOR_SYNC_LOG_DIR" -maxdepth 1 -type f -name '*-scheduled.log' -printf '%T@ %p\n' 2>/dev/null | sort -n | tail -n 1 | cut -d' ' -f2- || true)"
  if [ -z "$latest" ]; then
    report lovable WARN "no scheduled Lovable sync log in $MONITOR_SYNC_LOG_DIR."
    return 0
  fi
  newest=""
  while read -r path; do
    if grep -qE ' run$| FAIL ' "$path"; then newest="$path"; break; fi
  done < <(find "$MONITOR_SYNC_LOG_DIR" -maxdepth 1 -type f -name '*-scheduled.log' -printf '%T@ %p\n' 2>/dev/null | sort -rn | cut -d' ' -f2-)
  if grep -qE 'SKIP paused|NOT_DUE (PAUSED|OFF)' "$latest" && { [ -z "$newest" ] || [ "$latest" -nt "$newest" ]; }; then
    report lovable ok "the scheduled sync is paused or off on purpose ($(grep -oE 'SKIP paused|NOT_DUE [A-Z_]+' "$latest" | head -n 1))."
    return 0
  fi
  if [ -z "$newest" ]; then
    report lovable WARN "no scheduled Lovable sync night has run (only not-due firings in $MONITOR_SYNC_LOG_DIR)."
    return 0
  fi
  age=$(( ( $(date +%s) - $(stat -c %Y "$newest") ) / 3600 ))
  if [ "$age" -gt 26 ]; then
    report lovable WARN "the newest scheduled Lovable sync night is ${age}h old; the cron line may not be running."
    return 0
  fi
  first="$(grep -E ' (FAIL|WARN) ' "$newest" | head -n 1 | cut -c21- || true)"
  if ! grep -q 'END rc=0' "$newest" || [ -n "$first" ]; then
    report lovable WARN "last scheduled night: ${first:-did not finish}. Haldus, Lovable sünkroonimine."
  else
    report lovable ok "last scheduled night finished, rc=0"
  fi
}

#: The nightly cycle (docs/adr/0229 §6). The night judged is the newest one whose
#: cycle should have completed: the Tallinn date of (now − NIGHTLY_COMPLETE_HOURS),
#: so a run at 04:05 UTC (06:05 or 07:05 in Tallinn) judges the night that began
#: at 00:00 that day. NIGHTLY_COMPLETE_HOURS is the application's
#: `app.core.nightly_schedule.CYCLE_COMPLETE_BY` (6 h: the register sweep's
#: finish-by, after the watch, the Riigikogu cycle with its 90-minute limit and
#: every step's 20-minute lock wait; tests/test_nightly_schedule.py holds the
#: two equal). A winter cycle (22:00 UTC) is due complete at 04:00 UTC, a summer
#: one (21:00 UTC) at 03:00 UTC, so the 04:05 UTC look comes after both; it must
#: stay after 04:00 UTC, or in winter it would judge the night before.
#: Never started, refused by a release, started but never completed
#: (interrupted, or still running past its time: overdue), and a completed night with a PARTIAL, FAILED, INTERRUPTED or SKIPPED_UNEXPECTED step
#: are each a WARN naming the night and the steps. A paused cycle is ok on purpose;
#: an authorised --manual recovery of the night stands in for it.
#: JURISTID_MONITOR_NOW (epoch seconds) is a test seam; cron sets none.
NIGHTLY_COMPLETE_HOURS=6

#: How many Lovable topics a night left out with no decision recorded, and how many of
#: them are new («12 3»), from the line the cycle kept (docs/adr/0213 §18); «? 0» when
#: the run could not list them, nothing when none are. Counts only.
left_out_of() {
  sed -nE '/^lovable /{
    s/.*left out: ([0-9]+) undecided, ([0-9]+) new.*/\1 \2/p
    s/.*left out: not known.*/? 0/p
  }' "$1" 2>/dev/null | head -n 1
}

#: Topics newly left out of the synchronisation are told the same night, whatever the
#: night's verdict; the ones already told wait in Haldus and in the weekly report.
check_left_out() {
  [ -n "$MONITOR_NIGHTLY_DIR" ] || return 0
  local now night file undecided new
  now="${JURISTID_MONITOR_NOW:-$(date -u +%s)}"
  read -r night _ _ <<<"$(tallinn_clock "$((now - NIGHTLY_COMPLETE_HOURS * 3600))")"
  file="$MONITOR_NIGHTLY_DIR/state/$night.recovered"
  [ -f "$file" ] || file="$MONITOR_NIGHTLY_DIR/state/$night.completed"
  [ -f "$file" ] || return 0
  read -r undecided new <<<"$(left_out_of "$file")"
  [ -n "$undecided" ] || return 0
  note "night $night: Lovable topics left out without a decision: $undecided, new $new"
  [ "$new" = 0 ] || inform lovable_left_out "night $night: $new new Lovable topics are left out of the synchronisation; without a decision: $undecided. Haldus, Lovable."
}

check_nightly() {
  [ -n "$MONITOR_NIGHTLY_DIR" ] || return 0
  local now night state verdict bad pid steps
  now="${JURISTID_MONITOR_NOW:-$(date -u +%s)}"
  read -r night _ _ <<<"$(tallinn_clock "$((now - NIGHTLY_COMPLETE_HOURS * 3600))")"
  state="$MONITOR_NIGHTLY_DIR/state"
  if [ -e "$MONITOR_NIGHTLY_DIR/PAUSED" ]; then
    report nightly ok "the nightly cycle is paused on purpose ($MONITOR_NIGHTLY_DIR/PAUSED)."
    return 0
  fi
  # ADR 0231: a step whose processes could not be verified gone keeps the cycle's
  # lock until they are; said first, whatever else the night says.
  if [ -f "$state/$night.stuck" ] && ! grep -q '^cleared ' "$state/$night.stuck"; then
    report nightly WARN "night $night: STUCK - a step's processes in the container could not be verified gone ($(head -n 1 "$state/$night.stuck" | cut -c1-120)); the cycle holds its lock. See docs/adr/0231."
    return 0
  fi
  for verdict in "$state/$night.recovered" "$state/$night.completed"; do
    [ -f "$verdict" ] || continue
    if grep -q '^paused ' "$verdict"; then
      report nightly ok "night $night: the cycle was paused on purpose."
      return 0
    fi
    # Each with the reason the cycle recorded: helpers, registers and counts, never a
    # Teema. Lovable's may quote what a server answered, so only `lovable` speaks of it.
    # A step stopped at its execution budget, not started (busy) or not verified gone is
    # named as such (ADR 0231).
    bad="$(awk '$2 ~ /^(PARTIAL|FAILED|INTERRUPTED|SKIPPED_UNEXPECTED)$/ {
      tag = ""
      if ($0 ~ / TIMEOUT:/) tag = " (TIMEOUT)"; else if ($0 ~ / BUSY:/) tag = " (BUSY)"; else if ($0 ~ / STUCK:/) tag = " (STUCK)"
      why = ""
      if ($1 != "lovable") {
        why = $0
        sub(/^[^ ]+ +[^ ]+ +rc=[^ ]+ +[0-9]+s */, "", why)
        sub(/^(TIMEOUT|BUSY|STUCK): */, "", why)
        if (why == $0 || why == "-") why = ""
        if (length(why) > 240) { why = substr(why, 1, 240); sub(/ [^ ]*$/, " …", why) }
        if (why != "") why = ": " why
      }
      printf "%s%s %s%s%s", sep, $1, $2, tag, why; sep = " | "
    }' "$verdict")"
    if [ -n "$bad" ]; then
      report nightly WARN "night $night: $bad. Read $MONITOR_NIGHTLY_DIR/last-cycle.txt and the night's log."
    elif [ "$verdict" = "$state/$night.recovered" ]; then
      report nightly ok "night $night recovered by an authorised manual run."
    else
      report nightly ok "night $night completed; every step succeeded or was skipped on purpose.$(left_out_of "$verdict" | awk '$1 != "0" { printf " Lovable topics left out without a decision: %s.", $1 }')"
    fi
    return 0
  done
  if [ -f "$state/$night.refused" ]; then
    if grep -q '^refused [^ ]* role: ' "$state/$night.refused"; then
      report nightly WARN "night $night: the cycle refused to start: JURISTID_INSTANCE_ROLE is neither live nor test (docs/adr/0271)."
    else
      report nightly WARN "night $night: the cycle refused to start ($(cut -c1-160 "$state/$night.refused")). A release or a restore held the cycle lock at 00:00 Tallinn."
    fi
    return 0
  fi
  if [ -f "$state/$night.started" ]; then
    pid="$(sed -nE 's/.* pid=([0-9]+).*/\1/p' "$state/$night.started")"
    steps="$(awk '{ printf "%s%s %s", sep, $1, $2; sep = ", " } END { if (!NR) printf "none" }' "$state/$night.outcomes" 2>/dev/null || printf 'none')"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      report nightly WARN "night $night: the cycle is still running past ${NIGHTLY_COMPLETE_HOURS}h (overdue); steps so far: $steps."
    else
      report nightly WARN "night $night: the cycle was interrupted (started, never completed); steps recorded: $steps. Recover it by hand (--manual), never by re-running cron."
    fi
    return 0
  fi
  report nightly WARN "night $night: the nightly cycle never started (cron line missing, host down at 00:00 Tallinn, or lock state). See docs/adr/0229."
}

#: The release's own check for its first night, if its kit left one: a script for
#: `manage.py shell` that only reads, in the release's folder, root's alone. Its database
#: session is read-only and it is stopped after ten minutes. Its last line is «CHECKS <passed>
#: of <all> passed»; only those two numbers are sent, the rest stays in the folder.
RELEASE_CHECK_SECONDS=600
RELEASE_CHECK_SAID=""
RELEASE_CHECK_OK=1
run_release_check() {
  local folder="$1" script="$1/first-night-check.py" output="$1/first-night-check.txt" line
  RELEASE_CHECK_SAID="" RELEASE_CHECK_OK=1
  [ -e "$script" ] || return 0
  RELEASE_CHECK_OK=0
  if [ -L "$script" ] || [ ! -f "$script" ] || [ ! -O "$script" ] || [ -n "$(find "$script" -perm /022 2>/dev/null)" ]; then
    RELEASE_CHECK_SAID="the release's own check was not run: its file is not this user's alone"
    return 0
  fi
  if [ "$DRY_RUN" = 1 ]; then
    RELEASE_CHECK_OK=1 RELEASE_CHECK_SAID="the release's own check would run"
    return 0
  fi
  (umask 077 && timeout $((RELEASE_CHECK_SECONDS + 60)) docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on' "$(container_name web)" \
    timeout "$RELEASE_CHECK_SECONDS" python manage.py shell <"$script" >"$output" 2>&1) || true
  line="$(tail -n 1 "$output" 2>/dev/null || true)"
  if [[ "$line" =~ ^CHECKS\ ([0-9]+)\ of\ ([0-9]+)\ passed$ ]]; then
    RELEASE_CHECK_SAID="its own check: ${BASH_REMATCH[1]} of ${BASH_REMATCH[2]} passed"
    if [ "${BASH_REMATCH[1]}" = "${BASH_REMATCH[2]}" ] && [ "${BASH_REMATCH[2]}" != 0 ]; then
      RELEASE_CHECK_OK=1
    else
      RELEASE_CHECK_SAID="$RELEASE_CHECK_SAID, read $output"
    fi
  else
    RELEASE_CHECK_SAID="its own check did not finish, read $output"
  fi
}

#: Once per release, after the first night it served from beginning to end: one message
#: that the night was good, or what was not (ADR 0229, amendment 31.12.2026). A good
#: night is otherwise silent. It runs after the other daily checks and repeats their verdicts.
#: A night that did not complete is `nightly`'s to tell; the next one is then the first.
check_first_night() {
  [ -n "$MONITOR_NIGHTLY_DIR" ] || return 0
  local state="$STATE_DIR/first-night-reported" sha now night verdict started created steps newest message severity=INFO left
  sha="$(docker exec "$(container_name web)" cat /app/GIT_SHA 2>/dev/null </dev/null || true)"
  [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || return 0
  [ "$(cat "$state" 2>/dev/null || true)" != "$sha" ] || return 0
  now="${JURISTID_MONITOR_NOW:-$(date -u +%s)}"
  read -r night _ _ <<<"$(tallinn_clock "$((now - NIGHTLY_COMPLETE_HOURS * 3600))")"
  verdict="$MONITOR_NIGHTLY_DIR/state/$night.completed"
  # A paused cycle leaves this file too, without the steps' summary.
  grep -q '^cycle ' "$verdict" 2>/dev/null || return 0
  started="$(sed -nE 's/^started=([^ ]+) .*/\1/p' "$MONITOR_NIGHTLY_DIR/state/$night.started" 2>/dev/null | head -n 1)"
  created="$(docker inspect -f '{{.Created}}' "$(container_name web)" 2>/dev/null || true)"
  [ -n "$started" ] && started="$(date -u -d "$started" +%s 2>/dev/null)" || return 0
  [ -n "$created" ] && created="$(date -u -d "$created" +%s 2>/dev/null)" || return 0
  if [ "$created" -ge "$started" ]; then
    note "release ${sha:0:12} went live after the night of $night began: its first night is still to come"
    return 0
  fi
  steps="$(awk '$2 ~ /^(PARTIAL|FAILED|INTERRUPTED|SKIPPED_UNEXPECTED)$/ { printf "%s%s %s", sep, $1, $2; sep = ", " }' "$verdict")"
  newest="$(find "$MONITOR_BACKUP_ROOT/sets" -maxdepth 1 -mindepth 1 -type d -name '[0-9]*Z' 2>/dev/null | sort | tail -n 1 || true)"
  if [ -z "$newest" ]; then
    newest="no backup set"
  elif [ -e "$newest/VERIFIED-L2" ]; then
    newest="newest backup $(basename -- "$newest") verified"
  else
    newest="newest backup $(basename -- "$newest") NOT verified"
  fi
  run_release_check "$MONITOR_DATA_ROOT/releases/${sha:0:12}"
  [ "$RELEASE_CHECK_OK" = 1 ] || severity=WARN
  read -r left _ <<<"$(left_out_of "$verdict")"
  case "$left" in "" | 0) left="" ;; "?") left="; Lovable topics left out not known" ;; *) left="; $left Lovable topics left out" ;; esac
  message="release ${sha:0:12}, first night $night: ${steps:-every step fine}$left; $newest; checks still failing: $(open_warnings)${RELEASE_CHECK_SAID:+; $RELEASE_CHECK_SAID}."
  note "$severity first_night: $message"
  if send "$severity" first_night "$message" && [ "$DRY_RUN" != 1 ]; then
    printf '%s\n' "$sha" > "$state"
  fi
}

#: One state per row (`status-<row>`), so a row that turns red is told although another is
#: red already, and each recovers by itself. `status` is the command's own: an answer that
#: is not the whole list with its exit code leaves every row's state as it was, so a short
#: outage neither ends a warning nor makes it a new one.
check_status() {
  local output status rows overall verdict label key file seen=" "
  output="$(juristid_compose exec -T web python manage.py production_status 2>&1)" && status=0 || status=$?
  rows="$(sed -nE 's/^([A-Z].*[^ ]) +(PASS|FAIL)$/\2 \1/p' <<<"$output")"
  overall="$(sed -nE 's/ Overall$//p' <<<"$rows")"
  rows="$(sed -E '/ Overall$/d' <<<"$rows")"
  if [ -z "$rows" ] || { [ "$overall" != PASS ] && [ "$overall" != FAIL ]; } ||
    { [ "$status" = 0 ] && [ "$overall" != PASS ]; } || { [ "$status" != 0 ] && [ "$overall" != FAIL ]; }; then
    report status WARN "production_status could not be read (exit $status). docs/production-readiness.md, section 4."
    return 0
  fi
  report status ok "production_status could be read"
  while read -r -u 3 verdict label; do
    # «Register reading: <names>» is one row whatever it names.
    key="status-$(tr '[:upper:]' '[:lower:]' <<<"${label%%:*}" | tr -cs 'a-z0-9\n' '_' | sed -E 's/_+$//')"
    seen="$seen$key "
    if [ "$verdict" = PASS ]; then
      report "$key" ok "$label passes"
    else
      report "$key" WARN "$label fails in production_status. docs/production-readiness.md, section 4."
    fi
  done 3<<<"$rows"
  # A row the release no longer has: nothing would ever end its warning.
  for file in "$STATE_DIR"/status-*; do
    [ -f "$file" ] || continue
    case "$seen" in *" ${file##*/} "*) continue ;; esac
    note "${file##*/}: no longer in production_status, its state is dropped"
    [ "$DRY_RUN" = 1 ] || rm -f -- "$file"
  done
}

#: The database roles of every ordinary application process (PR #792 review,
#: P3-02; app/core/db_roles.py role_state). Each container is asked about its
#: OWN connection (`database_roles --status` under `docker exec`, so with the
#: service's own environment and process role), web and the two workers alike:
#:
#:   pre-cutover   the bootstrap superuser: the known state the owner tracks
#:                 (juristid.W059) until the roles are split — ok, no alert;
#:   split         exactly juristid_app with exactly its grants — ok;
#:   drift         anything else after the split (another login, a SET ROLE,
#:                 a missing or an extra grant) — CRIT, the first problem named;
#:   mixed         some processes split, some still the superuser (stage 2 left
#:                 half done) — WARN.
#:
#: A container that cannot answer is a WARN (check_containers reports it down).
#: Names, counts and the problem text only (roles and tables, never a value).
check_db_roles() {
  local service output status state states="" drift="" unread=""
  for service in web intake-reader worker; do
    output="$(docker exec "$(container_name "$service")" python manage.py database_roles --status 2>&1 </dev/null)" && status=0 || status=$?
    state="$(printf '%s\n' "$output" | sed -n 's/^STATE \([a-z-]*\) .*/\1/p' | head -n 1)"
    if [ -z "$state" ]; then
      unread="$unread $service"
      continue
    fi
    states="$states $state"
    if [ "$status" != 0 ]; then
      drift="$drift $service: $(printf '%s\n' "$output" | sed -n 's/^PROBLEM //p' | head -n 1 | cut -c1-160);"
    fi
  done
  if [ -n "$drift" ]; then
    report db-roles CRIT "database-role drift:$drift deploy/unraid-main/DATABASE-ROLE-CUTOVER.md"
  elif [ -n "$unread" ]; then
    report db-roles WARN "database roles could not be read in:$unread"
  elif [[ " $states " == *" split "* && " $states " == *" pre-cutover "* ]]; then
    report db-roles WARN "database roles are mixed: some processes are juristid_app, some still the superuser (stage 2 incomplete)"
  elif [[ " $states " == *" split "* ]]; then
    report db-roles ok "every application process is exactly juristid_app with exactly its grants"
  else
    report db-roles ok "pre-cutover: the application connects as the bootstrap superuser (known, owner-tracked W059)"
  fi
}

#: Error lines of one service in the last 24 hours: from the kept logs
#: (`collect_logs`; they survive a release), or — before the first collection —
#: from the container's own log, which starts at its last recreate.
errors_in_24h() {
  local service="$1" cutoff files
  files="$(find "$MONITOR_APP_LOG_DIR" -maxdepth 1 -type f -name "$service-*.log" -mtime -2 2>/dev/null | sort || true)"
  if [ -n "$files" ]; then
    cutoff="$(date -u -d '-24 hours' +%FT%T)"
    # shellcheck disable=SC2086 # the file names are ours, without spaces
    awk -v cutoff="$cutoff" -v listed="$([ "$service" = web ] && printf '%s' "$FAILURES_LISTED" || true)" '
      $1 < cutoff { next }
      # An application line («<time> <date> <time> LEVEL logger message») starts a new record;
      # a traceback belongs to the record above it.
      $4 ~ /^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$/ {
        known = listed != "" && $4 == "ERROR" && ($5 " " $6 " " $7 " " $8) ~ listed
        if (listed != "" && $5 == "app.core.failures") lost = 1
      }
      $0 ~ / (ERROR|CRITICAL) / || $2 == "Traceback" { all++; if (!known) n++ }
      # The list itself could not store something: then every line counts.
      END { print (lost ? all : n) + 0 }' $files
    return 0
  fi
  docker logs --since 24h "$(container_name "$service")" 2>&1 | grep -cE ' (ERROR|CRITICAL) |^Traceback' || true
}

#: The web container's ERROR lines that Haldus → Vead also holds (docs/adr/0279): the
#: errors no view caught and the failed presses. `check_new_errors` tells about those when
#: they are new, back or frequent, so `check_errors` leaves them out and one failure is one message. Set only
#: when the list could be read in this run; otherwise every line counts as before.
FAILURES_LISTED=""
FAILURES_LISTED_LOGGERS='^(django[.]request Internal Server Error:|app[.](register_watch[.]ai_call|ai_helpers[.](runner|outcomes|past_positions)|stats_chat[.]tools|mcp_writes[.]approval_views) )'

#: Once a day, at most one INFO: the kinds of failure met for the first time, and the known
#: ones that came back after a week or happened often. The application remembers what it
#: told (`--mark`); the state file only says that this has run before.
check_new_errors() {
  local state="$STATE_DIR/new-errors-asked" mark="--mark" output new again message=""
  [ "$DRY_RUN" = 1 ] && mark=""
  # shellcheck disable=SC2086 # no word at all on a dry run
  if ! output="$(juristid_compose exec -T web python manage.py failure_report $mark 2>/dev/null)"; then
    note "WARNING: the failure list could not be read; every error line is counted"
    return 0
  fi
  failures_said() { printf '%s\n' "$output" | sed -n "s/^$1=//p" | tail -n 1 | tr -d '\000-\037'; }
  new="$(failures_said new)"
  again="$(failures_said again)"
  case "$new:$again" in
    :* | *: | *[!0-9:]*)
      note "WARNING: the failure list gave no answer; every error line is counted"
      return 0 ;;
  esac
  # Not on the first run: the day's log is then older than the list.
  [ ! -s "$state" ] || FAILURES_LISTED="$FAILURES_LISTED_LOGGERS"
  [ "$new" = 0 ] || message="new kinds of error in the app: $new. $(failures_said new_text). "
  [ "$again" = 0 ] || message="${message}back or frequent: $again. $(failures_said again_text). "
  if [ -n "$message" ]; then
    inform new_errors "${message}Haldus → Vead."
  else
    note "ok new_errors: no new, returning or frequent kind of error in the app"
  fi
  [ "$DRY_RUN" = 1 ] || date -u +%FT%TZ > "$state"
}

check_errors() {
  local service count summary="" worst=0
  for service in $APP_LOG_SERVICES; do
    count="$(errors_in_24h "$service")"
    count="${count:-0}"
    summary="$summary $service=$count"
    [ "$count" -gt "$worst" ] && worst="$count"
  done
  if [ "$worst" -gt "$MONITOR_ERRORS_WARN" ]; then
    report errors WARN "log error lines in the last 24h:$summary (limit $MONITOR_ERRORS_WARN). Counts only; read $MONITOR_APP_LOG_DIR on the host."
  else
    report errors ok "log error lines in the last 24h:$summary"
  fi
}

check_auth() {
  local output status line gate_failed=0 locked_out=0 step_up_failed=0 refresh_reuse=0 suspended=0 emergency=0 commit_refused=0 problems=""
  output="$(juristid_compose exec -T web python manage.py audit_failures --since 24h --format monitor 2>&1)" && status=0 || status=$?
  if [ "$status" != 0 ]; then
    report auth WARN "audit_failures could not run (exit $status)."
    return 0
  fi
  while IFS='=' read -r key value; do
    case "$key" in
      gate_failed) gate_failed="$value" ;;
      gate_locked_out) locked_out="$value" ;;
      admin_step_up_failed) step_up_failed="$value" ;;
      mcp_refresh_reuse) refresh_reuse="$value" ;;
      mcp_suspended) suspended="$value" ;;
      emergency_disabled) emergency="$value" ;;
      write_commit_refused) commit_refused="$value" ;;
    esac
  done <<<"$output"
  [ "$gate_failed" -ge "$MONITOR_GATE_FAIL_WARN" ] && problems="$problems gate failures $gate_failed;"
  [ "$locked_out" -ge "$MONITOR_LOCKED_OUT_WARN" ] && problems="$problems gate lockouts $locked_out;"
  [ "$step_up_failed" -ge "$MONITOR_STEP_UP_FAIL_WARN" ] && problems="$problems administrator step-up failures $step_up_failed;"
  [ "$refresh_reuse" -gt 0 ] && problems="$problems MCP refresh-token reuse $refresh_reuse;"
  [ "$suspended" -gt 0 ] && problems="$problems MCP grants suspended $suspended;"
  [ "$emergency" -gt 0 ] && problems="$problems emergency account disablements $emergency;"
  [ "$commit_refused" -gt 0 ] && problems="$problems write commits refused $commit_refused;"
  if [ -n "$problems" ]; then
    report auth WARN "last 24h:$problems docs/incident-response.md scenarios 1 and 5."
  else
    report auth ok "last 24h: gate failures $gate_failed, lockouts $locked_out, step-up failures $step_up_failed"
  fi
}

check_appdata_backup() {
  [ -n "$MONITOR_APPDATA_BACKUP_DIR" ] || return 0
  local newest
  newest="$(find "$MONITOR_APPDATA_BACKUP_DIR" -maxdepth 1 -mindepth 1 -type d -name 'ab_*' 2>/dev/null | sort | tail -n 1 || true)"
  [ -n "$newest" ] || return 0
  case "$newest" in
    *-failed) report appdata_backup WARN "the last Appdata Backup run is flagged failed ($(basename -- "$newest")); its retention cleanup did not run." ;;
    *) report appdata_backup ok "last Appdata Backup run $(basename -- "$newest")" ;;
  esac
}

# -- weekly --------------------------------------------------------------------

check_evidence() {
  local output status
  output="$(juristid_compose exec -T web python manage.py check_evidence_integrity 2>&1)" && status=0 || status=$?
  if [ "$status" = 0 ]; then
    report evidence ok "check_evidence_integrity passes"
  else
    report evidence WARN "check_evidence_integrity exit $status: $(printf '%s\n' "$output" | tail -n 1 | cut -c1-200). RECOVERY.md Scenario C."
  fi
}

check_newest_set() {
  local newest status
  newest="$(find "$MONITOR_BACKUP_ROOT/sets" -maxdepth 1 -mindepth 1 -type d -name '[0-9]*Z' 2>/dev/null | sort | tail -n 1 || true)"
  [ -n "$newest" ] || { report verify_newest WARN "no backup set to verify."; return 0; }
  if bash "$SCRIPT_DIR/juristid-verify-backup.sh" --project "$MONITOR_PROJECT" --compose-file "$MONITOR_COMPOSE_FILE" --set "$newest" --backup-root "$MONITOR_BACKUP_ROOT" --level 2 >/dev/null 2>&1; then
    report verify_newest ok "newest set $(basename -- "$newest") passes level 2"
  else
    status=$?
    report verify_newest WARN "newest set $(basename -- "$newest") fails level-2 verification (exit $status)."
  fi
}

#: The update watch (docs/adr/0242) is a scheduled GitHub workflow; its verdict
#: is the title of the one open issue labelled `update-watch`:
#: «Update watch: N security, M updates (YYYY-MM-DD)». The host only reads that
#: public issue (a GET to api.github.com; nothing about the host is sent).
#: Daily since 12.12.2026, so 3 days without a run is already a stopped watch.
UPDATE_WATCH_STALE_DAYS=3
UPDATE_WATCH_BODY=""

#: Fetch the open issue once into a temporary file (`UPDATE_WATCH_BODY`); empty
#: when GitHub did not answer 200. Call it directly, not in `$(…)`.
update_watch_fetch() {
  local code
  UPDATE_WATCH_BODY="$(mktemp)"
  code="$(curl -s -o "$UPDATE_WATCH_BODY" -w '%{http_code}' --max-time 20 -H 'Accept: application/vnd.github+json' "$MONITOR_UPDATE_WATCH_URL" 2>/dev/null || printf '000')"
  [ "$code" = 200 ] || : > "$UPDATE_WATCH_BODY"
}

update_watch_done() {
  [ -z "$UPDATE_WATCH_BODY" ] || rm -f -- "$UPDATE_WATCH_BODY"
  UPDATE_WATCH_BODY=""
}

#: «N M YYYY-MM-DD», or nothing when the issue cannot be read.
update_watch_reading() {
  local title
  # The issue's own title is the first "title" in the list (a milestone's
  # comes later); the shape check below refuses anything else.
  title="$(grep -m 1 -oE '"title": *"[^"]*"' "$UPDATE_WATCH_BODY" 2>/dev/null | sed -E 's/^"title": *"(.*)"$/\1/' || true)"
  printf '%s' "${title:-}" | sed -nE 's/^Update watch: ([0-9]+) security, ([0-9]+) updates? \(([0-9]{4}-[0-9]{2}-[0-9]{2})\)$/\1 \2 \3/p'
}

#: The findings' fingerprint and their one-line summary (names and versions,
#: written by tools/update_watch.py inside HTML comments of the body); empty
#: when the issue predates them.
update_watch_fingerprint() {
  grep -m 1 -oE 'update-watch-fingerprint: [0-9a-f]*' "$UPDATE_WATCH_BODY" 2>/dev/null | sed -E 's/^update-watch-fingerprint: //' || true
}

update_watch_summary() {
  grep -m 1 -oE 'update-watch-summary: ([^-]|-[^-]|--[^>])* -->' "$UPDATE_WATCH_BODY" 2>/dev/null \
    | sed -E 's/^update-watch-summary: (.*) -->$/\1/' | tr -cd '\040-\176' | cut -c 1-600 || true
}

#: Daily: an advisory, a stale watch or an unreadable one is a WARN, once per
#: transition like every other check. Plain updates are not a failure, but
#: since 12.12.2026 a change in them is news: one INFO `update_watch_new` names
#: what is newly available, once per change of the findings (the owner had
#: heard nothing: the counts alone sat in one clause of the weekly digest).
check_updates() {
  [ -n "$MONITOR_UPDATE_WATCH_URL" ] || return 0
  local reading security updates day now age
  update_watch_fetch
  hand_over_update_watch
  reading="$(update_watch_reading)"
  if [ -z "$reading" ]; then
    update_watch_done
    report updates WARN "the update watch could not be read (no open update-watch issue, GitHub unreachable, or an unexpected title)."
    return 0
  fi
  read -r security updates day <<<"$reading"
  now="${JURISTID_MONITOR_NOW:-$(date -u +%s)}"
  age=$(( (now - $(date -u -d "$day" +%s)) / 86400 ))
  announce_updates "$security" "$updates" "$day"
  update_watch_done
  assess_updates
  if [ "$security" -gt 0 ]; then
    report updates WARN "the update watch of $day lists $security security advisories and $updates updates. GitHub issue «update-watch»; docs/adr/0242."
  elif [ "$age" -gt "$UPDATE_WATCH_STALE_DAYS" ]; then
    report updates WARN "the update watch last ran $day (${age} days ago); its daily workflow has stopped. GitHub Actions → Update watch."
  else
    report updates ok "update watch $day: no advisory, $updates updates available."
  fi
}

#: Haldus → Tarkvara versioonid (docs/adr/0256) shows what the monitor read: the
#: fetched issue (empty when GitHub did not answer) goes to the web container on
#: standard input, with the host's versions. The application fetches nothing
#: itself. A hand-over that fails is noted here and shows on that page as an old
#: reading; it is not an alert of its own.
hand_over_update_watch() {
  [ "$DRY_RUN" = 1 ] && { note "DRY-RUN hand the update watch to $(container_name web)"; return 0; }
  local unraid docker_version
  unraid="$(sed -nE 's/^version="?([^"]*)"?$/\1/p' /etc/unraid-version 2>/dev/null || true)"
  docker_version="$(docker version --format '{{.Server.Version}}' 2>/dev/null || true)"
  if ! timeout 60 docker exec -i "$(container_name web)" python manage.py record_update_watch \
      --unraid "${unraid:-}" --docker "${docker_version:-}" <"$UPDATE_WATCH_BODY" >/dev/null 2>&1; then
    note "WARNING: the update watch could not be handed to $(container_name web)"
  fi
}

#: The optional model assessment (docs/adr/0256 amendment). Runs only with
#: MONITOR_AI_ENV_FILE set (the environment file that holds the model's key,
#: today config/register-watch.env); the command itself does nothing while the
#: Haldus switch is off or nothing new is to be judged. A new assessment is sent
#: as one INFO `update_assessment`: which updates to take now and next.
assess_updates() {
  [ -n "$MONITOR_AI_ENV_FILE" ] || return 0
  if [ "$DRY_RUN" = 1 ]; then
    note "DRY-RUN assess the waiting updates in $(container_name web)"
    return 0
  fi
  local output line
  output="$(timeout 300 docker exec --env-file "$MONITOR_AI_ENV_FILE" "$(container_name web)" \
    python manage.py assess_software_updates 2>/dev/null </dev/null || true)"
  # No such line is an answer too (below), not the end of this run.
  line="$(printf '%s\n' "$output" | grep -E '^ASSESSMENT: ' | tail -n 1 | tr -cd '\040-\176' | cut -c 1-500 || true)"
  case "$line" in
    "ASSESSMENT: done: "*)
      inform update_assessment "Claude's view of the waiting updates: ${line#ASSESSMENT: done: }. Advice only; Haldus → Tarkvara versioonid has the reasons." ;;
    "ASSESSMENT: failed: "*) note "WARNING: the update assessment failed: ${line#ASSESSMENT: failed: }" ;;
    "") note "WARNING: the update assessment gave no answer line" ;;
  esac
}

#: Once per change of the findings: what is available now, by name.
announce_updates() {
  local security="$1" updates="$2" day="$3" fingerprint seen state summary
  fingerprint="$(update_watch_fingerprint)"
  state="$STATE_DIR/update-watch-announced"
  seen="$(cat "$state" 2>/dev/null || true)"
  [ "$fingerprint" != "$seen" ] || return 0
  if [ -n "$fingerprint" ] && [ $((security + updates)) -gt 0 ]; then
    summary="$(update_watch_summary)"
    inform update_watch_new "the update watch of $day: $security security, $updates updates: ${summary:-see the issue}. GitHub issue «update-watch». Nothing is updated by itself."
  fi
  [ "$DRY_RUN" = 1 ] || printf '%s\n' "$fingerprint" > "$state"
}

#: The week's nightly jobs in one phrase: how many nights completed clean, and the
#: others by night and verdict, a problem with the steps that had it (the daily
#: check already warned about each one). It says «nightly jobs», because the backup
#: is not one of them: «nights 2/7 clean» next to the backup's age was read as
#: failed backups (28.12.2026).
nightly_week() {
  [ -n "$MONITOR_NIGHTLY_DIR" ] || return 0
  local now i night state clean=0 others="" verdict file steps left
  now="${JURISTID_MONITOR_NOW:-$(date -u +%s)}"
  state="$MONITOR_NIGHTLY_DIR/state"
  for i in 0 1 2 3 4 5 6; do
    read -r night _ _ <<<"$(tallinn_clock "$((now - NIGHTLY_COMPLETE_HOURS * 3600 - i * 86400))")"
    verdict=""
    if [ -f "$state/$night.recovered" ] || [ -f "$state/$night.completed" ]; then
      file="$state/$night.recovered"
      [ -f "$file" ] || file="$state/$night.completed"
      steps="$(awk '$2 ~ /^(PARTIAL|FAILED|INTERRUPTED|SKIPPED_UNEXPECTED)$/ { printf "%s%s", sep, $1; sep = " + " }' "$file")"
      if [ -n "$steps" ]; then
        verdict="problem ($steps)"
      elif [ -f "$state/$night.recovered" ]; then
        verdict="recovered"
      fi
      # Not clean while topics are left out and nobody has decided on them.
      read -r left _ <<<"$(left_out_of "$file")"
      case "$left" in
        "" | 0) ;;
        "?") verdict="${verdict:+$verdict, }Lovable topics left out not known" ;;
        *) verdict="${verdict:+$verdict, }$left Lovable topics left out" ;;
      esac
    elif [ -f "$state/$night.refused" ]; then
      verdict="refused"
    elif [ -f "$state/$night.started" ]; then
      verdict="unfinished"
    else
      verdict="never started"
    fi
    if [ -z "$verdict" ]; then
      clean=$((clean + 1))
    else
      others="$others, ${night#*-} $verdict"
    fi
  done
  printf 'nightly jobs (not the backup) %s/7 nights clean%s' "$clean" "$others"
}

#: The checks whose last verdict is still WARN or CRIT (their state files).
open_warnings() {
  local file key list=""
  for file in "$STATE_DIR"/*; do
    [ -f "$file" ] || continue
    key="$(basename -- "$file")"
    case "$(head -n 1 "$file" 2>/dev/null)" in
      WARN | CRIT) list="$list${list:+, }$key $(head -n 1 "$file")" ;;
    esac
  done
  printf '%s' "${list:-none}"
}

#: Installed host versions, for comparison with Unraid's own update notice.
host_versions() {
  local unraid docker_version
  unraid="$(sed -nE 's/^version="?([^"]*)"?$/\1/p' /etc/unraid-version 2>/dev/null || true)"
  docker_version="$(docker version --format '{{.Server.Version}}' 2>/dev/null || true)"
  printf 'Unraid %s, Docker %s' "${unraid:-?}" "${docker_version:-?}"
}

#: The weekly report: one INFO message, counts and ages only (docs/alerts.md).
digest() {
  local sets evidence pool newest taken newest_age="none" nights updates reading security count day summary
  sets="$(find "$MONITOR_BACKUP_ROOT/sets" -maxdepth 1 -mindepth 1 -type d -name '[0-9]*Z' 2>/dev/null | wc -l | tr -d ' ')"
  newest="$(find "$MONITOR_BACKUP_ROOT/sets" -maxdepth 1 -mindepth 1 -type d -name '[0-9]*Z' 2>/dev/null | sort | tail -n 1 || true)"
  # The set's name is the UTC time it was taken (20261203T053615Z).
  if [ -n "$newest" ]; then
    taken="$(basename -- "$newest" | sed -E 's/^([0-9]{4})([0-9]{2})([0-9]{2})T([0-9]{2})([0-9]{2})([0-9]{2})Z$/\1-\2-\3T\4:\5:\6Z/')"
    taken="$(date -u -d "$taken" +%s 2>/dev/null || stat -c %Y "$newest")"
    newest_age="$(( ($(date +%s) - taken) / 3600 ))h old"
  fi
  evidence="$(du -sh "$MONITOR_DATA_ROOT/evidence" 2>/dev/null | cut -f1 || printf '?')"
  pool="$(du -sh "$MONITOR_BACKUP_ROOT" 2>/dev/null | cut -f1 || printf '?')"
  nights="$(nightly_week)"
  updates="not configured"
  if [ -n "$MONITOR_UPDATE_WATCH_URL" ]; then
    update_watch_fetch
    reading="$(update_watch_reading)"
    if [ -n "$reading" ]; then
      read -r security count day <<<"$reading"
      updates="$security security, $count available ($day)"
      # The reminder: what is still waiting, by name, every week.
      summary="$(update_watch_summary)"
      [ -z "$summary" ] || [ "$((security + count))" = 0 ] || updates="$updates: $summary"
    else
      updates="unreadable"
    fi
    update_watch_done
  fi
  inform digest "weekly: ${nights:+$nights; }newest backup set $newest_age, $sets backup sets, backup root $pool, evidence $evidence, free $(free_gib_at "$MONITOR_DATA_ROOT") GiB; still failing: $(open_warnings); updates: $updates; host $(host_versions)."
}

# -- run -----------------------------------------------------------------------

note "Juristid monitor, tier $TIER, $(date -u +%FT%TZ)"
case "$TIER" in
  fast)
    check_instance_role
    check_containers
    check_healthz
    check_database
    check_intake_reader
    check_worker
    check_space
    collect_logs
    heartbeat
    ;;
  logs)
    # A release runs this before it recreates the containers (QA26-OPS-04).
    collect_logs
    ;;
  daily)
    check_instance_role
    check_scanner_watched
    check_backup_age
    check_partials
    check_dump_age
    check_lovable
    check_nightly
    check_left_out
    check_status
    check_db_roles
    check_new_errors
    check_errors
    check_auth
    check_appdata_backup
    check_updates
    check_first_night
    ;;
  weekly)
    check_evidence
    check_newest_set
    digest
    ;;
esac
# Every finished run leaves its time: the host watchdog reads `last-run-fast`
# and alerts when the monitor itself has stopped (quality audit QA26-OPS-05).
[ "$DRY_RUN" = 1 ] || date -u +%FT%TZ > "$STATE_DIR/last-run-$TIER"
rm -f -- "$STATE_DIR/monitor-cannot-run"
exit 0
