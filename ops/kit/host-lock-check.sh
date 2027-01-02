#!/bin/bash
# r108 host-lock check — WHO holds /tmp/juristid-host-lock, is that process alive, which script, since when; and, only on the
# owner's explicit request, the removal of a PROVABLY stale lock. Never clears a lock merely because it exists.
#
#   bash $REL/host-lock-check.sh                                   read-only report (the default; changes nothing)
#   bash $REL/host-lock-check.sh --clear-if-stale --reason "TEXT"  removes the lock ONLY when ALL hold:
#       1. the lock names an owner pid (file form: the kit's «… token=r96 MODE pid=N DATE»; directory form: owner/«owner=NAME pid=N DATE»);
#       2. that pid is gone (kill -0 fails and /proc/PID does not exist);
#       3. no d1 / d2 / rollback / backup / verify-backup / nightly-cycle / lovable-sync / update / host-files / restore / retention / export /
#          release-artifacts process runs (any pid but the script that asks: d1 runs this check itself);
#       4. the nightly cycle lock (/tmp/juristid-nightly-cycle.lock, flock) is free;
#       5. the lock is byte-for-byte the one just proven (device, inode, mtime, size and its owner line, before and after the proof).
#     The lock is MOVED (never deleted) to $RELEASES/host-lock-removed/<UTC time>/ and the removal is appended to
#     $RELEASES/host-lock-removals.log (time, operator, reason, the owner line, every proof). Anything else: nothing is touched.
# Exit: 0 no lock; 3 held by a LIVE owner; 4 the owner is gone and nothing runs (stale; removable with --clear-if-stale);
#       5 the owner is gone but a d1/d2/backup/cycle/sync process runs or the cycle lock is held (NOT removable: wait);
#       6 the owner cannot be read (a nameless directory = a claim in progress, or no pid): never removed by this script;
#       7 --clear-if-stale refused or failed (the reason is printed); 10 the lock was removed (logged); 2 usage.
# Paths can be pointed elsewhere for the self-test only: HOST_LOCK, CYCLE_LOCK, LOCK_LOG_DIR.
set -uo pipefail
LOCK="${HOST_LOCK:-/tmp/juristid-host-lock}"
CYCLE="${CYCLE_LOCK:-/tmp/juristid-nightly-cycle.lock}"
LOGDIR="${LOCK_LOG_DIR:-/mnt/user/appdata/juristid-main/releases}"
CLEAR=0; REASON=""
while [ $# -gt 0 ]; do
  case "$1" in
    --clear-if-stale) CLEAR=1; shift;;
    --reason) REASON="${2:-}"; shift 2;;
    *) echo "usage: $0 [--clear-if-stale --reason TEXT]"; exit 2;;
  esac
done
if [ "$CLEAR" = 1 ] && [ -z "$REASON" ]; then echo "usage: --clear-if-stale needs --reason \"why (who decided)\""; exit 2; fi
PATTERN='d1-gates\.sh|d2-migrate\.sh|d1-preflight-load-plan\.sh|d2-backup-swap\.sh|rollback-code-only\.sh|juristid-backup\.sh|juristid-verify-backup\.sh|juristid-nightly-cycle\.sh|juristid-lovable-sync|lovable_sync( |$)|juristid-(update|host-files|restore|retention|export|release-artifacts)\.sh'

identity() {  # the lock's identity: device:inode:mtime:size of the file that names the owner, then its line
  local f="$1"
  [ -f "$f" ] || return 1
  printf '%s|%s' "$(find "$f" -maxdepth 0 -type f -printf '%D:%i:%T@:%s' 2> /dev/null)" "$(cat -- "$f" 2> /dev/null)"
}
others() {  # every running process of the family except this script, the scripts that called it and those scripts' own subshells
  ps -eo pid=,ppid=,lstart=,args= 2> /dev/null | FAMILY="$PATTERN" awk -v me="$$" '
    { up[$1] = $2; line[$1] = $0; order[++n] = $1 }
    END {
      for (p = me; (p in up) && !(p in mine); p = up[p]) mine[p] = 1
      for (i = 1; i <= n; i++) {
        p = order[i]; text = line[p]
        if (text !~ ENVIRON["FAMILY"] || text ~ /host-lock-check\.sh/ || p in mine) continue
        if ((up[p] in mine) && line[up[p]] ~ ENVIRON["FAMILY"]) continue
        print text
      }
    }' || true
}
cycle_state() {  # free | held (owner line) | absent
  [ -e "$CYCLE" ] || { echo absent; return 0; }
  command -v flock > /dev/null 2>&1 || { echo "unknown (no flock)"; return 0; }
  if ( exec 6< "$CYCLE" && flock -n -s 6 && flock -n -x 6 ) 2> /dev/null; then echo free; else echo "held ($(head -1 "$CYCLE" 2> /dev/null))"; fi
}

echo "=== host-lock check $(date -u +%FT%TZ) on $(uname -n): $LOCK"
if [ ! -e "$LOCK" ] && [ ! -L "$LOCK" ]; then
  echo "no host lock: $LOCK does not exist"
  for x in "$LOCK".*; do [ -e "$x" ] && echo "  note: a side lock exists: $x ($(cat "$x/owner" "$x" 2> /dev/null | head -1))"; done
  echo "cycle lock: $(cycle_state)"
  exit 0
