#!/usr/bin/env bash
#
# How long Juristid's backups and releases are kept (docs/adr/0267, the owner's
# decisions of 23.12.2026). A DRY RUN unless --apply is given.
#
#   backup sets and nightly database dumps
#     the last 7 days     every one
#     days 8 to 30        the newest verified one of each ISO week (UTC)
#     older               none
#   release folders       the last 7 days
#
# The one kept for a week is the newest verified of the WHOLE week, whether or
# not it is a week old yet, so every night's run picks the same one once the
# week is over. A week in which nothing was verified keeps its newest.
#
# WHAT IT MAY DELETE, and nothing else
#
#   * `<backup-root>/sets/<YYYYmmddTHHMMSSZ>` — a finished set, by its exact name;
#     its age is that name;
#   * `<data-root>/releases/<12 hex>` (also `<12 hex>.<suffix>`, a stopped
#     attempt) — a release kit with its image archive; its age is the newest
#     modification inside it;
#   * `<data-root>/releases/release-manifest-<12 hex>.txt`;
#   * `<dump-dir>/juristid-main-db-juristid-<stamp>.sql.gz` and the `-globals-` file
#     of the same stamp, when --dump-dir is given. A host job shared with other
#     applications writes them (deploy/unraid-main/RECOVERY.md); only its Juristid
#     folder is ever named here.
#
# Any other name is left alone and only counted: `….partial` runs, one-off
# operation folders, the byte pools (`evidence`, `legacy-source`), fingerprints,
# reports. The pools are not dated copies: they are the documents' second copy and
# every kept set restores from them (deploy/unraid-main/RECOVERY.md).
#
# WHAT IS KEPT WHATEVER ITS AGE
#
#   * the newest KEEP_VERIFIED verified sets, and as many dumps, so a month of
#     failed backups never empties the folder;
#   * every release whose image a Juristid container runs or Docker still holds;
#   * every release and every set the running release's kit names (release.env,
#     FRESH_SET.env, rollback*.sh), and the sets those releases' kits name;
#   * the newest KEEP_RELEASES release kits;
#   * any set or release folder a person put a file named KEEP in;
#   * the release manifest of every release kept above.
#
# WHEN IT DELETES NOTHING AT ALL (exit 1)
#
#   * the newest set carries no valid VERIFIED-L2 proof, or its files no longer
#     hash to its SHA256SUMS (read again before every --apply);
#   * the newest dump does not read to pg_dump's own last line;
#   * the newest set or dump is dated in the future (the clock is wrong);
#   * Docker does not answer, or no Juristid release is running;
#   * a root, `sets`, `releases` or the dump folder is a symlink.
#
# A set is renamed to `<stamp>.deleting` before it is removed, so an interrupted
# run never leaves something that looks like a backup; the next --apply finishes it.
#
# Usage:
#   juristid-retention.sh --backup-root DIR --data-root DIR [--dump-dir DIR]
#                         [--apply --log FILE] [--now YYYYmmddTHHMMSSZ]
#
# EXIT STATUS: 0 done; 1 refused or failed; 3 the host lock is held (try later).

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

readonly KEEP_DAYS=7
readonly WEEKLY_DAYS=30
readonly KEEP_VERIFIED=3
readonly KEEP_RELEASES=2
readonly IMAGE_REPO="juristid-main-web"
readonly STAMP_RE='^[0-9]{8}T[0-9]{6}Z$'
readonly KIT_RE='^[0-9a-f]{12}(\.[A-Za-z0-9][A-Za-z0-9-]*)?$'
readonly DUMP_PREFIX="juristid-main-db-juristid-"
readonly GLOBALS_PREFIX="juristid-main-db-globals-"
readonly MANIFEST_RE='^release-manifest-[0-9a-f]{12}\.txt$'

BACKUP_ROOT=""
DATA_ROOT=""
DUMP_DIR=""
LOG=""
NOW=""
APPLY=0

usage() { sed -n '/^# Usage:/,/^$/p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --backup-root) BACKUP_ROOT="${2:?}"; shift 2 ;;
    --data-root) DATA_ROOT="${2:?}"; shift 2 ;;
    --dump-dir) DUMP_DIR="${2:?}"; shift 2 ;;
    --log) LOG="${2:?}"; shift 2 ;;
    --now) NOW="${2:?}"; shift 2 ;;
    --apply) APPLY=1; shift ;;
    -h | --help) usage; exit 0 ;;
    *) usage >&2; die "unknown argument: $1" ;;
  esac
done
[ -n "$BACKUP_ROOT" ] && [ -n "$DATA_ROOT" ] || { usage >&2; die "--backup-root and --data-root are required"; }
[ "$APPLY" -eq 0 ] || [ -n "$LOG" ] || die "--apply needs --log FILE"
require_command docker "the running release is protected"
require_command sha256sum "the newest set is read again"

