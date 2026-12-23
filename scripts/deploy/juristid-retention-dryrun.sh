#!/usr/bin/env bash
#
# What would a retention policy keep, free and cost? A DRY RUN: it reads a
# backup root's set names, manifests, membership inventories and pool file
# sizes, and PRINTS. It deletes nothing, writes nothing (no temporary file
# either), changes no mode, and takes no lock — so it can run beside a backup.
#
# The policy in force is a week, then one a week for a month (docs/adr/0267,
# juristid-retention.sh, which has its own dry run). This stays for comparing other policies, so that the owner
# can change the decision with numbers: for each candidate policy, which sets stay,
# how much of `sets/` that frees, which shared-pool objects would then be named
# by no kept set (and so could be reclaimed by a separate, reviewed step), and
# which points in time stay restorable.
#
# WHY THE POOLS MATTER MORE THAN THE SETS
#
# A set is a dump plus membership; the bytes of its evidence and page XML live
# once in the shared pools (scripts/deploy/juristid-backup.sh, LAYOUT). Deleting
# a set frees its dump and nothing in the pools. An object becomes reclaimable
# only when NO kept set names it — and deleting it is then a second decision,
# because a pool object is the only copy of a removed Teema's document once
# every set that named it is gone. This script reports both and does neither.
#
# Paths and names never appear in the output: counts, bytes and set stamps only
# (set stamps are UTC timestamps, not business data).
#
# POLICIES
#   keep-all                 no retention
#   gfs-14d-8w-12m           newest set of each of the last 14 days that have one,
#                            of each of the last 8 ISO weeks, of each of the last
#                            12 months (restic's --keep-daily/weekly/monthly)
#   gfs-14d-8w-12m+releases  the same, plus every release set
#   30d                      every set from the last 30 days
#   30d+releases             the same, plus every release set
#   90d                      every set from the last 90 days
# A RELEASE SET is the first and the last set taken under each
# application_revision: the first restore point of a release and the rollback
# point taken just before the next one.
#
# The windows are measured back from the newest set (or --now), so the same
# metadata gives the same answer whenever it is run.
#
# Usage:
#   juristid-retention-dryrun.sh --backup-root DIR [--now YYYYmmddTHHMMSSZ] [--list POLICY]
#
#   --list POLICY  also print every set with keep/drop under that policy

set -euo pipefail

BACKUP_ROOT=""
NOW=""
LIST=""

usage() { sed -n '/^# Usage:/,/^$/p' "$0" | sed 's/^# \{0,1\}//'; }
die() { echo "juristid-retention-dryrun: $*" >&2; exit 2; }

while [ $# -gt 0 ]; do
  case "$1" in
    --backup-root) BACKUP_ROOT="${2:-}"; shift 2 ;;
    --now) NOW="${2:-}"; shift 2 ;;
    --list) LIST="${2:-}"; shift 2 ;;
    -h | --help) usage; exit 0 ;;
    *) usage >&2; die "unknown argument '$1'" ;;
  esac
done
[ -n "$BACKUP_ROOT" ] || { usage >&2; die "--backup-root is required"; }
[ -d "$BACKUP_ROOT/sets" ] || die "$BACKUP_ROOT/sets is not a directory"
case "$LIST" in "" | keep-all | gfs-14d-8w-12m | gfs-14d-8w-12m+releases | 30d | 30d+releases | 90d) ;; *) die "--list takes a policy name, not '$LIST'" ;; esac
command -v gawk >/dev/null 2>&1 || die "gawk is required (NUL-delimited records, strftime in UTC)"
case "$NOW" in "" | [0-9][0-9][0-9][0-9][01][0-9][0-3][0-9]T[0-2][0-9][0-5][0-9][0-5][0-9]Z) ;; *) die "--now must look like 20261204T000000Z" ;; esac

# One NUL-delimited stream, tab-separated fields:
#   P <tree>/<path> <size>                    a pool object
#   S <stamp> <revision> <set bytes> <mv>     a finished set
#   M <stamp> <tree>/<path>                   a member of that set
emit() {
  local tree set stamp revision bytes version
  for tree in evidence legacy-source; do
    [ -d "$BACKUP_ROOT/$tree" ] || continue
    find "$BACKUP_ROOT/$tree" -type f -printf "P\t$tree/%P\t%s\0"
  done
  for set in "$BACKUP_ROOT"/sets/*/; do
    set="${set%/}"
    stamp="${set##*/}"
    case "$stamp" in *.partial) continue ;; esac
    [ -f "$set/manifest.json" ] || continue
    revision="$(sed -n 's/^  "application_revision": "\(.*\)",$/\1/p' "$set/manifest.json" | head -n 1)"
    version="$(sed -n 's/^  "manifest_version": \([0-9]*\),$/\1/p' "$set/manifest.json" | head -n 1)"
    bytes="$(find "$set" -maxdepth 1 -type f -printf '%s\n' | gawk '{ s += $1 } END { print s + 0 }')"
    printf 'S\t%s\t%s\t%s\t%s\0' "$stamp" "${revision:-unknown}" "$bytes" "${version:-1}"
    for tree in evidence legacy-source; do
      [ -f "$set/$tree.files0" ] || continue
      gawk -v RS='\0' -v ORS='\0' -v prefix="M	$stamp	$tree/" 'length($0) { print prefix $0 }' "$set/$tree.files0"
    done
  done
}

