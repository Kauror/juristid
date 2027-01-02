#!/usr/bin/env bash
# Shared guards for the deployment and recovery scripts.
#
# Sourced, never run. Everything here is about one class of accident: a correct
# command aimed at the wrong stack. This host runs several
# unrelated services (and ran `juristid-test`, with invented data, until
# 2026-12-23), and a Compose command that relies on the
# current directory to find its project will happily operate on whichever one it
# discovers.
#
# So every script here takes the project and the Compose file explicitly, and
# refuses any project it does not recognise. `juristid-test` is named and
# refused rather than merely unmatched, because that is the one somebody
# actually types by mistake.

# The two projects these scripts may operate on, and nothing else.
readonly JURISTID_PRODUCTION_PROJECT="juristid-main"
readonly JURISTID_REHEARSAL_PROJECT="juristid-recovery-rehearsal"

# Declared here, set by whichever script sourced this. Every Compose invocation
# below reads them, so naming them in one place is what makes "the project and
# the file are never implicit" a property of the library rather than a habit of
# four separate scripts.
JURISTID_PROJECT="${JURISTID_PROJECT:-}"
JURISTID_COMPOSE_FILE="${JURISTID_COMPOSE_FILE:-}"

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

# The host lock: one directory, `mkdir` as the atomic test-and-take, an `owner`
# file naming who holds it. `juristid-lovable-sync.sh` takes it so a release
# cannot start under a run; the backup and the restore take it too (security
# review 2026-10-29, E-04), because a `pg_dump` beside a release's `migrate`
# waits on its locks, and a dump beside a `pg_restore --single-transaction`
# records the empty pre-restore database as that minute's backup. Overridable
# for a test harness, never for a deployment.
JURISTID_HOST_LOCK="${JURISTID_HOST_LOCK:-/tmp/juristid-host-lock}"

#: A lock may be taken over only when its holder was a backup, the retention
#: that follows it (docs/adr/0267), a Lovable sync, a data export (docs/adr/0268) or the
#: clean-up of old release archives, that process is gone, and the lock is older than
#: JURISTID_STALE_LOCK_MINUTES (quality audit QA26-ARCH-05: a killed holder
#: made every later backup and sync skip until a person removed it). A
#: release's or a restore's lock is never taken over: a release STOP leaves
#: it on purpose, for a person to settle.
JURISTID_STALE_LOCK_OWNERS="backup retention lovable-sync data-export juristid-release-artifacts"
JURISTID_STALE_LOCK_MINUTES="${JURISTID_STALE_LOCK_MINUTES:-30}"

host_lock_is_stale() {
  local line owner pid
  line="$(cat "$JURISTID_HOST_LOCK/owner" 2>/dev/null)" || return 1
  owner="$(printf '%s' "$line" | sed -nE 's/^owner=([^ ]+).*/\1/p')"
  pid="$(printf '%s' "$line" | sed -nE 's/.* pid=([0-9]+).*/\1/p')"
  [[ " $JURISTID_STALE_LOCK_OWNERS " == *" $owner "* ]] || return 1
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null && return 1
  [ -n "$(find "$JURISTID_HOST_LOCK" -maxdepth 0 -mmin +"$JURISTID_STALE_LOCK_MINUTES" 2>/dev/null)" ]
}

# The owner file's identity: device, inode, mtime (ns) and size, then its line.
# `find -printf`, not `stat`: a test harness may shadow `stat` on PATH.
host_lock_owner_identity() {
  local file="$1" meta
  meta="$(find "$file" -maxdepth 0 -type f -printf '%D:%i:%T@:%s' 2>/dev/null)" || return 1
  [ -n "$meta" ] || return 1
  printf '%s|%s' "$meta" "$(cat -- "$file" 2>/dev/null)"
}

# claim_stale_host_lock → 0 when the lock was PROVABLY stale and is now this
# caller's: the directory stays where it is, without its owner file — nameless,
# which nobody takes over (never stale) and nobody can `mkdir` — for the caller
# to name itself in it (take_host_lock) or to remove it (the nightly cycle).
# The stale owner line is printed. 1: not stale, nothing touched. 2: the lock
# changed hands between the proof and the claim; the holder's owner file was
# put back and the lock is as its holder left it. 3: as 2, but the owner file
# could not be put back; it is left beside it (printed), never removed.
#
# Owner review of #764 (OPS-07): proving the lock stale and then renaming the
# DIRECTORY is a check-then-act race. A standalone backup or a Lovable sync
# (neither holds the cycle's flock) can, between the last proof and the rename,
# remove the stale lock and take a live one, and the rename then moves that
# live holder's lock away. So the directory is never moved. The one rename here
# is of the owner FILE, to a unique name inside the same directory (rename(2),
# atomic; of two claimants exactly one gets it). The directory never vanishes,
# so no new taker can slip in, and the file moved is compared with the file
# proven stale — device, inode, mtime, size and its line, recorded before and
# after the proof. A different file is put back with link(2), which never
# replaces a name someone wrote meanwhile. A live holder's lock is therefore
# never removed: at worst its owner file is absent for the instant between the
# rename and the link, and a nameless lock reads as held by everyone.
claim_stale_host_lock() {
  local lock="$JURISTID_HOST_LOCK" proof again aside seen
  proof="$(host_lock_owner_identity "$lock/owner")" || return 1
  host_lock_is_stale || return 1
  again="$(host_lock_owner_identity "$lock/owner")" || return 1
  [ "$again" = "$proof" ] || return 1
  aside="$lock/owner.claim.$$.$RANDOM$RANDOM"
  mv -- "$lock/owner" "$aside" 2>/dev/null || return 1
  seen="$(host_lock_owner_identity "$aside")" || seen=""
  if [ -n "$seen" ] && [ "$seen" = "$proof" ]; then
    rm -f -- "$aside"
    printf '%s' "${proof#*|}"
    return 0
  fi
  # Not the lock proven stale: a live holder's. Its owner file goes back.
  if ln -- "$aside" "$lock/owner" 2>/dev/null; then
    rm -f -- "$aside"
    return 2
  fi
  # Its holder released the lock meanwhile (the file went with the directory).
  [ -e "$aside" ] || return 2
  printf '%s' "$aside"
  return 3
}

take_host_lock() {
  local owner="$1" stale rc=0
  if ! mkdir "$JURISTID_HOST_LOCK" 2>/dev/null; then
    stale="$(claim_stale_host_lock)" || rc=$?
    case "$rc" in
      0) note "took over a stale host lock (${stale}; its process is gone)" ;;
      2) note "the host lock changed hands while it was being taken over; left to its holder ($(host_lock_owner))"
         return 1 ;;
      3) note "the host lock changed hands while it was being taken over; its owner file could not be put back and is at $stale — a person must settle it"
         return 1 ;;
      *) return 1 ;;
    esac
  fi
  # A lock without an owner is taken over by nobody, so one that could not be named (a full
  # disk) is not kept.
  if ! printf 'owner=%s pid=%s %s\n' "$owner" "$$" "$(date -u +%FT%TZ)" 2>/dev/null > "$JURISTID_HOST_LOCK/owner"; then
    rm -rf -- "$JURISTID_HOST_LOCK"
    note "the host lock could not be named; it was given back"
    return 1
  fi
}

host_lock_owner() {
  cat "$JURISTID_HOST_LOCK/owner" 2>/dev/null || printf 'unknown'
}

release_host_lock() {
  rm -rf -- "$JURISTID_HOST_LOCK"
}

# update_setting FILE KEY → the value of KEY=value in the updater's settings file, which is read
# and never executed.
update_setting() {
  local line
  line="$(grep -E "^$2=" "$1" | tail -n 1 || true)"
  printf '%s' "${line#"$2="}"
}