for dir in "$BACKUP_ROOT" "$BACKUP_ROOT/sets" "$DATA_ROOT" "$DATA_ROOT/releases" ${DUMP_DIR:+"$DUMP_DIR"}; do
  [ -L "$dir" ] && die "refusing: $dir is a symlink"
  require_directory "$dir" "retention root"
done
SETS="$(cd -- "$BACKUP_ROOT/sets" && pwd -P)"
RELEASES="$(cd -- "$DATA_ROOT/releases" && pwd -P)"
[ -z "$DUMP_DIR" ] || DUMP_DIR="$(cd -- "$DUMP_DIR" && pwd -P)"

stamp_epoch() {
  date -u -d "${1:0:4}-${1:4:2}-${1:6:2} ${1:9:2}:${1:11:2}:${1:13:2}" +%s
}
if [ -n "$NOW" ]; then
  [[ "$NOW" =~ $STAMP_RE ]] || die "--now must look like 20261223T000000Z"
  now_epoch="$(stamp_epoch "$NOW")" || die "--now is not a time: $NOW"
else
  now_epoch="$(date -u +%s)"
fi
cut_epoch=$((now_epoch - KEEP_DAYS * 86400))
cut_stamp="$(date -u -d "@$cut_epoch" +%Y%m%dT%H%M%SZ)"
end_stamp="$(date -u -d "@$((now_epoch - WEEKLY_DAYS * 86400))" +%Y%m%dT%H%M%SZ)"
now_stamp="$(date -u -d "@$now_epoch" +%Y%m%dT%H%M%SZ)"

if [ "$APPLY" -eq 1 ]; then
  take_host_lock "retention" || { note "the host lock is held: $(host_lock_owner); nothing deleted"; exit 3; }
  trap release_host_lock EXIT
fi

# -- sets ----------------------------------------------------------------------

# The proof is this set's own: its name, level 2, and the dump SHA256SUMS lists.
is_verified() {
  local set_dir="$SETS/$1" sha
  [ -f "$set_dir/VERIFIED-L2" ] && [ ! -L "$set_dir/VERIFIED-L2" ] && [ -f "$set_dir/SHA256SUMS" ] || return 1
  grep -qx "set=$1" "$set_dir/VERIFIED-L2" && grep -qx "level=2" "$set_dir/VERIFIED-L2" || return 1
  sha="$(sed -n 's/^database_sha256=\([0-9a-f]\{64\}\)$/\1/p' "$set_dir/VERIFIED-L2")"
  [ -n "$sha" ] && grep -qE "^$sha [ *](\./)?database\.dump$" "$set_dir/SHA256SUMS"
}

all_sets=()
other_sets=0
unfinished=()
for path in "$SETS"/*; do
  [ -e "$path" ] || [ -L "$path" ] || continue
  name="${path##*/}"
  if [ -d "$path" ] && [ ! -L "$path" ] && [[ "$name" =~ $STAMP_RE ]]; then
    all_sets+=("$name") # glob order is stamp order
  elif [ -d "$path" ] && [ ! -L "$path" ] && [[ "$name" =~ ^[0-9]{8}T[0-9]{6}Z\.deleting$ ]]; then
    unfinished+=("$name")
  else
    other_sets=$((other_sets + 1))
  fi
done
[ "${#all_sets[@]}" -gt 0 ] || die "refusing: no finished set under $SETS"
newest="${all_sets[${#all_sets[@]} - 1]}"
[[ ! "$newest" > "$now_stamp" ]] || die "refusing: the newest set ($newest) is dated after now ($now_stamp)"
is_verified "$newest" || die "refusing: the newest set ($newest) is not verified; nothing deleted"
if [ "$APPLY" -eq 1 ]; then
  (cd -- "$SETS/$newest" && sha256sum --status -c SHA256SUMS) \
    || die "refusing: the newest set ($newest) no longer hashes to its SHA256SUMS; nothing deleted"
fi

# -- dumps ---------------------------------------------------------------------

# A dump reads to the end when gzip accepts all of it and pg_dump's last line is there.
declare -A dump_read=()
dump_reads() {
  if [ -z "${dump_read[$1]:-}" ]; then
    dump_read[$1]=no
    if zcat -- "$DUMP_DIR/$DUMP_PREFIX$1.sql.gz" 2>/dev/null | tail -n 5 \
      | grep "PostgreSQL database dump complete" >/dev/null; then dump_read[$1]=yes; fi
  fi
  [ "${dump_read[$1]}" = yes ]
}

