#!/usr/bin/env bash
# Generate the database-role SQL completely, then run it in ONE transaction
# (deploy/unraid-main/DATABASE-ROLE-CUTOVER.md; PR #792 review, P3-01).
#
# The procedure used to pipe a generator straight into psql:
#
#   … manage.py database_roles --print-bootstrap-sql … | $SU -1
#
# A generator that died half-way (a broken connection, an OOM kill, a Ctrl-C)
# still handed psql a valid PREFIX of the statements, which psql ran and
# committed as if it were the whole. Now the two halves are separate:
#
#   juristid-role-sql.sh generate OUT -- COMMAND…
#       runs COMMAND with stdout into OUT.partial (umask 077), and only when it
#       exits 0 AND its last line is the completion marker every generator
#       prints last (`-- juristid-sql: complete`, app/core/db_roles.py
#       SQL_COMPLETE_MARKER) renames it to OUT. Otherwise OUT.partial is
#       deleted, nothing exists to be run, exit 2.
#   juristid-role-sql.sh apply FILE…
#       refuses unless every FILE exists, is non-empty and ends with the marker;
#       then runs them, in order, as ONE transaction through $JURISTID_SU (the
#       bootstrap superuser over the db container's local socket), with
#       ON_ERROR_STOP, a lock timeout and a transaction timeout. Any failed
#       statement rolls back everything; exit 2. Prints counts, never SQL.
#   juristid-role-sql.sh cleanup DIR
#       deletes the staging directory's generated files and password files.
#
# Passwords never reach these files: the generators print SCRAM-SHA-256
# verifiers only (--passwords-stdin / --password-stdin), and the staging
# directory is mode 700, its files 600, deleted by `cleanup` at the end of the
# stage. Nothing here prints a statement, a verifier or a password.
set -euo pipefail

MARKER='-- juristid-sql: complete'
SU_DEFAULT='docker exec -i juristid-main-db psql -X -q -v ON_ERROR_STOP=1 -U juristid -d juristid'
SU="${JURISTID_SU:-$SU_DEFAULT}"

die() {
  echo "STOP: $*" >&2
  exit 2
}

complete_file() { # complete_file FILE — exists, non-empty, last non-blank line is the marker
  [ -s "$1" ] || return 1
  [ "$(sed '/^[[:space:]]*$/d' "$1" | tail -n 1)" = "$MARKER" ]
}

cmd_generate() {
  local out="${1:-}"
  [ -n "$out" ] && [ "${2:-}" = "--" ] || die "usage: generate OUT -- COMMAND…"
  shift 2
  [ "$#" -gt 0 ] || die "generate: no command"
  [ ! -e "$out" ] || die "generate: $out exists already; a stage's file is generated once (cleanup first)"
  local dir rc=0
  dir="$(dirname -- "$out")"
  [ -d "$dir" ] || die "generate: the staging directory $dir does not exist (mkdir -m 700 it)"
  (umask 077 && "$@" > "$out.partial") || rc=$?
  if [ "$rc" != 0 ]; then
    rm -f -- "$out.partial"
    die "generate: the generator exited $rc; nothing was kept, nothing can be applied"
  fi
  if ! complete_file "$out.partial"; then
    rm -f -- "$out.partial"
    die "generate: the output does not end with the completion marker (an interrupted or foreign generator); nothing was kept"
  fi
  mv -- "$out.partial" "$out" || die "generate: could not move $out.partial into place"
  echo "GENERATED $out ($(grep -c ';$' "$out") statement line(s), complete)"
}

cmd_apply() {
  [ "$#" -gt 0 ] || die "usage: apply FILE…"
  local f
  for f in "$@"; do
    case "$f" in *.partial) die "apply: $f is a partial file" ;; esac
    complete_file "$f" || die "apply: $f is missing, empty or incomplete (no completion marker); nothing was run"
  done
  local rc=0
  {
    echo "SET lock_timeout = '5s';"
    echo "SET transaction_timeout = '60s';"
    cat -- "$@"
  } | $SU -1 -f - > /dev/null || rc=$?
  [ "$rc" = 0 ] || die "apply: psql exited $rc; the whole transaction rolled back, nothing was changed"
  echo "APPLIED $# file(s) in one transaction"
}

cmd_cleanup() {
  local dir="${1:-}"
  [ -n "$dir" ] && [ -d "$dir" ] || die "usage: cleanup DIR (an existing staging directory)"
  find "$dir" -maxdepth 1 -type f \( -name '*.sql' -o -name '*.sql.partial' -o -name '*.pw' -o -name '*.env' \) -print -delete
  echo "CLEANED $dir"
}

case "${1:-}" in
  generate) shift; cmd_generate "$@" ;;
  apply) shift; cmd_apply "$@" ;;
  cleanup) shift; cmd_cleanup "$@" ;;
  *) die "usage: juristid-role-sql.sh generate OUT -- COMMAND… | apply FILE… | cleanup DIR" ;;
esac