# fetch URL FILE BYTES: over HTTPS only, redirects too, and never more than BYTES.
fetch() {
  rm -f -- "$2.part"
  curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --retry 2 \
    --connect-timeout 20 --max-time 3600 --max-filesize "$3" --output "$2.part" "$1" 8>&- || return 1
  [ "$(wc -c <"$2.part")" -le "$3" ] || return 1
  mv -f -- "$2.part" "$2"
}

# host_lock_is_our_updates → 0 when an update (juristid-update.sh, docs/adr/0273) started
# this script and holds the host lock itself, so that its backup runs under one unbroken
# lock instead of a gap in which another job could start. The variable is only the claim;
# the lock's own owner line has to name this script's parent process.
host_lock_is_our_updates() {
  [ "${JURISTID_HOST_LOCK_FROM_UPDATE:-0}" = 1 ] || return 1
  [[ "$(host_lock_owner)" == "owner=update pid=$PPID "* ]]
}

# -- what the updater and the app tell each other (docs/adr/0275) --
#
# `request` holds the id of the request being carried out, from before the start until the app
# has heard how it ended; `answer` holds what it has still to hear. Both are written here
# first, so an answer outlives a power cut and a database that was put back.

# stack_container SERVICE: the running container of that service.
stack_container() {
  docker ps --filter status=running --filter "label=com.docker.compose.project=$JURISTID_PRODUCTION_PROJECT" \
    --filter "label=com.docker.compose.service=$1" --filter label=com.docker.compose.oneoff=False \
    --format '{{.ID}}' | sed -n 1p
}
# app_command ARGS…: `manage.py version_update ARGS` in the running web container, stdin and all.
# Status 3 is the app's own no; any other but 0 means it was not reached.
app_command() {
  local web
  web="$(stack_container web)"
  [ -n "$web" ] || return 1
  timeout --kill-after=10 120 docker exec -i "$web" python manage.py version_update "$@" 7>&- 8>&-
}
# write_answer STATE_DIR STATE [REASON]: for the request at hand, if there is one.
write_answer() {
  [ -s "$1/request" ] || return 0
  printf '%s %s %s %s\n' "$(cat "$1/request")" "$2" "${3:--}" "$(date -u +%FT%TZ)" >"$1/answer.new"
  sync "$1/answer.new" 2>/dev/null || sync
  mv -f -- "$1/answer.new" "$1/answer"
}
# send_answer STATE_DIR: 0 when the app has it, or will never take it.
send_answer() {
  local id state reason at rc=0 also=()
  [ -s "$1/answer" ] || return 0
  read -r id state reason at <"$1/answer"
  [ "$reason" = - ] || also=(--reason "$reason")
  app_command result "$id" "$state" --at "$at" ${also[@]+"${also[@]}"} </dev/null >/dev/null 2>"$1/answer-errors" || rc=$?
  [ "$rc" = 0 ] || [ "$rc" = 3 ] || return 1
  [ "$rc" = 0 ] || note "the app did not take the answer $state: $(tail -n 1 "$1/answer-errors")"
  rm -f -- "$1/answer"
  [ "$state" = WATCHING ] || rm -f -- "$1/request"
}

# The nightly cycle's lock (docs/adr/0229 §5): one file, `flock`, held on file
# descriptor 7 for the whole life of whoever takes it. The nightly cycle holds
# it from its start to its end; a release (the kit's d1/d2) and a restore take
# it before the host lock and hold it to their end, so neither can start while
# the cycle runs — overrunning or not — and the cycle refuses to start under
# them. `flock -n` is the atomic test-and-take: there is no check-then-act.
# Lock order, everywhere: this lock, then the Lovable runner's flock, then the
# host lock, then the backup's own lock, then PostgreSQL advisory locks. The
# nightly backup and the Lovable on-demand processor never take this lock. A
# script started by the holder proves an inherited descriptor with
# `lock_fd_proven` below; it never trusts the owner line or a variable alone.
# Overridable for a test harness, never for a deployment.
JURISTID_CYCLE_LOCK="${JURISTID_CYCLE_LOCK:-/tmp/juristid-nightly-cycle.lock}"

# take_cycle_lock OWNER → 0 taken (held on fd 7 until exit), 1 held by someone
# else (`cycle_lock_owner` names them), 2 flock or the file is unavailable.
take_cycle_lock() {
  local owner="$1"
  command -v flock >/dev/null 2>&1 || return 2
  # `<>` opens without truncating, so a refused taker never wipes the holder's name.
  exec 7<>"$JURISTID_CYCLE_LOCK" || return 2
  if ! flock -n 7; then
    exec 7>&-
    return 1
  fi
  printf 'owner=%s pid=%s %s\n' "$owner" "$$" "$(date -u +%FT%TZ)" >"$JURISTID_CYCLE_LOCK"
}

cycle_lock_owner() {
  head -n 1 "$JURISTID_CYCLE_LOCK" 2>/dev/null || printf 'unknown'
}

# Free right now? Takes and drops the lock at once (fd 6): for a read-only
# preflight, which must not hold it. 0 free, 1 held, 2 cannot tell.
cycle_lock_is_free() {
  command -v flock >/dev/null 2>&1 || return 2
  exec 6<>"$JURISTID_CYCLE_LOCK" || return 2
  if flock -n 6; then
    flock -u 6
    exec 6>&-
    return 0
  fi
  exec 6>&-
  return 1
}

# The inherited-lock contract (docs/adr/0229 §5). A process that holds a flock
# and starts another that must run under it — the nightly cycle starting the
# Lovable sync under the runner's lock, a release kit starting the preflight
# under the cycle lock — keeps the lock, lets the child inherit the descriptor
# and names it in a variable (JURISTID_SYNC_LOCK_FD, JURISTID_CYCLE_LOCK_FD).
# The variable is only a claim; the child accepts the lock as its caller's only
# once `lock_fd_proven FILE FD` has proved it:
#   1. FD is a descriptor number of 3 or more that is open in this process;
#   2. it is open on FILE itself — the same device and inode (`-ef` on
#      /proc/self/fd/FD), so a descriptor on another file, or on a lock file
#      deleted and made again, is refused;
#   3. the lock on FILE is held right now: a fresh descriptor cannot take it
#      (when it can, nobody held the lock, so the caller did not either);
#   4. `flock -n FD` succeeds, which it does only for the open file description
#      that holds the lock — one inherited from the holder, never a second
#      `open` of the same file by the claimant.
# 0 proven; 1 anything else. It never waits and never takes a lock that was
# free (the probe in 3 is dropped at once).
lock_fd_proven() {
  local file="$1" fd="$2" probe
  [[ "$fd" =~ ^[0-9]{1,3}$ ]] || return 1
  [ "$fd" -ge 3 ] || return 1
  [ -e "$file" ] && [ "/proc/self/fd/$fd" -ef "$file" ] || return 1
  command -v flock >/dev/null 2>&1 || return 1
  exec {probe}<>"$file" || return 1
  if flock -n "$probe"; then
    flock -u "$probe"
    exec {probe}>&-
    return 1
  fi
  exec {probe}>&-
  flock -n "$fd"
}

# The Tallinn clock without a Tallinn zone (the host has none): Estonia keeps
# the EU rule — UTC+3 from 01:00 UTC on the last Sunday of March to 01:00 UTC on
# the last Sunday of October, UTC+2 otherwise. `tallinn_clock EPOCH` prints
# «YYYY-MM-DD HH:MM +N». tests/test_nightly_cycle_script.py holds it against the
# zone database.
_DST_YEAR=""
_DST_START=0
_DST_END=0
_dst_bounds() {
  local year=$1 dow
  if [ "$year" = "$_DST_YEAR" ]; then return 0; fi
  dow=$(date -u -d "$year-03-31" +%u)
  _DST_START=$(date -u -d "$year-03-$((31 - dow % 7)) 01:00:00" +%s)
  dow=$(date -u -d "$year-10-31" +%u)
  _DST_END=$(date -u -d "$year-10-$((31 - dow % 7)) 01:00:00" +%s)
  _DST_YEAR=$year
}

