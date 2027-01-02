#!/usr/bin/env bash
# Renew the server's own copy of the repository: its scripts, the Compose file, the cron files (docs/adr/0287).
#
#   juristid-host-files.sh --config FILE [--yes]               to the release the app says is waiting
#   juristid-host-files.sh --config FILE --back [--yes]        to what was there before
#   juristid-host-files.sh --config FILE --cron [NAME] [--yes] the cron files, after the release is installed
#
# The updater never changes the files it runs from. A release that needs newer ones waits, and the app says so; a person
# then pastes the first line above into the server's terminal. The release's own document says which commit it is, and its
# signature is checked first, as the updater checks it. So what arrives here is what GitHub signed: Git names a commit by
# its contents.
#
# It shows what changes and asks before it does anything; --yes answers. It starts, stops and restarts nothing: the site
# goes on as it is, and the waiting release can be installed from the app a few minutes later. It refuses while an update
# is unfinished, while another job holds a lock, and when somebody has changed a file here by hand.
#
# --cron compares the cron files with the ones Unraid uses (JURISTID_CRON_DIR, /boot/config/plugins/dynamix) and replaces
# those that are installed already; with a NAME that one alone, installed or not. The ones before are kept beside the
# updater's records. It is a step of its own because a new schedule may need the new version to be running.
#
# EXIT STATUS: 0 done or nothing to do; 1 refused, nothing changed; 3 another job is busy; 64 wrong arguments.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"
umask 022

usage() { sed -n '4,6p' "$SCRIPT_DIR/juristid-host-files.sh" >&2; exit 64; }
refuse() { note "REFUSED $*. Nothing was changed."; exit 1; }

# agree QUESTION: a person says yes, at the terminal.
agree() {
  local answer=""
  [ -z "$YES" ] || return 0
  printf '%s [y/N] ' "$1" >&2
  read -r -t 600 answer || true # the locks are held: nobody here means no
  case "$answer" in y | Y | yes | j | J | jah) ;; *) refuse "you did not say yes" ;; esac
}

# Everything is in functions, so bash has read this file to its end before the file is replaced.
main() {
  CONFIG="" WHAT=files NAME="" YES=""
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --config) [ "$#" -ge 2 ] || usage; CONFIG="$2"; shift 2 ;;
      --back) WHAT=back; shift ;;
      --cron)
        WHAT=cron; shift
        if [ "$#" -gt 0 ] && [[ "$1" != --* ]]; then NAME="$1"; shift; fi ;;
      --yes) YES=1; shift ;;
      *) usage ;;
    esac
  done
  [ -n "$CONFIG" ] || usage
  [ -f "$CONFIG" ] || refuse "no settings file at $CONFIG"
  STATE="$(update_setting "$CONFIG" UPDATE_DATA_ROOT)/update"
  [ -d "$STATE" ] || refuse "no updater's folder at $STATE"
  REPO="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
  if [ "$WHAT" = cron ]; then cron; else files; fi
}

git_here() { git -C "$REPO" "$@"; }
# What the server uses of the repository, without its prose (scripts/ci/assert_host_version.sh has the same list).
HOST_PATHS=(scripts/deploy deploy/unraid-main ":(exclude,glob)**/*.md")

# waiting_revision → AFTER, the commit of the release on offer, when it is genuine and waits only for newer files here.
waiting_revision() {
  local offer dir class signatures rc=0 also=()
  offer="$(cat "$STATE/offer" 2>/dev/null || true)"
  [[ "$offer" =~ ^[1-9][0-9]{0,8}$ ]] || refuse "no release is on offer"
  dir="$STATE/downloads/$offer"
  class="$(update_setting "$CONFIG" UPDATE_KEY_CLASS)"
  signatures="$(update_setting "$CONFIG" UPDATE_SIGNATURES)"
  if [ "$signatures" = 1 ]; then
    also=(--signatures 1)
  elif [ "$class" = live ]; then
    also=(--publication "$dir/publication.json" --publication-signature "$dir/publication.json.sig")
  fi
  bash "$SCRIPT_DIR/juristid-verify-release.sh" --release "$dir/release.json" --signature "$dir/release.json.sig" \
    --signers "$(update_setting "$CONFIG" UPDATE_SIGNERS_FILE)" --key-class "$class" \
    --installed-sequence "$(sed -n 's/^SEQUENCE=//p' "$STATE/installed")" \
    --running-revision "$(sed -n 's/^REVISION=//p' "$STATE/installed")" \
    --host-version "$(cat "$SCRIPT_DIR/HOST_VERSION")" ${also[@]+"${also[@]}"} >&2 || rc=$?
  case "$rc" in
    0) note "release $offer needs nothing newer here: install it in the app"; exit 0 ;;
    3) AFTER="$(jq -r .revision "$dir/release.json")" ;;
    *) refuse "release $offer is not one for this server" ;;
  esac
}

