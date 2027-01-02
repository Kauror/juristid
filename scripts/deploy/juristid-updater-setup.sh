#!/usr/bin/env bash
# Set the updater up on the Unraid server, once (docs/adr/0287, deploy/unraid-main/UPDATES.md).
#
#   juristid-updater-setup.sh             look, write the settings, make the signing key, start the schedule
#   juristid-updater-setup.sh --new-key   replace the signing key, and nothing else
#
# For the server's own web terminal. It installs no version, restarts nothing and opens nothing to the outside: afterwards
# the app can offer a new version, and an administrator presses there. Run again, it keeps what is already in place.
#
# The signing key is made here, in memory, shown once so that a person can paste it into GitHub, and then gone. The server
# keeps the public half only, so nobody who gets into the server can sign a version, and the key is in no backup.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"
umask 077
REPO="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
APP="$(dirname -- "$REPO")"
BACKUPS="${JURISTID_BACKUP_ROOT:-/mnt/user/backups/juristid-main}"
MONITOR="${JURISTID_MONITOR_NOTIFY:-/usr/local/emhttp/webGui/scripts/notify}"
MEMORY="${JURISTID_MEMORY_DIR:-/dev/shm}"
SETTINGS="$APP/config/update.env" SIGNERS="$APP/config/release-signers" STATE="$APP/update"
NAME=juristid-release-live
stop() { echo "STOPPED: $*" >&2; exit 1; }

case "$#-${1:-}" in 0-) NEW_KEY="" ;; 1---new-key) NEW_KEY=1 ;; *) sed -n '4,5p' "$SCRIPT_DIR/juristid-updater-setup.sh" >&2; exit 64 ;; esac

# -- 1. look, and change nothing

for tool in docker jq curl flock gzip sha256sum timeout ssh-keygen git; do
  command -v "$tool" >/dev/null 2>&1 || stop "$tool is not installed on this server"
done
[ -f "$APP/config/juristid.env" ] && [ -d "$BACKUPS" ] && [ -d "$MEMORY" ] ||
  stop "this is not the server: no settings at $APP/config, no backups at $BACKUPS, or no $MEMORY"
grep -q '^JURISTID_INSTANCE_ROLE=live$' "$APP/config/juristid.env" ||
  stop "JURISTID_INSTANCE_ROLE=live is not in $APP/config/juristid.env, and the updater would refuse every version"
[ ! -e "$STATE/journal" ] && [ ! -e "$STATE/NEEDS-A-PERSON" ] || stop "an update is unfinished in $STATE"
repository="$(git -C "$REPO" remote get-url origin | sed -nE 's#^(https://github\.com/|git@github\.com:)([A-Za-z0-9_.-]+/[A-Za-z0-9_-]+)(\.git)?$#\2#p')"
[ -n "$repository" ] || stop "the checkout at $REPO does not come from GitHub"
revision="$(docker exec juristid-main-web cat /app/GIT_SHA </dev/null | tr -d '\r\n')"
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] || stop "the running version does not say which one it is"

# -- 2. the signing key

if [ -n "$NEW_KEY" ] || [ ! -s "$SIGNERS" ]; then
  work="$(mktemp -d -p "$MEMORY")"
  trap 'rm -rf -- "$work"' EXIT
  ssh-keygen -q -t ed25519 -N '' -C "juristid release $(date -u +%F)" -f "$work/key"
  public="$NAME namespaces=\"$NAME\" $(cat "$work/key.pub")"
  cat >&2 <<TEXT

The signing key. Copy everything between the two lines, the words BEGIN and END too, and paste it at GitHub as the secret
RELEASE_SIGNING_KEY of BOTH environments, release-test and release-live. It is shown once. Put it nowhere else.

------------------------------------------------------------
$(cat "$work/key")
------------------------------------------------------------

TEXT
  printf 'Write "saved" when GitHub has it in both places: ' >&2
  read -r answer || true
  [ "$answer" = saved ] || stop "the key is gone and nothing was changed. Run this again for a new one"
  rm -rf -- "$work"
  printf '%s\n' "$public" >"$SIGNERS.new"
  mv -f -- "$SIGNERS.new" "$SIGNERS"
  printf '\033[2J\033[3J\033[H' >&2 # the key leaves the screen
  echo "the server believes this key from now on" >&2
fi

# -- 3. the settings, what runs now, a first run, the schedule

if [ -z "$NEW_KEY" ]; then
  # The command the monitor sends its messages with takes the same arguments.
  own="$(update_setting "$APP/config/monitor.env" MONITOR_NOTIFY 2>/dev/null)"
  [ -s "$SETTINGS" ] || {
    cat >"$SETTINGS.new" <<VALUES
# The updater's settings (docs/adr/0287). What each line means: deploy/linux-server/juristid-update.env.example.
UPDATE_KEY_CLASS=live
UPDATE_SIGNATURES=1
UPDATE_SIGNERS_FILE=$SIGNERS
UPDATE_REPOSITORY=$repository
UPDATE_COMPOSE_FILE=$REPO/deploy/unraid-main/compose.yml
UPDATE_DATA_ROOT=$APP
UPDATE_BACKUP_ROOT=$BACKUPS
UPDATE_MINIMUM_FREE_GIB=10
UPDATE_NIGHT_FROM=04:00
UPDATE_NIGHT_UNTIL=05:30
UPDATE_NOTIFY=${own:-$MONITOR}
VALUES
    mv -f -- "$SETTINGS.new" "$SETTINGS"
  }
  mkdir -p "$STATE"
  [ -s "$STATE/installed" ] || printf 'SEQUENCE=0\nREVISION=%s\n' "$revision" >"$STATE/installed"
  [ "$(sed -n 's/^REVISION=//p' "$STATE/installed")" = "$revision" ] ||
    stop "$STATE/installed names another version than the one that runs (${revision:0:12})"
  echo "the first look, which installs nothing:" >&2
  bash "$SCRIPT_DIR/juristid-update-tick.sh" --config "$SETTINGS" || stop "the updater is not happy with its settings (above); there is no schedule yet"
  bash "$SCRIPT_DIR/juristid-host-files.sh" --config "$SETTINGS" --cron juristid-update.cron --yes ||
    stop "the schedule was not set"
fi

cat <<TEXT

DONE. Send this line to the developers. It is the public half, and is no secret:

$(cat "$SIGNERS")
TEXT