tallinn_clock() {
  local t=$1 offset=2
  _dst_bounds "$(date -u -d "@$t" +%Y)"
  if [ "$t" -ge "$_DST_START" ] && [ "$t" -lt "$_DST_END" ]; then offset=3; fi
  echo "$(date -u -d "@$((t + offset * 3600))" '+%F %H:%M') +$offset"
}

note() {
  printf '%s\n' "$*"
}

step() {
  printf '\n== %s\n' "$*"
}

# instance_role ENV_FILE → the JURISTID_INSTANCE_ROLE the application would read from
# that file (docs/adr/0271): lower case, quotes and spaces aside, the last line wins.
# Empty when the file or the line is not there, which is the live instance until every
# deployment names its own; `unreadable` when the file is there and cannot be read.
instance_role() {
  local file="$1" text
  [ -e "$file" ] || return 0
  text="$(cat -- "$file" 2>/dev/null)" || { printf 'unreadable'; return 0; }
  printf '%s\n' "$text" |
    sed -nE 's/^[[:space:]]*(export[[:space:]]+)?JURISTID_INSTANCE_ROLE[[:space:]]*=//p' |
    tail -n 1 | tr -d "\r\"'[:space:]" | tr '[:upper:]' '[:lower:]'
}

# instance_kind ENV_FILE → `live`, `test` or `unknown`. Unknown is every other value: a
# typing mistake, `live # a comment` (Compose drops the comment, `docker run --env-file`
# keeps it) or a file that cannot be read. Three answers, because it goes two ways:
#   what reaches outside runs only when `live`, as app/core/outbound.py `is_closed`;
#   what protects the data (the nightly backup, the monitor) rests only when `test`,
#   so a mistake in the file never switches the live instance's backups off in silence.
# Unknown is always a failure somebody hears about, never a finished night.
instance_kind() {
  case "$(instance_role "$1")" in
    '' | live) printf 'live' ;;
    test) printf 'test' ;;
    *) printf 'unknown' ;;
  esac
}

# test_instance_tunnel_files ENV_FILE DATA_ROOT → the tunnel's folder, when this is a test
# instance and the folder holds anything; otherwise nothing.
#
# The folder is the public site's own: a data root copied from the live server brings it along,
# and a plain `up -d` starts `tunnel`, which would then answer for the live site's address from
# the copy. Only the word `test` asks, so the live instance is never held up by this.
test_instance_tunnel_files() {
  local folder="$2/cloudflared"
  [ "$(instance_kind "$1")" = test ] && [ -d "$folder" ] || return 0
  [ -z "$(find "$folder" -mindepth 1 -print -quit)" ] || printf '%s' "$folder"
}

require_known_project() {
  local project="$1"
  case "$project" in
    "$JURISTID_PRODUCTION_PROJECT" | "$JURISTID_REHEARSAL_PROJECT")
      return 0
      ;;
    juristid-test)
      die "refusing to touch juristid-test. It was the synthetic rehearsal, removed on 2026-12-23, and nothing in this directory has any business operating on a project of that name."
      ;;
    *)
      die "unknown Compose project '$project'. These scripts operate on $JURISTID_PRODUCTION_PROJECT or $JURISTID_REHEARSAL_PROJECT and refuse everything else."
      ;;
  esac
}

require_file() {
  [ -f "$1" ] || die "$2 not found: $1"
}

require_directory() {
  [ -d "$1" ] || die "$2 not found: $1"
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || die "$1 is not installed, and $2"
}

# Every Compose invocation in these scripts goes through here, so the project
# and the file are never implicit and never optional.
juristid_compose() {
  docker compose -p "$JURISTID_PROJECT" -f "$JURISTID_COMPOSE_FILE" "$@"
}

# The deployment sequence, in one place, because it is a safety property rather
# than a convenience.
#
# Two things about it are load-bearing and both were once wrong here:
#
#   1. `migration_plan` runs `run --rm web`, never `exec -T web`. Application
#      source is COPYed into the image and the production stack bind-mounts no
#      source into /app, so `exec` enters the *previously deployed* code. Moving
#      the checkout changes nothing inside a running container, and the old
#      image's migration graph does not contain the new release's migrations —
#      so it can answer "No pending migrations." for a release that carries
#      several. The reassuring answer, at the one moment it must be trustworthy.
#
#   2. The identity variables are exported once, before the first command that
#      resolves the release image, so every later command in that shell resolves
#      the same one. Prefixing individual commands is how `migrate` ends up
#      resolving `juristid-main-web:local` — Compose's fallback tag, the one a
#      hand-built image overwrites — and a schema change made by an unreviewed
#      build is the failure this whole sequence exists to prevent.
#
# And one thing the sequence deliberately does not contain: a build. The
# release image is built off the host by `.github/workflows/release-image.yml`
# for exactly one reviewed commit, carried over as an archive with its SHA-256
# and manifest, checked, and `docker load`ed under `juristid-main-web:<sha12>`
# before this plan is followed (deploy/unraid-main/README.md, "Deploying a
# release"). The host's image operations are `docker load` and `docker compose
# up`, nothing else: its writable Docker storage sits behind a USB parity disk
# and BuildKit has died mid-build on it. So the plan proves the loaded image is
# the target commit, and the replacement says `--no-build` — `compose.yml`
# still carries a `build:` stanza for CI, and the command rather than the
# operator's memory is what keeps this host from using it.
#
# `deployment_readiness` stays `exec`, and that is not an inconsistency: it asks
# about the process now serving, which by then is the new image. The rule is
# that the command is aimed at whichever image the question is about.
#
# AI access (docs/adr/0185) is the one service the plain `up -d --no-build`
# leaves alone: `mcp` is behind a profile, so a running one stayed on the
# previous image, against a migrated schema, unless the operator remembered a
# README line (MCPSEC-13). The fifth argument says what the preflight found:
#
#   running  the plan names `mcp` in its own `up -d --no-build --no-deps mcp`
#            (never recreating `db` or `tunnel`), then asserts that it and `web`
#            both run the release tag;
#   stopped  the plan says to leave it stopped — naming a profiled service
#            starts it, and AI access somebody stopped stays stopped;
#   absent   (the default) nothing: AI access is not set up here.
#
# The seventh argument is the database-role cutover's (deploy/unraid-main/
# DATABASE-ROLE-CUTOVER.md), what `db_role_cutover_state` found:
#
#   single   (the default) today's plan: `run --rm web … migrate`, as the one
#            login `juristid.env` names. Stage 0 of the cutover changes nothing.
#   split    the database is owned by juristid_owner and a complete
#            `juristid-migrate.env` is on the host, so the runtime login can no
#            longer migrate: the plan migrates with `run --rm migrate …` (the
#            migrator login, SET ROLE juristid_owner, refused by
#            migrate-guard.sh without it) and then re-asserts the runtime grants,
#            so a table the release added is reachable by `juristid_app` before
#            `up` starts anything on it.
#   inconsistent:<why>  a STOP line instead of any migration command.
#
# The eighth argument is the state of `file-scanner`, as the sixth is of `mcp-writer`.
#
# Printed, never run. This function emits text; the operator runs it.
deployment_plan() {
  local project="$1" compose_file="$2" repo="$3" target="$4" mcp_state="${5:-absent}"
  local writer_state="${6:-absent}" migrate_state="${7:-single}" scanner_state="${8:-absent}"
  local tag="${target:0:12}"

  # One command per line. A printed backslash continuation is consumed by the
  # heredoc itself rather than reaching the terminal, so it produced a joined
  # line the operator could copy but not read.
  cat <<PLAN
  curl -s https://juristid.orgusaar.ee/healthz   # write down the revision now serving
  git -C $repo checkout --detach $target
  export JURISTID_GIT_SHA=$target
  export JURISTID_IMAGE_TAG=${target:0:12}
  # The release image was built off-host for this commit and docker-loaded here
  # already (README, "Deploying a release"). Nothing below builds one. This line
  # must print $target, or stop: it is the image run --rm resolves next.
  docker run --rm --entrypoint cat juristid-main-web:${target:0:12} /app/GIT_SHA
  docker compose -p $project -f $compose_file run --rm web python manage.py migration_plan
  # Release-specific pre-migration audits, where the release note asks for one:
  # the same run --rm shape, for the same reason — the new release's check,
  # against the schema it has not migrated yet. Stop on a finding.
  scripts/deploy/juristid-backup.sh --project $project --compose-file $compose_file ...
PLAN
  case "$migrate_state" in
    split)
      cat <<PLAN
  # Database roles are split (juristid-migrate.env): the migrator migrates, never web.
  docker compose -p $project -f $compose_file run --rm migrate python manage.py migrate
  docker compose -p $project -f $compose_file run --rm migrate python manage.py database_roles --apply-runtime-grants