files() {
  local before after file
  git_here rev-parse --git-dir >/dev/null 2>&1 || refuse "$REPO is not a checkout of the repository"
  for file in journal NEEDS-A-PERSON; do
    [ ! -e "$STATE/$file" ] || refuse "an update is unfinished ($STATE/$file)"
  done
  # In the order lib.sh gives: nothing that runs from these files starts or is half way while they change.
  exec 8>"$STATE/tick.lock"
  flock -w 30 8 || { note "WAITS the updater is busy: try again in a minute"; exit 3; }
  take_cycle_lock host-files || { note "WAITS the nightly jobs are running ($(cycle_lock_owner)): try again later"; exit 3; }
  take_host_lock host-files || { note "WAITS a backup or another job is running ($(host_lock_owner)): try again later"; exit 3; }
  trap release_host_lock EXIT

  before="$(git_here rev-parse HEAD)"
  [ -z "$(git_here status --porcelain --untracked-files=no)" ] || refuse "files in $REPO were changed by hand: $(git_here status --porcelain --untracked-files=no | head -n 3 | tr '\n' ' ')"
  if [ "$WHAT" = back ]; then
    after="$(cat "$STATE/host-files-before" 2>/dev/null || true)"
    [[ "$after" =~ ^[0-9a-f]{40}$ ]] || refuse "there is nothing to go back to"
  else
    waiting_revision
    after="$AFTER"
    git_here fetch --quiet origin main || refuse "GitHub did not answer"
  fi
  git_here cat-file -e "$after^{commit}" 2>/dev/null || refuse "commit ${after:0:12} is not in the repository"
  [ "$before" != "$after" ] || { note "these files are at ${after:0:12} already"; exit 0; }

  note "From ${before:0:12} to ${after:0:12}. What the server uses and what changes:"
  git_here diff --stat "$before" "$after" -- "${HOST_PATHS[@]}" >&2
  agree "Change these files?"
  git_here checkout --quiet --detach "$after" || {
    git_here checkout --quiet --force --detach "$before"
    refuse "Git could not change the files"
  }
  JURISTID_PROJECT="$JURISTID_PRODUCTION_PROJECT" JURISTID_COMPOSE_FILE="$(update_setting "$CONFIG" UPDATE_COMPOSE_FILE)"
  require_known_project "$JURISTID_PROJECT"
  # As the updater calls it. Its output would print every setting; only whether it can be read matters.
  local data
  data="$(update_setting "$CONFIG" UPDATE_DATA_ROOT)"
  export JURISTID_DATA_ROOT="$data" JURISTID_ENV_FILE="$data/config/juristid.env"
  export JURISTID_MIGRATE_ENV_FILE="$data/config/juristid-migrate.env"
  COMPOSE_ENV_FILES="$(update_setting "$CONFIG" UPDATE_COMPOSE_ENV_FILE)"
  if [ -n "$COMPOSE_ENV_FILES" ]; then export COMPOSE_ENV_FILES; else unset COMPOSE_ENV_FILES; fi
  if ! docker compose -p "$JURISTID_PROJECT" -f "$JURISTID_COMPOSE_FILE" config --quiet >/dev/null 2>&1; then
    git_here checkout --quiet --detach "$before"
    refuse "the new Compose file cannot be read with this server's settings"
  fi
  printf '%s\n' "$before" >"$STATE/host-files-before"
  rm -f -- "$STATE/looked" # the app hears of it within a minute
  printf '%s host files %s -> %s\n' "$(date -u +%FT%TZ)" "${before:0:12}" "${after:0:12}" >>"$STATE/history.log"
  note "DONE: the server's files are at ${after:0:12}. The way back: --back"
  [ "$WHAT" = back ] || note "In the app, Haldus → Versiooni uuendamine offers the release within a few minutes."
  # Told, not done: a new schedule may need the new version.
  differing
  [ "${#DIFFER[@]}" = 0 ] || note "After the release is installed, the schedule changes too: --cron (${DIFFER[*]})"
}

CRON_DIR="${JURISTID_CRON_DIR:-/boot/config/plugins/dynamix}"
# differing: the cron files of the repository that are installed here with other contents.
differing() {
  local file
  DIFFER=()
  for file in "$REPO"/deploy/unraid-main/cron/*.cron; do
    [ -f "$CRON_DIR/${file##*/}" ] || continue
    cmp -s "$file" "$CRON_DIR/${file##*/}" || DIFFER+=("${file##*/}")
  done
}

cron() {
  local name kept
  [ -d "$CRON_DIR" ] || refuse "no folder at $CRON_DIR"
  if [ -n "$NAME" ]; then
    [[ "$NAME" =~ ^juristid-[a-z-]+\.cron$ ]] && [ -f "$REPO/deploy/unraid-main/cron/$NAME" ] || refuse "no cron file called $NAME"
    DIFFER=()
    cmp -s "$REPO/deploy/unraid-main/cron/$NAME" "$CRON_DIR/$NAME" || DIFFER=("$NAME")
  else
    differing
  fi
  [ "${#DIFFER[@]}" != 0 ] || { note "the schedule is as it should be"; exit 0; }
  command -v update_cron >/dev/null 2>&1 || refuse "update_cron is not here: this is not an Unraid server"
  for name in "${DIFFER[@]}"; do
    note "$name, old (-) and new (+):"
    { diff <(grep -v '^#' "$CRON_DIR/$name" 2>/dev/null) <(grep -v '^#' "$REPO/deploy/unraid-main/cron/$name") || true; } |
      sed -nE 's/^</-/p; s/^>/+/p' >&2
  done
  agree "Use the new schedule?"
  kept="$STATE/cron-before/$(date -u +%Y%m%dT%H%M%SZ)"
  mkdir -p "$kept"
  for name in "${DIFFER[@]}"; do
    [ ! -f "$CRON_DIR/$name" ] || cp -p -- "$CRON_DIR/$name" "$kept/"
    cp -- "$REPO/deploy/unraid-main/cron/$name" "$CRON_DIR/$name.new"
    mv -f -- "$CRON_DIR/$name.new" "$CRON_DIR/$name"
  done
  update_cron
  note "DONE: ${DIFFER[*]}. The files before are in $kept"
}

main "$@"
exit