all_dumps=()
if [ -n "$DUMP_DIR" ]; then
  for path in "$DUMP_DIR/$DUMP_PREFIX"*.sql.gz; do
    [ -f "$path" ] && [ ! -L "$path" ] || continue
    name="${path##*/"$DUMP_PREFIX"}"
    name="${name%.sql.gz}"
    if [[ "$name" =~ $STAMP_RE ]]; then all_dumps+=("$name"); fi
  done
fi
if [ "${#all_dumps[@]}" -gt 0 ]; then
  newest_dump="${all_dumps[${#all_dumps[@]} - 1]}"
  [[ ! "$newest_dump" > "$now_stamp" ]] || die "refusing: the newest dump ($newest_dump) is dated after now ($now_stamp)"
  dump_reads "$newest_dump" || die "refusing: the newest dump ($newest_dump) does not read to its end; nothing deleted"
fi

# -- what the running release needs --------------------------------------------

images="$(docker ps -a --format '{{.Image}}')" || die "refusing: docker ps failed"
running="$(docker ps --format '{{.Image}}')" || die "refusing: docker ps failed"
present="$(docker images "$IMAGE_REPO" --format '{{.Tag}}')" || die "refusing: docker images failed"
tags_of() { sed -nE "s#^${IMAGE_REPO}:([0-9a-f]{12})[0-9a-f]*\$#\\1#p" <<<"$1" | sort -u; }
running_tags="$(tags_of "$running")"
[ -n "$running_tags" ] || die "refusing: no running $IMAGE_REPO container, so the current release is unknown"

# The text of the files in which a kit names its set and its way back.
kit_text() {
  local file
  for file in "$RELEASES/$1"/release.env "$RELEASES/$1"/FRESH_SET.env "$RELEASES/$1"/rollback*.sh; do
    if [ -f "$file" ] && [ ! -L "$file" ]; then cat -- "$file"; fi
  done
}
in_text() { { grep -oE "$1" || true; } | sort -u; }

kept_tags="$running_tags"$'\n'"$(tags_of "$images")"$'\n'"$(sed -nE 's/^([0-9a-f]{12})[0-9a-f]*$/\1/p' <<<"$present")"
needed="$running_tags"
for tag in $running_tags; do
  needed="$needed"$'\n'"$(kit_text "$tag" | in_text '[0-9a-f]{12,40}' | cut -c1-12)"
done
kept_tags="$kept_tags"$'\n'"$needed"
needed_sets=""
for tag in $(sort -u <<<"$needed"); do
  needed_sets="$needed_sets"$'\n'"$(kit_text "$tag" | in_text '[0-9]{8}T[0-9]{6}Z')"
done

# -- the decision --------------------------------------------------------------

week_of() { date -u -d "${1:0:4}-${1:4:2}-${1:6:2}" +%G-W%V; }