PLAN
      ;;
    single)
      cat <<PLAN
  docker compose -p $project -f $compose_file run --rm web python manage.py migrate
PLAN
      ;;
    *)
      cat <<PLAN
  # STOP: no migration path is safe here: ${migrate_state#inconsistent:}.
  # Do not migrate. Settle it first (deploy/unraid-main/DATABASE-ROLE-CUTOVER.md); Kaur decides.
PLAN
      ;;
  esac
  cat <<PLAN
  docker compose -p $project -f $compose_file up -d --no-build
PLAN
  case "$mcp_state" in
    running)
      cat <<PLAN
  # AI access is running here (juristid-main-mcp): the line above left it on the
  # previous image, so it moves too — by name, --no-deps, nothing else recreated.
  docker compose -p $project -f $compose_file up -d --no-build --no-deps mcp
  # Must print "mcp and web run juristid-main-web:$tag", or stop and replace mcp again.
  test "\$(docker inspect --format '{{.Config.Image}}' juristid-main-mcp)" = "juristid-main-web:$tag" && test "\$(docker inspect --format '{{.Config.Image}}' juristid-main-web)" = "juristid-main-web:$tag" && echo "mcp and web run juristid-main-web:$tag" || echo "STOP: mcp and web are not both on juristid-main-web:$tag"
PLAN
      ;;
    stopped)
      cat <<PLAN
  # AI access exists here but is stopped (juristid-main-mcp): leave it stopped.
  # Naming it would start it; whoever starts it again recreates it on this release
  # (docs/mcp/OPERATIONS.md, "Starting and restarting only the MCP component").
PLAN
      ;;
  esac
  # The MCP write gateway (docs/adr/0189), the same rule: it runs the release
  # image behind the `mcp` profile, so a running one moves by name and a stopped
  # one — AI writes switched off — stays stopped.
  case "$writer_state" in
    running)
      cat <<PLAN
  # AI writes are running here (juristid-main-mcp-writer): it moves too, by name.
  docker compose -p $project -f $compose_file up -d --no-build --no-deps mcp-writer
  # Must print "mcp-writer runs juristid-main-web:$tag", or stop and replace it again.
  test "\$(docker inspect --format '{{.Config.Image}}' juristid-main-mcp-writer)" = "juristid-main-web:$tag" && echo "mcp-writer runs juristid-main-web:$tag" || echo "STOP: mcp-writer is not on juristid-main-web:$tag"
PLAN
      ;;
    stopped)
      cat <<PLAN
  # The MCP write gateway exists here but is stopped (juristid-main-mcp-writer):
  # AI writes are switched off. Leave it stopped (docs/mcp/OPERATIONS.md, Phase 2).
PLAN
      ;;
  esac
  # The virus check's worker (docs/adr/0270), the same rule, behind the `scanner` profile.
  case "$scanner_state" in
    running)
      cat <<PLAN
  # The virus check is running here (juristid-main-file-scanner): it moves too, by name.
  docker compose -p $project -f $compose_file up -d --no-build --no-deps file-scanner
PLAN
      ;;
    stopped)
      cat <<PLAN
  # The virus check exists here but is stopped (juristid-main-file-scanner): leave it stopped.
PLAN
      ;;
  esac
  cat <<PLAN
  docker compose -p $project -f $compose_file exec -T web python manage.py deployment_readiness
  curl -s https://juristid.orgusaar.ee/healthz   # revision must equal $target
PLAN
}

# What `deployment_plan` is told about the database roles (PR #792 review,
# P2-03): `single`, `split`, or `inconsistent:<why>`. Never the env file's
# presence alone: the catalogue's answer to «who owns the database» (the second
# argument, `database_owner_now`) and the migrator's env file must agree.
#
#   owner juristid,       no juristid-migrate.env            single (today)
#   owner juristid_owner, a complete juristid-migrate.env    split
#   anything else                                             inconsistent: a
#     stale file from a rolled-back cutover, a cutover in progress, a missing or
#     incomplete file after it, or an owner that could not be read. The plan then
#     prints a STOP instead of a migration, and the preflight fails.
#
# From the env file only the two role names are compared (POSTGRES_USER,
# POSTGRES_ASSUME_ROLE) and the password line's presence; no value is printed.
db_role_cutover_state() {
  local config_dir="$1" owner="$2" file has=0
  file="$config_dir/juristid-migrate.env"
  [ -f "$file" ] && has=1
  case "$owner:$has" in
    juristid:0) echo single ;;
    juristid_owner:1)
      if grep -qx 'POSTGRES_USER=juristid_migrator' "$file" &&
        grep -qx 'POSTGRES_ASSUME_ROLE=juristid_owner' "$file" &&
        grep -Eq '^POSTGRES_PASSWORD=.+' "$file"; then
        echo split
      else
        echo "inconsistent:juristid-migrate.env is incomplete: it must say POSTGRES_USER=juristid_migrator, POSTGRES_ASSUME_ROLE=juristid_owner and hold a POSTGRES_PASSWORD line"
      fi
      ;;
    juristid:1) echo "inconsistent:juristid-migrate.env exists but the database is still owned by juristid: stage 1 is not done, or it was rolled back without removing the file" ;;
    juristid_owner:0) echo "inconsistent:the database is owned by juristid_owner but juristid-migrate.env is missing: web cannot migrate after the split and the migrate service has no login" ;;
    *) echo "inconsistent:the database owner could not be read or is not juristid / juristid_owner (${owner:-nothing})" ;;
  esac
}

# The database's owner, from the catalogue, through the db container's local
# socket as the bootstrap superuser (the same path as the backup). One name, or
# nothing when the container is not running.
database_owner_now() {
  local container="${1:-juristid-main-db}"
  docker exec "$container" psql -X -U juristid -d juristid -At \
    -c "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()" \
    </dev/null 2>/dev/null
}

# -- is there anything to do? (docs/adr/0288) --
#
# The two jobs behind Haldus -> Andmete sünkroonimine and Haldus -> Eksport ask the database
# this first, inside its running container, and start Django only for work. `NOTHING` is the
# only answer that ends a firing. Any other answer, or none, means: ask the application, as
# before. So a database that is away, or a table that changed, can cost a slow question and
# never a request.