emit | gawk -v RS='\0' -F'\t' -v now_arg="$NOW" -v list="$LIST" '
function epoch(stamp) {
  return mktime(substr(stamp,1,4) " " substr(stamp,5,2) " " substr(stamp,7,2) " " substr(stamp,10,2) " " substr(stamp,12,2) " " substr(stamp,14,2), 1)
}
function gib(b) { return sprintf("%.2f GiB", b / 1073741824) }
function mib(b) { return sprintf("%.1f MiB", b / 1048576) }
$1 == "P" { size[$2] = $3; pool_n++; pool_b += $3; if ($2 ~ /^evidence\//) { ev_n++; ev_b += $3 } else { ls_n++; ls_b += $3 } ; next }
$1 == "S" { n++; stamp[n] = $2; rev[$2] = $3; sbytes[$2] = $4; mv[$2] = $5; idx[$2] = n; next }
$1 == "M" { members[$2]++; who[$3] = who[$3] " " idx[$2]; next }
END {
  if (n == 0) { print "no finished sets under sets/"; exit 1 }
  # Sets arrive in glob order, which is stamp order; sort anyway.
  for (i = 1; i <= n; i++) order[i] = stamp[i]
  asort(order)
  for (i = 1; i <= n; i++) { s = order[i]; pos[s] = i; t[s] = epoch(s); set_total += sbytes[s] }
  newest = order[n]
  now = (now_arg != "" ? epoch(now_arg) : t[newest])

  # release sets: first and last set of each revision run
  for (i = 1; i <= n; i++) {
    s = order[i]
    if (i == 1 || rev[order[i-1]] != rev[s]) release[s] = 1
    if (i == n || rev[order[i+1]] != rev[s]) release[s] = 1
    if (!(rev[s] in seenrev)) { seenrev[rev[s]] = 1; revisions++ }
  }
  for (s in release) release_n++

  npol = split("keep-all gfs-14d-8w-12m gfs-14d-8w-12m+releases 30d 30d+releases 90d", pol, " ")
  for (p = 1; p <= npol; p++) {
    name = pol[p]
    delete keep
    if (name == "keep-all") { for (i = 1; i <= n; i++) keep[order[i]] = 1 }
    else {
      if (name ~ /\+releases$/) for (s in release) keep[s] = 1
      if (name ~ /^[0-9]+d/) { days = name + 0; for (i = 1; i <= n; i++) if (now - t[order[i]] <= days * 86400) keep[order[i]] = 1 }
      else {
        nd = 14; nw = 8; nm = 12
        delete dseen; delete wseen; delete mseen; dc = wc = mc = 0
        for (i = n; i >= 1; i--) {
          s = order[i]
          d = strftime("%Y-%m-%d", t[s], 1); w = strftime("%G-W%V", t[s], 1); m = strftime("%Y-%m", t[s], 1)
          if (!(d in dseen) && dc < nd) { dseen[d] = 1; dc++; keep[s] = 1 }
          if (!(w in wseen) && wc < nw) { wseen[w] = 1; wc++; keep[s] = 1 }
          if (!(m in mseen) && mc < nm) { mseen[m] = 1; mc++; keep[s] = 1 }
        }
      }
    }
    kept = 0; kept_b = 0; oldest = ""; r7 = r30 = r90 = 0; delete krev
    for (i = 1; i <= n; i++) {
      s = order[i]
      if (s in keep) {
        kept++; kept_b += sbytes[s]; if (oldest == "") oldest = s; krev[rev[s]] = 1
        age = now - t[s]; if (age <= 7*86400) r7++; if (age <= 30*86400) r30++; if (age <= 90*86400) r90++
      }
    }
    krevs = 0; for (r in krev) krevs++
    # pool objects named by no kept set
    named_n = named_b = orphan_n = orphan_b = new_orphan_n = new_orphan_b = 0
    for (o in size) {
      held = 0
      if (o in who) {
        k = split(substr(who[o], 2), list_idx, " ")
        for (j = 1; j <= k; j++) if (stamp[list_idx[j]] in keep) { held = 1; break }
      }
      if (held) { named_n++; named_b += size[o] }
      else {
        orphan_n++; orphan_b += size[o]
        if (o in who) { new_orphan_n++; new_orphan_b += size[o] }
      }
    }
    printf "\n== %s\n", name
    printf "  sets kept            %d of %d (%s of %s in sets/); dropped %d, freeing %s\n", kept, n, mib(kept_b), mib(set_total), n - kept, mib(set_total - kept_b)
    printf "  restore points       oldest %s; %d in the last 7 days, %d in 30, %d in 90\n", oldest, r7, r30, r90
    printf "  revisions restorable %d of %d application revisions keep at least one set\n", krevs, revisions
    printf "  pool objects named   %d (%s) by at least one kept set\n", named_n, gib(named_b)
    printf "  pool objects named   %d (%s) by NO kept set — of which %d (%s) because this policy dropped the only sets naming them\n", orphan_n, gib(orphan_b), new_orphan_n, gib(new_orphan_b)
    printf "  if those were reclaimed (a separate decision): backup root %s -> %s\n", gib(set_total + pool_b), gib(kept_b + named_b)
    if (name == list) {
      for (i = 1; i <= n; i++) { s = order[i]; printf "    %s  %s  %s%s\n", s, (s in keep ? "keep" : "drop"), substr(rev[s],1,12), (s in release ? "  release" : "") }
    }
  }
  printf "\n== the backup root as it is\n"
  printf "  sets                 %d, %s (dumps, manifests, checksums, inventories); oldest %s, newest %s\n", n, mib(set_total), order[1], newest
  printf "  evidence pool        %d objects, %s\n", ev_n, gib(ev_b)
  printf "  page-XML pool        %d objects, %s\n", ls_n, mib(ls_b)
  printf "  release sets         %d (first and last set of each of %d revisions)\n", release_n, revisions
  mn = 0; for (s in members) if (members[s] > 0) mn++
  printf "  membership           %d sets carry an inventory; newest set names %d objects\n", mn, members[newest] + 0
  printf "\nNothing was changed. This is a dry run; it never deletes, and no policy is implied by running it.\n"
}'
