#!/usr/bin/env bash
# A stand-in for `docker`, for the disaster-recovery rehearsal on a host that
# has no Docker (a KOCORP Compute job). Installed on PATH as `docker`.
#
# SYNTHETIC REHEARSAL TOOLING. It exists so that the PRODUCTION scripts —
# juristid-backup.sh, juristid-verify-backup.sh, juristid-restore.sh and
# deploy/unraid-main/offhost-backup.sh — run unmodified, with the same
# arguments, while the few things they ask of Docker are done directly:
#
#   docker compose -p P -f F exec -T db CMD...    CMD runs here, against the job's
#                                                 PostgreSQL 18 (PGHOST/PGUSER/
#                                                 PGPASSWORD from DR_DB_*)
#   docker compose -p P -f F exec -T web sh -c S  S runs here, with /app/ read as
#                                                 $DR_APP_ROOT/ (only GIT_SHA is
#                                                 asked for)
#   docker compose -p P -f F cp SRC db:DST        cp SRC DST (the "container" is
#                                                 this filesystem)
#   docker run [--rm] [--env-file F] [-e K=V] [-v A:B[:ro]] IMAGE ARGS...
#                                                 IMAGE must be $DR_RESTIC_IMAGE;
#                                                 runs `restic ARGS` with F and
#                                                 the -e values as its only
#                                                 environment, each mount's
#                                                 container path B rewritten to
#                                                 the host path A in ARGS and in
#                                                 the environment values
#   docker image inspect ...                      exit 1 (no image on this host)
#
# What it does NOT reproduce, and the rehearsal says so in its report:
#   * `:ro` — a read-only mount cannot be enforced without a mount namespace;
#     the rehearsal proves the uploader changed nothing by hashing the backup
#     root before and after instead;
#   * container isolation, the container's own uid (root in `db`), the image's
#     pinned digest (the binary's sha256 stands in for it), Docker networks;
#   * snapshot paths: restic records the HOST path (A), where production's
#     container would record `/data`. The rehearsal restores with the host
#     path where OFFHOST-BACKUP.md §7 writes `/data`.
#
# Anything else is refused loudly: a script that starts asking Docker for
# something new must not be rehearsed against a guess.
#
# Every call is appended to $DR_SHIM_LOG, so the report can list exactly which
# Docker operations the production scripts made and how each was stood in for.

set -euo pipefail

log() { [ -z "${DR_SHIM_LOG:-}" ] || printf '%s\t%s\n' "$(date -u +%H:%M:%S)" "$*" >>"$DR_SHIM_LOG"; }
refuse() { echo "docker-shim: unsupported: $*" >&2; log "REFUSED $*"; exit 97; }

db_env() {
  export PGHOST="${DR_DB_HOST:?DR_DB_HOST}" PGPORT="${DR_DB_PORT:-5432}"
  export PGUSER="${DR_DB_USER:?DR_DB_USER}" PGPASSWORD="${DR_DB_PASSWORD:?DR_DB_PASSWORD}"
}

compose() {
  # Skip the project/file/env-file options; the shim serves one stack.
  while [ "$#" -gt 0 ]; do
    case "$1" in
      -p | -f | --env-file | --project-name | --file) shift 2 ;;
      *) break ;;
    esac
  done
  local verb="${1:-}"
  shift || true
  case "$verb" in
    exec)
      [ "${1:-}" = "-T" ] && shift
      local service="${1:-}"
      shift || true
      case "$service" in
        db)
          log "compose exec db $*"
          db_env
          exec "$@"
          ;;
        web)
          log "compose exec web $*"
          local args=() a
          for a in "$@"; do args+=("${a//\/app\//${DR_APP_ROOT:?DR_APP_ROOT}/}"); done
          exec "${args[@]}"
          ;;
        *) refuse "compose exec $service $*" ;;
      esac
      ;;
    cp)
      local source="$1" target="$2"
      case "$target" in
        db:*) log "compose cp $source -> ${target#db:}"; exec cp -- "$source" "${target#db:}" ;;
        *) refuse "compose cp $source $target" ;;
      esac
      ;;
    *) refuse "compose $verb $*" ;;
  esac
}

run() {
  local env_file="" envs=() mounts=() image=""
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --rm) shift ;;
      --env-file) env_file="$2"; shift 2 ;;
      -e) envs+=("$2"); shift 2 ;;
      -v) mounts+=("$2"); shift 2 ;;
      --network | --user | -w) shift 2 ;;
      -*) refuse "run option $1" ;;
      *) image="$1"; shift; break ;;
    esac
  done
  [ "$image" = "${DR_RESTIC_IMAGE:?DR_RESTIC_IMAGE}" ] || refuse "run image $image (only $DR_RESTIC_IMAGE is stood in for)"

  # container path -> host path, longest container path first
  local map=() m host container
  for m in "${mounts[@]}"; do
    host="${m%%:*}"
    container="${m#*:}"
    container="${container%:ro}"
    map+=("$container"$'\t'"$host")
  done
  rewrite() {
    local value="$1" pair
    for pair in "${map[@]}"; do
      local c="${pair%%$'\t'*}" h="${pair#*$'\t'}"
      if [ "$value" = "$c" ]; then value="$h"
      elif [ "${value#"$c"/}" != "$value" ]; then value="$h/${value#"$c"/}"
      elif [ "${value#*:"$c"}" != "$value" ] && [ "${value%%:*}" != "$value" ]; then
        # snapshot:subfolder (restic restore <id>:/data)
        value="${value%%:*}:$h${value#*:"$c"}"
      fi
    done
    printf '%s' "$value"
  }

  # The container's environment: the env file, then -e, nothing inherited
  # except what makes a process run at all.
  local environment=("PATH=$PATH" "HOME=${HOME:-/tmp}" "TMPDIR=${TMPDIR:-/tmp}")
  [ -z "${RESTIC_CACHE_DIR:-}" ] || environment+=("RESTIC_CACHE_DIR=$RESTIC_CACHE_DIR")
  if [ -n "$env_file" ]; then
    local line
    while IFS= read -r line || [ -n "$line" ]; do
      case "$line" in '' | '#'*) continue ;; esac
      environment+=("$line")
    done <"$env_file"
  fi
  local e
  for e in "${envs[@]}"; do environment+=("${e%%=*}=$(rewrite "${e#*=}")"); done

  local args=() a
  for a in "$@"; do args+=("$(rewrite "$a")"); done
  log "run restic ${args[*]}"
  exec env -i "${environment[@]}" restic "${args[@]}"
}

case "${1:-}" in
  compose) shift; compose "$@" ;;
  run) shift; run "$@" ;;
  image) log "image $*"; exit 1 ;;
  ps) log "ps $*"; exit 0 ;;
  *) refuse "$*" ;;
esac