# quick_ask SQL [PGOPTION…]: the answer, or a failure.
quick_ask() {
  local sql="$1" options="-c statement_timeout=10s -c lock_timeout=5s"
  shift
  [ $# = 0 ] || options="$options $*"
  timeout --kill-after=5 30 docker exec -e PGOPTIONS="$options" juristid-main-db \
    psql -X -q -v ON_ERROR_STOP=1 -U juristid -d juristid -At -c "$sql" </dev/null
}

# quick_sync_sql ONENOTE_PROBLEM LOVABLE_PROBLEM: NOTHING when no request is open in either
# lane and both heartbeats already say what this firing would say; their time is then
# written, which is all `data_sync_requests poll` would have changed. A heartbeat that is
# missing or says something else (the host was paused, or is no longer) is the application's.
# A problem is one of this repository's own codes, never a value from outside.
quick_sync_sql() {
  [[ "$1$2" =~ ^[A-Z_]*$ ]] || return 1
  cat <<SQL
WITH waiting AS (
  SELECT count(*) AS n FROM legacy_import_datasyncrequest WHERE status IN ('PENDING', 'RUNNING')
), beaten AS (
  UPDATE legacy_import_datasyncrunnerbeat SET seen_at = now(), updated_at = now()
  WHERE (SELECT n FROM waiting) = 0 AND answer LIKE 'NOT\_DUE %'
    AND ((lane = 'onenote' AND problem = '$1') OR (lane = 'lovable' AND problem = '$2'))
  RETURNING lane
)
SELECT CASE WHEN n = 0 AND (SELECT count(*) FROM beaten) = 2 THEN 'NOTHING' ELSE 'ASK' END FROM waiting
SQL
}

# quick_export_sql: NOTHING, then the folders finished exports own, when no export is asked
# for, made or past its days. A folder on the disk that is not among them is for `tidy`.
quick_export_sql() {
  cat <<'SQL'
SELECT CASE WHEN count(*) FILTER (
    WHERE state IN ('PENDING', 'RUNNING') OR (state = 'READY' AND (expires_at IS NULL OR expires_at <= now()))
  ) = 0 THEN 'NOTHING' ELSE 'ASK' END
  || coalesce(string_agg(' ' || folder, '') FILTER (WHERE state = 'READY'), '')
FROM data_export_exportrequest
SQL
}

# What `deployment_plan` is told about AI access: running, stopped or absent.
#
# Reads one container's state by its fixed name and nothing else; prints
# nothing about its configuration. Only the production project has one. The
# second argument names the container: `juristid-main-mcp` (the default) or
# `juristid-main-mcp-writer`, the write gateway (docs/adr/0189), or
# `juristid-main-file-scanner`, the virus check's worker (docs/adr/0270).
mcp_container_state() {
  local project="$1" container="${2:-juristid-main-mcp}" state
  case "$container" in
    juristid-main-mcp | juristid-main-mcp-writer | juristid-main-file-scanner) ;;
    *) die "mcp_container_state: unknown container '$container'" ;;
  esac
  [ "$project" = "$JURISTID_PRODUCTION_PROJECT" ] || { printf 'absent\n'; return 0; }
  state="$(docker ps -a --filter "name=^${container}\$" --format '{{.State}}' 2>/dev/null | head -n 1)"
  case "$state" in
    "") printf 'absent\n' ;;
    running) printf 'running\n' ;;
    *) printf 'stopped\n' ;;
  esac
}

# The keys `web` must hold in juristid.env before MCP_ENABLED=1 (NEW-09).
#
# With AI access on and one of these missing or weak, `web` refuses to start on
# real data (mcp_access.E004) — fail-closed, but the blast radius is all of
# Juristid, not just AI access. So `juristid-mcp-web-keys.sh` generates them,
# verified, before the operator switches anything on, and the preflight refuses
# a juristid.env that switches AI access on without them. Never a value: only
# key names and states are printed.
MCP_WEB_KEYS=(MCP_AUTHENTICATOR_KEY MCP_TOKEN_DERIVATION_KEY)
MCP_WEB_KEY_MIN_LENGTH=40

# The write gateway's secrets (juristid-mcp-writer-keys.sh writes them; the
# read-only juristid-mcp-key-check.sh reports them): its signing key and
# database password in juristid-mcp-writer.env, the gateway key there and in
# juristid-mcp.env. Read only by the scripts that source this file, hence the
# SC2034 ("appears unused") exceptions.
# shellcheck disable=SC2034
MCP_WRITER_SECRET_KEY_MIN_LENGTH=50
# shellcheck disable=SC2034
MCP_WRITER_DB_PASSWORD_MIN_LENGTH=32
# shellcheck disable=SC2034
MCP_GATEWAY_KEY_MIN_LENGTH=40

# Whether an environment file switches AI access on, read the way
# config/env.py reads MCP_ENABLED (1, true, yes, on; the last line wins).
mcp_enabled_in() {
  local value
  value="$(sed -n 's/^[[:space:]]*MCP_ENABLED=//p' "$1" | tail -n 1 | tr -d "\"' \t\r" | tr '[:upper:]' '[:lower:]')"
  case "$value" in
    1 | true | yes | on) return 0 ;;
    *) return 1 ;;
  esac
}