fi
if [ -L "$LOCK" ]; then echo "STATE: $LOCK is a symbolic link — never followed or removed here; Kaur decides"; exit 6; fi
if [ -d "$LOCK" ]; then form=directory; ofile="$LOCK/owner"; else form="file"; ofile="$LOCK"; fi
line="$(head -1 "$ofile" 2> /dev/null || true)"
echo "form: $form ($( [ "$form" = directory ] && echo 'the host scripts: backup, lovable-sync, release/restore tools' || echo 'a release kit: d1/d2/rollback'))"
echo "owner line: ${line:-<none>}"
echo "lock age: $(( ($(date +%s) - $(stat -c %Y "$LOCK" 2> /dev/null || date +%s)) / 60 )) min (mtime $(date -u -d "@$(stat -c %Y "$LOCK" 2> /dev/null || echo 0)" +%FT%TZ))"
pid="$(sed -nE 's/.*[ =]pid=([0-9]+).*/\1/p; s/^pid=([0-9]+).*/\1/p' <<<"$line" | head -1)"
since="$(grep -oE '20[0-9]{2}-[01][0-9]-[0-3][0-9]T[0-9:]{8}Z' <<<"$line" | tail -1)"
who="$(sed -nE 's/^owner=([^ ]+).*/\1/p' <<<"$line")"
mode="$(sed -nE 's/.* token=r96 ([^ ]+) pid=.*/\1/p' <<<"$line")"
echo "owner: ${who:-?}$( [ -n "$mode" ] && echo " (kit mode $mode)") pid ${pid:-?} since ${since:-?}"
if [ -z "$line" ] || [ -z "$pid" ]; then
  echo "STATE: the owner cannot be read ($( [ "$form" = directory ] && [ ! -e "$ofile" ] && echo 'a nameless directory: a claim is in progress' || echo 'no pid in the owner line')) — never removed by this script; Kaur decides"
  exit 6
fi
alive=0
if kill -0 "$pid" 2> /dev/null || [ -d "/proc/$pid" ]; then alive=1; fi
if [ "$alive" = 1 ]; then
  echo "owner process $pid: ALIVE — $(tr '\0' ' ' < "/proc/$pid/cmdline" 2> /dev/null | cut -c1-200) (started $(ps -o lstart= -p "$pid" 2> /dev/null | sed 's/^ *//'))"
else
  echo "owner process $pid: GONE (no such process)"
fi
run="$(others)"
cs="$(cycle_state)"
echo "release/backup/cycle/sync processes running now: $( [ -n "$run" ] && echo || echo none)"
[ -n "$run" ] && sed 's/^/  /' <<<"$run"
echo "cycle lock: $cs"
if [ "$alive" = 1 ]; then echo "STATE: HELD by a live process — leave it; wait for that run to end (its own STOP or END releases it)"; exit 3; fi
case "$cs" in free|absent) busy=0;; *) busy=1;; esac
[ -n "$run" ] && busy=1
if [ "$busy" = 1 ]; then echo "STATE: the owner is gone but a release/backup/cycle/sync process runs or the cycle lock is held — NOT removable now; wait and check again"; exit 5; fi
echo "STATE: STALE — the owner $pid is gone, nothing of the family runs, the cycle lock is $cs"
[ "$CLEAR" = 1 ] || { echo "(read-only; to remove it, on Kaur's decision: $0 --clear-if-stale --reason \"…\")"; exit 4; }

# ---- --clear-if-stale: prove again, move aside (never delete), log -------------------------------------------------------
proof1="$(identity "$ofile")" || { echo "REFUSED: the owner file vanished during the check — nothing touched"; exit 7; }
kill -0 "$pid" 2> /dev/null && { echo "REFUSED: pid $pid came back — nothing touched"; exit 7; }
[ -z "$(others)" ] || { echo "REFUSED: a family process started meanwhile — nothing touched"; exit 7; }
case "$(cycle_state)" in free|absent) ;; *) echo "REFUSED: the cycle lock was taken meanwhile — nothing touched"; exit 7;; esac
ts="$(date -u +%Y%m%dT%H%M%SZ)"; save="$LOGDIR/host-lock-removed/$ts"
mkdir -p "$save" || { echo "REFUSED: cannot create $save — nothing touched"; exit 7; }
if [ "$form" = file ]; then
  mv -- "$LOCK" "$save/juristid-host-lock" || { echo "FAILED: could not move $LOCK aside — nothing removed"; exit 7; }
  got="$(identity "$save/juristid-host-lock")"
  if [ "$got" != "$proof1" ]; then
    ln -- "$save/juristid-host-lock" "$LOCK" 2> /dev/null && echo "the file moved was not the one proven — put back (link); nothing removed" || echo "the file moved was not the one proven and could not be put back: it is at $save/juristid-host-lock — Kaur decides"
    exit 7
  fi
else
  mv -- "$ofile" "$save/owner" || { echo "FAILED: could not move the owner file aside — nothing removed"; exit 7; }
  got="$(identity "$save/owner")"
  if [ "$got" != "$proof1" ]; then
    ln -- "$save/owner" "$ofile" 2> /dev/null && echo "the owner file moved was not the one proven — put back (link); nothing removed" || echo "the owner file moved was not the one proven and could not be put back: it is at $save/owner — Kaur decides"
    exit 7
  fi
  rmdir -- "$LOCK" 2> /dev/null || { ln -- "$save/owner" "$ofile" 2> /dev/null; echo "FAILED: $LOCK holds more than the owner file — the owner file was put back; nothing removed"; exit 7; }
fi
{
  echo "$(date -u +%FT%TZ) REMOVED $LOCK ($form) by ${SUDO_USER:-${USER:-root}}@$(uname -n); reason: $REASON"
  echo "  owner line: $line"
  echo "  proofs: pid $pid gone; no family process; cycle lock free/absent; identity unchanged [$proof1]; saved in $save"
} >> "$LOGDIR/host-lock-removals.log"
tail -3 "$LOGDIR/host-lock-removals.log"
echo "REMOVED: $LOCK moved to $save (logged in $LOGDIR/host-lock-removals.log)"
exit 10