# choose_doomed CHECK STAMP... (oldest first) → the stamps to delete, in `doomed`.
# CHECK answers whether one stamp is verified. Stamps in needed_sets stay.
doomed=()
choose_doomed() {
  local check="$1" i name week verified_seen=0
  local -A pick=() fallback=()
  local -a aged=()
  shift
  local -a stamps=("$@")
  doomed=()
  for ((i = ${#stamps[@]} - 1; i >= 0; i--)); do
    name="${stamps[i]}"
    week="$(week_of "$name")"
    [ -n "${fallback[$week]:-}" ] || fallback[$week]="$name"
    if [ -z "${pick[$week]:-}" ] || [ "$verified_seen" -lt "$KEEP_VERIFIED" ]; then
      if "$check" "$name"; then
        [ -n "${pick[$week]:-}" ] || pick[$week]="$name"
        if [ "$verified_seen" -lt "$KEEP_VERIFIED" ]; then
          verified_seen=$((verified_seen + 1))
          continue
        fi
      fi
    fi
    # Until enough verified ones are found, nothing older has been replaced.
    [ "$verified_seen" -ge "$KEEP_VERIFIED" ] || continue
    if [[ "$name" < "$cut_stamp" ]]; then aged+=("$name"); fi
  done
  for name in ${aged[@]+"${aged[@]}"}; do
    if grep -qxF "$name" <<<"$needed_sets"; then continue; fi
    if [ "$check" = is_verified ] && [ -e "$SETS/$name/KEEP" ]; then continue; fi
    week="$(week_of "$name")"
    if [[ ! "$name" < "$end_stamp" ]] && [ "${pick[$week]:-${fallback[$week]}}" = "$name" ]; then continue; fi
    doomed+=("$name")
  done
}

choose_doomed is_verified "${all_sets[@]}"
doomed_sets=(${doomed[@]+"${doomed[@]}"})
doomed_dumps=()
if [ "${#all_dumps[@]}" -gt 0 ]; then
  choose_doomed dump_reads "${all_dumps[@]}"
  doomed_dumps=(${doomed[@]+"${doomed[@]}"})
fi

doomed_releases=()
kits=0
other_releases=0
kit_ages="$(
  for path in "$RELEASES"/*; do
    [ -e "$path" ] && [ ! -L "$path" ] || continue
    name="${path##*/}"
    if { [ -d "$path" ] && [[ "$name" =~ $KIT_RE ]]; } || { [ -f "$path" ] && [[ "$name" =~ $MANIFEST_RE ]]; }; then
      newest_inside="$(find "$path" -printf '%T@\n' | sort -rn | sed -n '1s/\..*//p')"
      printf '%s\t%s\n' "$newest_inside" "$name"
    fi
  done | sort -rn
)"
# The newest kits and those marked KEEP join the protected tags, so that a kit and
# its release-manifest-<tag>.txt are always kept or deleted by the same rule.
newest_kits=0
while IFS=$'\t' read -r mtime name; do
  [[ "$name" =~ $KIT_RE ]] || continue
  newest_kits=$((newest_kits + 1))
  if [ "$newest_kits" -le "$KEEP_RELEASES" ] || [ -e "$RELEASES/$name/KEEP" ]; then
    kept_tags="$kept_tags"$'\n'"${name:0:12}"
  fi
done <<<"$kit_ages"
while IFS=$'\t' read -r mtime name; do
  [ -n "$name" ] || continue
  kits=$((kits + 1))
  tag="${name#release-manifest-}"
  if grep -qxF "${tag:0:12}" <<<"$kept_tags"; then continue; fi
  [ "$mtime" -lt "$cut_epoch" ] || continue
  doomed_releases+=("$name")
done <<<"$kit_ages"
entries="$(find "$RELEASES" -mindepth 1 -maxdepth 1 | wc -l)"
other_releases=$((entries - kits))

# -- report, delete ------------------------------------------------------------

kib_of() { du -sk -- "$1" | cut -f1; }
total=0
record() {
  # stamp, what happened, KiB, path — one line per path deleted.
  if [ "$APPLY" -eq 1 ]; then
    printf '%s\tDELETED\t%s\t%s\n' "$(date -u +%FT%TZ)" "$1" "$2" >>"$LOG"
  else
    printf 'would delete\t%s KiB\t%s\n' "$1" "$2"
  fi
  total=$((total + $1))
}

if [ "$APPLY" -eq 1 ]; then
  : >>"$LOG" || die "refusing: cannot write the log $LOG"
fi
for name in ${unfinished[@]+"${unfinished[@]}"}; do
  size="$(kib_of "$SETS/$name")"
  if [ "$APPLY" -eq 1 ]; then rm -rf --one-file-system -- "${SETS:?}/$name"; fi
  record "$size" "$SETS/$name"
done
for name in ${doomed_sets[@]+"${doomed_sets[@]}"}; do
  [[ "$name" =~ $STAMP_RE ]] || die "refusing: not a set name: $name"
  size="$(kib_of "$SETS/$name")"
  if [ "$APPLY" -eq 1 ]; then
    mv -T -- "$SETS/$name" "$SETS/$name.deleting"
    rm -rf --one-file-system -- "${SETS:?}/$name.deleting"
  fi
  record "$size" "$SETS/$name"
done
for name in ${doomed_dumps[@]+"${doomed_dumps[@]}"}; do
  [[ "$name" =~ $STAMP_RE ]] || die "refusing: not a dump stamp: $name"
  for path in "$DUMP_DIR/$DUMP_PREFIX$name.sql.gz" "$DUMP_DIR/$GLOBALS_PREFIX$name.sql.gz"; do
    [ -f "$path" ] && [ ! -L "$path" ] || continue
    size="$(kib_of "$path")"
    if [ "$APPLY" -eq 1 ]; then rm -f -- "$path"; fi
    record "$size" "$path"
  done
done
for name in ${doomed_releases[@]+"${doomed_releases[@]}"}; do
  [[ "$name" =~ $KIT_RE || "$name" =~ $MANIFEST_RE ]] || die "refusing: not a release name: $name"
  size="$(kib_of "$RELEASES/$name")"
  if [ "$APPLY" -eq 1 ]; then rm -rf --one-file-system -- "${RELEASES:?}/$name"; fi
  record "$size" "$RELEASES/$name"
done

verb="would delete"
[ "$APPLY" -eq 0 ] || verb="deleted"
note "retention: every one since $cut_stamp, then one a week since $end_stamp"
note "$verb ${#doomed_sets[@]} of ${#all_sets[@]} sets, ${#doomed_dumps[@]} of ${#all_dumps[@]} database dumps and ${#doomed_releases[@]} of $kits release folders, $((total / 1024)) MiB"
note "newest set $newest verified; left alone by name: $other_sets in sets/, $other_releases in releases/"