# One secret's state in an environment file — the one rule every MCP key
# script uses (HR-18): `juristid-mcp-web-keys.sh` and the preflight through
# mcp_web_key_state, `juristid-mcp-writer-keys.sh` and the read-only
# `juristid-mcp-key-check.sh` directly, each with its own minimum length.
#
# A line NAMES the key when it reads `KEY=` or `KEY:` after optional leading
# blanks, an optional `export ` and optional blanks before the separator — every
# form Compose's env_file reader takes as that key. A commented line does not.
#
#   missing     no line names KEY
#   duplicated  more than one line names it (Compose runs the last one)
#   malformed   the one line names it in another form than `KEY=` at the
#               start of the line: indented, `export KEY=`, `KEY = …`, `KEY: …`
#   weak        `KEY=`, but the value Compose reads is empty, a `replace-me`
#               placeholder or shorter than MIN characters
#   ok          otherwise
#
# The value is judged as Compose reads it: a trailing carriage return (a file
# saved with Windows line endings) and trailing blanks are not part of it, nor
# are leading blanks or an unquoted ` # comment`. A quoted value ends at its
# closing quote and keeps both quotes in the count, as it always did (`""` and
# `''` read as empty). So a key
# line main's preflight passed is not newly refused for its line ending, a
# trailing blank or a comment — unless the value Compose reads is itself under
# MIN.
#
# The parsing happens inside one awk process, so no value is ever held in a
# shell variable a trace could show; awk prints the state and the action only.
# A file that cannot be read is an error, not a state.
_mcp_key_scan() {
  local file="$1" key="$2" min="$3"
  [ -r "$file" ] && [ -f "$file" ] || die "cannot read $file"
  case "$min" in
    '' | *[!0-9]* | 0) die "mcp_key_state: the minimum length must be a positive number" ;;
  esac
  awk -v key="$key" -v min="$min" -v mode="${4:-state}" '
    function rtrim(s) { sub(/[ \t\r\f\v]+$/, "", s); return s }
    {
      probe = $0
      # A UTF-8 byte-order mark before the first line (a file saved on
      # Windows) must not hide a key there: the key is then named, never
      # "missing" (which would append a second, new value), and its line
      # stays non-canonical, so it is refused for a fix by hand.
      if (NR == 1) sub(/^\357\273\277/, "", probe)
      sub(/^[ \t\r\f\v]+/, "", probe)
      if (probe ~ /^export[ \t]/) { probe = substr(probe, 7); sub(/^[ \t]+/, "", probe) }
      if (substr(probe, 1, length(key)) != key) next
      rest = substr(probe, length(key) + 1)
      sub(/^[ \t]+/, "", rest)
      sep = substr(rest, 1, 1)
      if (sep != "=" && sep != ":") next
      named++
      canonical = (substr($0, 1, length(key) + 1) == key "=")
      raw = substr($0, length(key) + 2)
    }
    END {
      action = "refuse"
      if (named == 0) { state = "missing"; action = "generate" }
      else if (named > 1) state = "duplicated"
      else if (!canonical) state = "malformed"
      else {
        v = raw
        if (v ~ /^[ \t]+#/) v = ""
        sub(/^[ \t]+/, "", v)
        q = substr(v, 1, 1)
        if (q == "\"" || q == "\047") {
          j = index(substr(v, 2), q)
          if (j) v = substr(v, 1, j + 1)
        } else {
          i = match(v, /[ \t]#/)
          if (i) v = substr(v, 1, i - 1)
        }
        v = rtrim(v)
        empty = (v == "" || v == "\"\"" || v == "\047\047")
        bare = v
        if (q == "\"" || q == "\047") bare = substr(v, 2)
        placeholder = (substr(bare, 1, 10) == "replace-me")
        if (empty || placeholder) { state = "weak"; action = "generate" }
        else if (length(v) < min + 0) state = "weak"
        else { state = "ok"; action = "keep" }
      }
      if (mode == "action") print action
      else if (mode == "value") { if (state == "ok") print v }
      else print state
    }
  ' "$file"
}

mcp_key_state() {
  _mcp_key_scan "$1" "$2" "$3" state
}

# What a key helper may do with one key (FILE KEY MIN): keep, generate or
# refuse. The helpers write a key only when nothing can be running with it.
#
#   keep      ok
#   generate  missing, or its one line holds no value (config/env.py reads an
#             empty value as unset) or a `replace-me` placeholder (the process
#             checks refuse one on real data)
#   refuse    malformed, duplicated, or weak with a real value: each may be
#             the value a service or a database role runs with (Compose takes
#             the last of two lines and reads `export KEY=`; the process checks
#             accept a shorter key than the helpers write), so it is fixed by
#             hand, never replaced
#
# Prints the action only, never a value.
mcp_key_action() {
  _mcp_key_scan "$1" "$2" "$3" action
}

# The value of a key in state ok, as Compose reads it (quotes kept, as the
# line holds them), for a helper to keep in a variable — never to print.
# Prints nothing for a key in any other state.
mcp_key_value() {
  _mcp_key_scan "$1" "$2" "$3" value
}

# Why a helper refuses KEY in FILE (its state), for its error message. Names
# and states only, never a value.
mcp_key_refusal() {
  local file="$1" key="$2" state="$3" min="$4"
  case "$state" in
    malformed) printf '%s\n' "$key in $file is not written as $key= at the start of its line (indented, export, or blanks or a colon around the separator), and Compose may be reading it. Nothing was changed. Fix that line by hand (KEY=value), then run this again." ;;
    duplicated) printf '%s\n' "$key in $file is named on more than one line, and the service runs with one of them. Nothing was changed. Keep the line in use, delete the others by hand, then run this again." ;;
    *) printf '%s\n' "$key in $file holds a value shorter than $min characters, which a service may be running with. Nothing was changed. Replace it by hand only if it is not in use, then run this again." ;;
  esac
}

# One of web's keys (MCP_WEB_KEYS), held to MCP_WEB_KEY_MIN_LENGTH.
mcp_web_key_state() {
  mcp_key_state "$1" "$2" "$MCP_WEB_KEY_MIN_LENGTH"
}

# What the preflight says about one web key that is not ok (KEY, its state,
# web's file). Names and states only, never a value. The helper is named only
# where it would act (mcp_key_action generate); otherwise the line is fixed by
# hand, because the helper refuses it.
mcp_web_key_problem() {
  local key="$1" state="$2" file="$3" action
  action="$( (mcp_key_action "$file" "$key" "$MCP_WEB_KEY_MIN_LENGTH") 2>/dev/null || printf 'generate')"
  if [ "$state" = malformed ]; then
    printf '%s\n' "juristid.env has MCP_ENABLED on and $key is malformed (not written as $key= at the start of its line: indented, export, or blanks or a colon around the separator). Fix that line by hand — KEY=value — then run scripts/deploy/juristid-mcp-web-keys.sh --env-file $file (docs/mcp/OPERATIONS.md, step 3)."
  elif [ "$action" = refuse ]; then
    printf '%s\n' "juristid.env has MCP_ENABLED on and $key is $state: web may be running with that line, so fix it by hand (one line KEY=value, $MCP_WEB_KEY_MIN_LENGTH or more characters), then run scripts/deploy/juristid-mcp-web-keys.sh --env-file $file (docs/mcp/OPERATIONS.md, step 3)."
  else
    printf '%s\n' "juristid.env has MCP_ENABLED on and $key is $state: web would refuse to start. Run scripts/deploy/juristid-mcp-web-keys.sh --env-file $file first (docs/mcp/OPERATIONS.md, step 3)."
  fi
}

# Every web key that is not ok, one `KEY state` per line; nothing when all are.
mcp_web_keys_not_ready() {
  local file="$1" key state
  for key in "${MCP_WEB_KEYS[@]}"; do
    state="$(mcp_web_key_state "$file" "$key")" || return 1
    [ "$state" = ok ] || printf '%s %s\n' "$key" "$state"
  done
}

# How many files a tree holds, and how many bytes they add up to.
#
# Shared, because the backup writes these two numbers into the manifest and the
# verifier now reads them back — and two implementations of "how big is this
# mirror" is how a check ends up disagreeing with the thing it is checking.
#
# `tree_bytes` sums the files' own sizes rather than asking `du`. `du` answers
# in allocated blocks, which is a property of the filesystem the tree happens to
# sit on: the same mirror copied to a destination with a different block size
# reports a different number, and a verifier comparing those would fail on a
# perfectly good off-host copy. The sum of file sizes is the same everywhere.
#
# `ls -ln` rather than `find -printf`, which is GNU-only, and in batches rather
# than one process per file, because these trees hold tens of thousands of
# objects. Column five is the size whatever the name contains.
#
# A directory that is not there holds no files, and says so with status 0. That
# is not pedantry: `find missing | wc -l` prints `0` and *fails*, `pipefail`
# carries the failure out to the command substitution every caller assigns from,
# and `set -e` then kills the script with no message at all. The restore asks
# this about a storage tree that a destroyed deployment has not recreated yet,
# so the answer has to be a number rather than a silent exit.
#
# A directory that exists and cannot be read still fails, which is the
# distinction worth keeping: absent is zero, unreadable is an error. Both
# functions carry the guard, because both are `find | …` and both are read
# through a command substitution.
# --------------------------------------------------------------------------
# Who besides the owner can reach a backup path (SEC-011, docs/adr/0232)
# --------------------------------------------------------------------------
#
# A backup set holds the whole register and the bytes of every confidential
# document, so whether a directory under the backup root lets anybody but its
# owner in is a question this script asks rather than assumes. Read from the
# mode string `ls -ld` prints — the one spelling GNU, BSD and busybox agree
# on — so the answer is the same on the host, on the CI runner and in a test.
#
# The words, space-separated, in this order; "" when nothing but the owner:
#
#   group-read group-write other-read other-write other-search acl
#
# `other-search` is a directory others may pass through without listing it: a
# name learned elsewhere (a manifest, a log) then opens the object behind it.
# `acl` is the `+` a POSIX ACL adds, which this check does not interpret — an
# ACL can grant anybody anything, so its presence alone is reported.
access_beyond_owner() {
  local mode found=""
  mode="$(ls -ld -- "$1" 2>/dev/null | awk 'NR == 1 { print $1 }')"
  [ -n "$mode" ] || die "cannot read the permissions of $1"
  [ "${mode:4:1}" = "r" ] && found="$found group-read"
  [ "${mode:5:1}" = "w" ] && found="$found group-write"
  [ "${mode:7:1}" = "r" ] && found="$found other-read"
  [ "${mode:8:1}" = "w" ] && found="$found other-write"
  case "${mode:0:1}${mode:9:1}" in d[xt]) found="$found other-search" ;; esac
  [ "${mode:10:1}" = "+" ] && found="$found acl"
  printf '%s\n' "${found# }"
}

# Whether `access_beyond_owner` found anything that reaches people outside
# the owner's group: the "other" bits, or an ACL nobody has read.
reaches_others() {
  case " $1 " in
    *" other-"* | *" acl "*) return 0 ;;
    *) return 1 ;;
  esac
}

# r96 integration (SEC-011 x the Lovable and OneNote lanes): a set is written
# 0700/0600 by root, but the one-off container that must check its proof before
# writing (`lovable_sync.backup_proof_problem`) runs as the application's account
# (uid/gid 10001), with the set mounted read-only at /backup-set. It reads exactly
# three objects: the VERIFIED-L2 marker, SHA256SUMS and database.dump (hashed again).
# Those three, and the set directory to reach them, are given to the
# application's group — read-only, never to others — and nothing else in the set
# changes. The account already holds the database's own credentials, so its group
# reading a dump of that database exposes nothing it could not read; the rest of
# the backup root stays private. Returns non-zero if any change could not be made
# (the engine then refuses the set: fail-closed stays where it was).
#
# A symbolic link is never followed: chgrp and chmod act on the TARGET, so a
# link standing in for one of the three names would open whatever it points at.
# A set is written by this repository's scripts and holds only regular files, so
# a link there is reported as a failure (the engine then refuses the set).
share_set_proof() {
  local dir="$1" group="$2" name failed=0
  [ -d "$dir" ] && [ ! -L "$dir" ] || return 1
  if ! { chgrp -- "$group" "$dir" 2>/dev/null && chmod 0750 -- "$dir"; }; then failed=1; fi
  for name in VERIFIED-L2 SHA256SUMS database.dump; do
    if [ -L "$dir/$name" ]; then failed=1; continue; fi
    [ -f "$dir/$name" ] || continue
    if ! { chgrp -- "$group" "$dir/$name" 2>/dev/null && chmod 0640 -- "$dir/$name"; }; then
      failed=1
    fi
  done
  return "$failed"
}

count_files() {
  [ -d "$1" ] || { printf '0\n'; return 0; }
  find "$1" -type f 2>/dev/null | wc -l | tr -d ' '
}

tree_bytes() {
  [ -d "$1" ] || { printf '0\n'; return 0; }
  find "$1" -type f -exec ls -ln {} + 2>/dev/null | awk '$5 ~ /^[0-9]+$/ { total += $5 } END { print total + 0 }'
}

# Free space in KiB at a path, for a script that would rather refuse than write
# half a dump.
free_kib() {
  df -Pk "$1" | awk 'NR == 2 { print $4 }'
}

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{ print $1 }'
  else
    shasum -a 256 "$1" | awk '{ print $1 }'
  fi
}

file_size_bytes() {
  wc -c <"$1" | tr -d ' '
}

# A PostgreSQL custom-format archive begins with these five bytes. Cheap, and it
# separates a real dump from the two things a failed backup actually produces:
# an empty file, and a file containing an error message.
readonly PGDMP_MAGIC="PGDMP"

looks_like_custom_dump() {
  local path="$1"
  [ -s "$path" ] || return 1
  [ "$(head -c 5 "$path")" = "$PGDMP_MAGIC" ]
}

# --------------------------------------------------------------------------
# Set-local membership inventories
# --------------------------------------------------------------------------
#
# The mirrors under a backup root are a BYTE POOL: shared between every set,
# append-only, and holding every object that has ever existed. They are not a
# statement about any one set, and for a long time nothing else was, which made
# "restore this set" mean "copy the pool" — a distinction with no difference
# while the pool and the live tree were the same thing.
#
# The 2026-09-12 operational reset made them different things. Active evidence
# went to zero while the pool kept 20068 pre-reset objects, so restoring the
# clean set reconstructed a deployment with no rows and twenty thousand orphaned
# files. The set had no way to say which objects were its own.
#
# So each set now carries one MEMBERSHIP INVENTORY per shared tree: the exact
# relative paths that were active when the set was taken. The bytes stay in the
# pool, once; the membership is written down per set, and it is the inventory
# rather than the pool that a restore reads.
#
# The format is NUL-delimited relative paths, sorted. NUL because it is the one
# byte a Unix filename cannot contain, so a list delimited by it is right for
# exactly the names — spaces, tabs, newlines — that a line-based list gets
# wrong. Sorted so that the same tree produces the same file, which is what
# makes the inventory's own checksum mean something.

#: What a membership inventory is called inside a set. The suffix says the
#: format: NUL-separated ("files0", after `find -print0` and `rsync --from0`).
readonly INVENTORY_SUFFIX=".files0"

inventory_name_for() {
  printf '%s%s' "$1" "$INVENTORY_SUFFIX"
}

# `sort -z` and `xargs -0 -r` are what make a NUL-delimited list survive being
# read back. Both are GNU, both are on this host, on the CI runner and in the
# Git for Windows toolchain — and a system without them has to be told so,
# because the alternative is an inventory that is silently unordered or a byte
# total silently taken over the wrong thing.
require_nul_tools() {
  printf 'b\0a\0' | LC_ALL=C sort -z >/dev/null 2>&1 ||
    die "this sort does not support -z. A membership inventory is NUL-delimited because a filename may contain any byte but NUL; writing one without it would produce a list that is wrong for exactly the names it exists to survive."
  printf '' | xargs -0 -r true >/dev/null 2>&1 ||
    die "this xargs does not support -0 -r. Without -r an empty inventory would run 'ls' with no arguments, which lists the whole directory — so an empty set would measure the entire byte pool and call it its own."
}

# The active membership of one tree, written where the set can carry it.
#
# Taken from inside the tree, so every entry is relative to it: an inventory
# that recorded absolute paths would be a set that only restores onto the host
# it came from, and the point of a set is that it restores somewhere else.
capture_inventory() {
  local source="$1" destination="$2" entry
  ( cd -- "$source" && find . -type f -print0 ) |
    LC_ALL=C sort -z |
    while IFS= read -r -d '' entry; do
      printf '%s\0' "${entry#./}"
    done >"$destination"
}

# How many paths an inventory names. Counting NUL bytes rather than lines is
# the whole reason for the format: a filename containing a newline would make
# `wc -l` disagree with every consumer of the same file.
#
# The readability guard is not ceremony. `tr <missing | wc -c` prints `0` — the
# shell reports the failed redirect on stderr and the pipeline's last command
# succeeds on no input — so an unreadable inventory would otherwise measure as
# a set that names nothing, which is the one answer that must never be guessed.
inventory_count() {
  [ -r "$1" ] || die "membership inventory cannot be read: $1"
  tr -dc '\000' <"$1" | wc -c | tr -d ' '
}

# How many of those paths are repeats. A set's membership is a set; a list that
# names one object twice was not written by the backup.
inventory_duplicate_count() {
  local total unique
  total="$(inventory_count "$1")"
  unique="$(LC_ALL=C sort -zu <"$1" | tr -dc '\000' | wc -c | tr -d ' ')"
  # Either side coming back empty means the file could not be read partway
  # through, and the subtraction below would turn that into a confident wrong
  # statement about duplicates — a misleading refusal at the one moment the
  # message is what an operator has to act on.
  { [ -n "$total" ] && [ -n "$unique" ]; } ||
    die "membership inventory could not be measured: $1"
  printf '%s' "$(( total - unique ))"
}

# The first entry that must never be acted on, printed, with status 0 when there
# was one.
#
# Backup sets are trusted operational artifacts, and this check is here anyway:
# a restore reads these paths and writes to them, so a corrupt inventory must
# not become arbitrary filesystem writes. Everything an inventory may contain is
# a plain relative path inside its own tree.
inventory_first_unsafe() {
  local entry
  while IFS= read -r -d '' entry; do
    case "$entry" in
      "") printf '(an empty path)'; return 0 ;;
      /*) printf '%s' "$entry"; return 0 ;;
      .. | ../* | */.. | */../*) printf '%s' "$entry"; return 0 ;;
      . | ./* | */. | */./*) printf '%s' "$entry"; return 0 ;;
      *) : ;;
    esac
  done <"$1"
  return 1
}

# The first member that is not a regular file in the tree, printed, with status
# 0 when there was one. `[ -f ]` is a builtin, so this walks tens of thousands
# of entries without forking once.
#
# `[ -L ]` first, because `[ -f ]` follows a symbolic link: a member that is a
# link to a regular file anywhere on the host passes `-f`, and a restore that
# copied it would put a link — or the bytes behind it — into the immutable
# evidence tree as if the backup had held them (#14). A link is never a member.
inventory_first_missing() {
  local tree="$1" inventory="$2" entry
  while IFS= read -r -d '' entry; do
    { [ ! -L "$tree/$entry" ] && [ -f "$tree/$entry" ]; } || { printf '%s' "$entry"; return 0; }
  done <"$inventory"
  return 1
}

# The first object under a tree that is neither a regular file nor a directory,
# printed, with status 0 when there was one.
#
# A backup pool, a backup set and a restored evidence tree hold regular files in
# directories and nothing else. The backup copies regular files; nothing in the
# application writes a link, a FIFO, a socket or a device into evidence. So any
# of them here was put there by something other than the backup, and a restore
# must not carry it into the immutable store: a symbolic link there is a pointer
# the application would follow to whatever file it names (#14).
#
# `find -H`: the tree argument itself may be reached through a link (the operator
# names it), and nothing beneath it is ever followed. `! -type f ! -type d` is
# evaluated on the object itself, so a link is reported as a link whatever it
# points at, and so is a link to a directory, which `-type d` would otherwise
# walk into under `-L`.
#
# A tree that could not be walked to the end is reported as an offender rather
# than as clean. Callers read this through a command substitution, where a `die`
# would only end the subshell and read as "nothing found" — so the failure is
# printed as the answer instead, and the caller refuses on it.
tree_first_unsafe_object() {
  local tree="$1" found
  [ -d "$tree" ] || return 1
  if ! found="$(find -H "$tree" ! -type f ! -type d -print -quit 2>/dev/null)"; then
    printf '%s (the tree could not be read to the end, so it cannot be shown to hold only regular files)' "$tree"
    return 0
  fi
  [ -n "$found" ] || return 1
  printf '%s' "$found"
}

# The entries of an inventory that are regular files in a tree, written to a new
# inventory in the same order. The backup uses it for the listing taken as the
# dump began: an entry the pool does not hold vanished before the dump started
# (juristid-backup.sh, "What belongs to this set").
inventory_present_in() {
  local tree="$1" inventory="$2" destination="$3" entry
  [ -r "$inventory" ] || die "membership inventory cannot be read: $inventory"
  while IFS= read -r -d '' entry; do
    if [ -f "$tree/$entry" ]; then printf '%s\0' "$entry"; fi
  done <"$inventory" >"$destination"
}

# Two inventories as one: every path either names, once, sorted the way
# `capture_inventory` sorts, so the result is the same file however it came to
# be.
inventory_union() {
  local first="$1" second="$2" destination="$3"
  [ -r "$first" ] || die "membership inventory cannot be read: $first"
  [ -r "$second" ] || die "membership inventory cannot be read: $second"
  cat -- "$first" "$second" | LC_ALL=C sort -zu >"$destination"
}

# What the members add up to, in the tree they are being checked against.
#
# Only the listed files, which is the entire point: the pool around them may
# hold any amount of history, and a total that included it would be satisfied by
# objects this set never named. Batched through `xargs`, for the same reason
# `tree_bytes` is, and `-r` so an empty inventory measures nothing at all.
#
# Call `inventory_first_missing` first. This one is arithmetic over `ls`, and it
# has nothing useful to say about an entry that is not there.
#
# The inventory is redirected into the *subshell* rather than into `xargs`, so
# it is opened in the caller's directory before the `cd` rather than after it.
# Attached to the inner command, a relative --backup-root would be resolved
# against the tree being measured and the file would not be found.
inventory_selected_bytes() {
  local tree="$1" inventory="$2"
  ( cd -- "$tree" && xargs -0 -r ls -ln ) <"$inventory" |
    awk '$5 ~ /^[0-9]+$/ { total += $5 } END { print total + 0 }'
}

# The roles a plain-SQL schema listing (`pg_restore --schema-only --file=-`)
# names: every grantee, revokee and object owner, the grantor of a
# `GRANTED BY`, and the role an `ALTER DEFAULT PRIVILEGES FOR ROLE` is for —
# one per line, quotes removed, sorted, PUBLIC left out (it is not a role).
#
# Roles are cluster-wide and a database dump does not create them, so each of
# these must exist before `pg_restore` runs, or its first GRANT to a missing
# one fails the single-transaction restore (juristid-restore.sh, step 3).
# Reads stdin; writes stdout.
dump_roles() {
  local ident='("[^"]+"|[A-Za-z_][A-Za-z0-9_$]*)' sql
  sql="$(tr -d '\r')"
  {
    sed -nE "/^(GRANT|REVOKE|ALTER) / s/.*[[:space:]](TO|FROM)[[:space:]]+${ident}([[:space:]]+WITH GRANT OPTION)?([[:space:]]+GRANTED BY .*)?;\$/\2/p" <<<"$sql"
    sed -nE "/^(GRANT|REVOKE) / s/.*[[:space:]]GRANTED BY[[:space:]]+${ident};\$/\1/p" <<<"$sql"
    sed -nE "s/^ALTER DEFAULT PRIVILEGES FOR ROLE[[:space:]]+${ident}[[:space:]].*/\1/p" <<<"$sql"
  } |
    sed -E 's/^"(.*)"$/\1/' |
    grep -vix 'public' |
    LC_ALL=C sort -u || true
}

# Which recovery fingerprint describes a backup set, for the off-host identity
# record (deploy/unraid-main/offhost-backup.sh). Prints the file name, relative
# to <backup-root>/fingerprints, or nothing and returns 1 when there is none.
#
# Only a fingerprint taken AT the set is the set's: `fp-at-set-<set id>-*.json`,
# exactly one, a regular file. The draft wrapper used to pick
# `fp-before-release-<the set's application_revision>`, and that file is never
# the set's: the release kit names a fingerprint after the release it is ABOUT
# to deploy and takes it while the previous revision is still running, so a set
# whose manifest says revision X is always taken after X's own release — after
# its migrations — and paired with the state from before them (TQ-D2-01, read on
# the host 4.12.2026: 122 such files, every one older than the first set of its
# revision). A restorer comparing against it is told the restore is wrong.
# No guess is better than that one: without a fingerprint the record says so,
# and the restore is reported as structurally consistent (RECOVERY.md).
set_fingerprint_name() {
  local root="$1" set_id="$2" candidate found="" count=0
  for candidate in "$root/fingerprints/fp-at-set-$set_id-"*.json; do
    [ -f "$candidate" ] && [ ! -L "$candidate" ] || continue
    found="${candidate##*/}"
    count=$((count + 1))
  done
  [ "$count" -eq 1 ] || return 1
  printf '%s\n' "$found"
}
