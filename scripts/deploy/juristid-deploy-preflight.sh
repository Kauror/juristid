#!/usr/bin/env bash
#
# Everything that has to be true before a deployment starts, checked without
# changing any of it.
#
# WHY AN EXPLICIT TARGET SHA
#
# The old instruction was `git pull`. What that deploys is whatever `main` has
# become since the person decided to deploy — which on a repository several
# agents push to is frequently not the commit that was reviewed. The reviewed
# thing is a commit, so the deployment takes a commit, in full, and refuses an
# abbreviation because two commits can share a prefix and the resolution is
# silent.
#
# WHY THIS DOES NOT MOVE THE CHECKOUT
#
# A preflight that mutates what it is inspecting cannot be run twice, and cannot
# be run by somebody who is only asking whether they are ready. So it verifies
# and prints the commands; the operator runs them.
#
# WHY A DIRTY CHECKOUT STOPS EVERYTHING
#
# Unexpected local changes in a production checkout mean somebody edited
# something on the server, and the only safe response is to find out what and
# why. `git reset --hard` and `git clean -fd` would delete the evidence of
# whatever was going on — a fix applied in an emergency and never committed, a
# half-finished investigation, a file somebody put there for a reason. This
# script prints the paths and stops. It never cleans, resets, stashes or
# checks out anything.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

JURISTID_PROJECT="$JURISTID_PRODUCTION_PROJECT"
JURISTID_COMPOSE_FILE=""
REPO=""
TARGET=""
ENV_FILE=""
DATA_ROOT=""
BACKUP_ROOT=""

usage() {
  cat <<'USAGE'
Usage:
  juristid-deploy-preflight.sh --repo DIR --target SHA --compose-file PATH
                               [--project NAME] [--env-file PATH]
                               [--data-root DIR] [--backup-root DIR]

  --repo         the deployment checkout on the server
  --target       the full 40-character commit that was reviewed
  --compose-file the deployment's compose.yml, named explicitly

Read-only. Changes nothing, moves nothing, and prints the commands to run.
USAGE
}

while [ $# -gt 0 ]; do
  case "$1" in
    --project) JURISTID_PROJECT="${2:-}"; shift 2 ;;
    --compose-file) JURISTID_COMPOSE_FILE="${2:-}"; shift 2 ;;
    --repo) REPO="${2:-}"; shift 2 ;;
    --target) TARGET="${2:-}"; shift 2 ;;
    --env-file) ENV_FILE="${2:-}"; shift 2 ;;
    --data-root) DATA_ROOT="${2:-}"; shift 2 ;;
    --backup-root) BACKUP_ROOT="${2:-}"; shift 2 ;;
    -h | --help) usage; exit 0 ;;
    *) usage >&2; die "unknown argument '$1'" ;;
  esac
done

[ -n "$REPO" ] || { usage >&2; die "--repo is required"; }
[ -n "$TARGET" ] || { usage >&2; die "--target is required"; }
[ -n "$JURISTID_COMPOSE_FILE" ] || { usage >&2; die "--compose-file is required"; }

require_known_project "$JURISTID_PROJECT"
require_directory "$REPO" "deployment checkout"
require_file "$JURISTID_COMPOSE_FILE" "compose file"
require_command git "the deployment target is a commit"

problems=0
fail() {
  printf 'FAIL: %s\n' "$*" >&2
  problems=$((problems + 1))
}
pass() {
  printf 'ok   %s\n' "$*"
}

# The host names itself in the transcript. `ssh` succeeding proves only that *a*
# host accepted the key, and this one runs the synthetic rehearsal beside the
# real instance — so a preflight whose output cannot be told apart from the same
# preflight run somewhere else is a record of nothing. Non-secret by
# construction: a node name, not an address and not a credential.
note "Juristid deployment preflight"
note "  host         $(uname -n)"
note "  project      $JURISTID_PROJECT"
note "  checkout     $REPO"
note "  target       $TARGET"
note ""

# -- the target ------------------------------------------------------------

step "The commit"

case "$TARGET" in
  [0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f])
    pass "the target is a full commit id" ;;
  *)
    die "'$TARGET' is not a full 40-character commit id. An abbreviation can match more than one commit and the resolution is silent, and a branch name is not a reviewed thing — it is whatever that branch has become. Nothing else here would mean anything, so this one stops immediately." ;;
esac

if ! git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
  fail "$REPO is not a Git checkout"
else
  git -C "$REPO" fetch --quiet origin || fail "could not fetch from origin"

  if git -C "$REPO" cat-file -e "${TARGET}^{commit}" 2>/dev/null; then
    pass "the target commit exists in this checkout"
  else
    fail "commit $TARGET is not in this checkout, even after fetching. It was never pushed, or it is on a fork."
  fi

  # Existing is not accepted. Any pushed branch commit exists after a fetch,
  # and a merged pull request's own head is even an ancestor of main — with
  # the merge commit's tree and green checks of its own — without being what
  # main accepted (ENG-015, the 2026-09-09 build). Main's first-parent history
  # is exactly its accepted revisions. Captured first and matched with a
  # here-string, for the SIGPIPE reason given below the stack checks.
  if main_history="$(git -C "$REPO" rev-list --first-parent origin/main 2>/dev/null)"; then
    if grep -qx "$TARGET" <<<"$main_history"; then
      pass "the target is one of main's own revisions (first-parent history of origin/main)"
    else
      fail "commit $TARGET is not on origin/main's first-parent history. Deploy the merge commit main recorded, not a branch or pull-request head — the release workflow refuses to build anything else."
    fi
  else
    fail "could not read origin/main's history in this checkout"
  fi

  head="$(git -C "$REPO" rev-parse HEAD)"
  if [ "$head" = "$TARGET" ]; then
    pass "the checkout is already at the target"
  elif git -C "$REPO" merge-base --is-ancestor "$head" "$TARGET" 2>/dev/null; then
    pass "the target is ahead of the running checkout ($(git -C "$REPO" rev-list --count "$head".."$TARGET") commit(s))"
  elif git -C "$REPO" merge-base --is-ancestor "$TARGET" "$head" 2>/dev/null; then
    printf 'WARN %s\n' "the target is BEHIND the running checkout. This is a rollback; read the schema section of deploy/unraid-main/RECOVERY.md before continuing, because rolling code back does not roll migrations back."
  else
    printf 'WARN %s\n' "the target and the running checkout have diverged. Find out why before deploying."
  fi

  dirty="$(git -C "$REPO" status --porcelain)"
  if [ -z "$dirty" ]; then
    pass "the checkout is clean"
  else
    printf 'FAIL: the checkout has local changes:\n%s\n' "$dirty" >&2
    printf 'FAIL: %s\n' "STOP and find out what these are. Do not reset, clean or check out over them: whatever they are, deleting them destroys the only record of it. Nothing in this deployment is urgent enough to be worth that." >&2
    problems=$((problems + 1))
  fi
fi

# -- the stack -------------------------------------------------------------

step "The Compose stack"

require_command docker "the deployment is a Compose stack"

if config="$(docker compose -p "$JURISTID_PROJECT" -f "$JURISTID_COMPOSE_FILE" config 2>&1)"; then
  pass "the Compose file resolves"
else
  fail "the Compose file does not resolve: $config"
  config=""
fi

# Here-strings rather than piping into `grep -q`, and the difference is
# not style. `grep -q` exits the moment it matches, the writer upstream then dies
# on SIGPIPE, and `set -o pipefail` reports the *pipeline* as failed — so a piped
# `grep -q` returns failure exactly when the pattern is present. Every check below
# would have been inverted, and the first one is the one that matters: it would
# have announced "no service publishes a host port" precisely when one did.
if [ -n "$config" ]; then
  if grep -qE '^[[:space:]]*published:' <<<"$config"; then
    fail "a service publishes a host port. This stack is reachable only through the tunnel; a published port is a way around the authenticator."
  else
    pass "no service publishes a host port"
  fi

  if grep -q 'network_mode: host' <<<"$config"; then
    fail "a service uses host networking, which publishes every socket it listens on"
  else
    pass "no service uses host networking"
  fi

  if grep -q '/srv/historical-source' <<<"$config"; then
    # Captured first: piping one grep into another has the same problem, with
    # the first grep in the role of the writer that gets killed.
    corpus_mount="$(grep -A4 '/srv/historical-source' <<<"$config" || true)"
    if grep -q 'read_only: true' <<<"$corpus_mount"; then
      pass "the historical corpus is mounted read-only"
    else
      fail "the historical corpus is mounted writable. The importer must not be able to rewrite its own source."
    fi
  fi
fi

# -- the host --------------------------------------------------------------

step "The host"

if [ -n "$ENV_FILE" ]; then
  if [ -f "$ENV_FILE" ]; then
    pass "the environment file exists"
    mode="$(stat -c '%a' "$ENV_FILE" 2>/dev/null || stat -f '%Lp' "$ENV_FILE" 2>/dev/null || echo '')"
    case "$mode" in
      600 | 400) pass "its permissions are $mode" ;;
      '') printf 'WARN %s\n' "could not read the environment file's permissions" ;;
      *) fail "the environment file is mode $mode. It holds the database password and the shared gate password; it should be 600." ;;
    esac
  else
    fail "the environment file is missing: $ENV_FILE. The stack will not start, and the failure will be about a variable rather than about this."
  fi
  # A copy of an environment file beside the live one (`*.bak-*`, `*~`,
  # `*.orig`) holds the secrets of an earlier day — usually the very values a
  # rotation was meant to retire, since the gate password rotation says never
  # to rotate back (README). The 2026-10-29 security review found nine of
  # them on the host (D-05). Names only, never a value; a warning rather than
  # a refusal, because deleting them is the owner's step, not the release's.
  env_dir="$(dirname -- "$ENV_FILE")"
  for copy in "$env_dir"/*.bak* "$env_dir"/*~ "$env_dir"/*.orig; do
    [ -e "$copy" ] || continue
    printf 'WARN %s
' "a copy of an environment file sits beside the live one: $(basename -- "$copy"). It holds the secrets of the day it was taken; delete it, or move it to the escrow RECOVERY.md names."
  done
fi

if [ -n "$ENV_FILE" ]; then
  # A test instance reaches nobody and nobody reaches it (docs/adr/0271): the plan's plain
  # `up -d` starts `tunnel` too, so a copy of the live server's tunnel folder must not be here.
  tunnel_files="$(test_instance_tunnel_files "$ENV_FILE" "${DATA_ROOT:-$(dirname -- "$(dirname -- "$ENV_FILE")")}")"
  [ -z "$tunnel_files" ] ||
    fail "this is a test instance and $tunnel_files holds the public site's tunnel. Started here, it would answer for the live site's address. Move that folder off this server, and remove the tunnel container if there is one."

  # `web` mounts this one file (compose.yml). When it is missing Docker makes a folder of
  # that name, and the key put there later has nowhere to go.
  key_file="$(dirname -- "$ENV_FILE")/register-watch.env"
  [ -f "$key_file" ] ||
    printf 'WARN %s\n' "$key_file is not a file. web mounts it, and Docker makes a folder in its place: create it first (empty is enough), group 10001, mode 640."
fi

# AI access (docs/adr/0185): the MCP server's and the tunnel client's own
# environment files, beside the application's. Optional — a host where AI
# access was never set up has neither, and that is not a problem — so they are
# checked only where they exist: root's and 600, and holding none of the keys
# the other files keep to themselves. Key NAMES are read, never a value.
mcp_env_problems() {
  local label="$1" path="$2"
  shift 2
  local mode key
  mode="$(stat -c '%a' "$path" 2>/dev/null || stat -f '%Lp' "$path" 2>/dev/null || echo '')"
  case "$mode" in
    600 | 400) pass "the $label environment file exists and is mode $mode" ;;
    '') printf 'WARN %s\n' "could not read the $label environment file's permissions" ;;
    *) fail "the $label environment file is mode $mode. It holds a secret; it should be 600." ;;
  esac
  for key in "$@"; do
    if grep -qE "^[[:space:]]*${key}=" "$path"; then
      fail "the $label environment file names $key, which it must not hold (docs/mcp/OPERATIONS.md)."
    fi
  done
}

# The database-role cutover (deploy/unraid-main/DATABASE-ROLE-CUTOVER.md, PR #792
# review P2-03): the migration path is chosen from the catalogue AND the
# migrator's env file, never from the file's presence alone
# (lib.sh db_role_cutover_state); any disagreement fails here, before a plan is
# printed with a migration in it. From juristid-migrate.env only the two role
# names and the password line's presence are read; mode 600 like every
# credential file.
migrate_state=single
if [ -n "$ENV_FILE" ]; then
  config_dir="$(dirname -- "$ENV_FILE")"
  migrate_env="$config_dir/juristid-migrate.env"
  # Keys that belong to compose.yml or juristid-db-init.env, never to the
  # application's env file: a process role there could make web the migration
  # process, an assumed role there would SET ROLE every runtime process, and the
  # bootstrap password there would let `--env-file juristid.env` initialise a
  # cluster (P2-01, P2-02).
  for key in JURISTID_PROCESS_ROLE POSTGRES_ASSUME_ROLE JURISTID_DB_BOOTSTRAP_PASSWORD; do
    if grep -qE "^[[:space:]]*${key}=" "$ENV_FILE"; then
      fail "juristid.env names $key, which it must not hold (deploy/unraid-main/DATABASE-ROLE-CUTOVER.md)."
    fi
  done
  db_owner="$(database_owner_now)"
  if [ -z "$db_owner" ] && [ ! -e "$migrate_env" ]; then
    # No running database to ask (a first install before `up -d db`): nothing
    # can be migrated now, and without the migrator's file there is only one path.
    migrate_state=single
  else
    migrate_state="$(db_role_cutover_state "$config_dir" "$db_owner")"
  fi
  case "$migrate_state" in
    split)
      mode="$(stat -c '%a' "$migrate_env" 2>/dev/null || stat -f '%Lp' "$migrate_env" 2>/dev/null || echo '')"
      [ "$mode" = 600 ] || fail "$migrate_env is mode ${mode:-unknown}, not 600. It holds the migrator's password."
      pass "database roles are split (the database is owned by juristid_owner, juristid-migrate.env complete): the plan migrates with the migrate service, as the migrator"
      ;;
    single)
      note "  database roles are not split here (owner juristid, no $migrate_env): the plan migrates with web, as before"
      ;;
    *)
      fail "database roles: ${migrate_state#inconsistent:}. No migration path is safe; settle it first (deploy/unraid-main/DATABASE-ROLE-CUTOVER.md)."
      ;;
  esac
fi

if [ -n "$ENV_FILE" ]; then
  config_dir="$(dirname -- "$ENV_FILE")"
  MCP_ENV="$config_dir/juristid-mcp.env"
  MCP_TUNNEL_ENV="$config_dir/juristid-mcp-tunnel.env"
  if [ -f "$MCP_ENV" ]; then
    mcp_env_problems "MCP server" "$MCP_ENV" \
      JURISTID_SHARED_GATE_PASSWORD LOCAL_AUTH_MFA_ENCRYPTION_KEY DJANGO_EMAIL_HOST_PASSWORD \
      CONTROL_PLANE_API_KEY MCP_AUTHENTICATOR_KEY MCP_TOKEN_DERIVATION_KEY
  else
    note "  AI access is not set up here ($MCP_ENV absent); mcp and mcp-tunnel are not checked"
  fi
  if [ -f "$MCP_TUNNEL_ENV" ]; then
    mcp_env_problems "MCP tunnel" "$MCP_TUNNEL_ENV" \
      DJANGO_SECRET_KEY POSTGRES_PASSWORD JURISTID_SHARED_GATE_PASSWORD LOCAL_AUTH_MFA_ENCRYPTION_KEY
    [ -f "$MCP_ENV" ] ||
      fail "the MCP tunnel environment file exists without the MCP server's. The tunnel has nothing to carry requests to."
  fi

  # AI access switched on in web's file without the keys web then requires
  # stops `web` itself on real data (mcp_access.E004, NEW-09) — all of
  # Juristid, not only AI access. Key names and states only, never a value.
  if mcp_enabled_in "$ENV_FILE"; then
    not_ready="$(mcp_web_keys_not_ready "$ENV_FILE")"
    if [ -n "$not_ready" ]; then
      while read -r key state; do
        fail "$(mcp_web_key_problem "$key" "$state" "$ENV_FILE")"
      done <<<"$not_ready"
    else
      pass "MCP_ENABLED is on and web's AI-access keys are in place (${MCP_WEB_KEYS[*]})"
    fi
  fi

  # The resolution above left both services out: they are behind the `mcp`
  # profile. Naming them enables it for this one command, so they are resolved
  # — and held to the same no-port rule — only where their files exist.
  # Captured, never printed: `config` inlines every value of every env_file.
  mcp_services=()
  [ -f "$MCP_ENV" ] && mcp_services+=(mcp)
  [ -f "$MCP_ENV" ] && [ -f "$MCP_TUNNEL_ENV" ] && mcp_services+=(mcp-tunnel)
  if [ "${#mcp_services[@]}" -gt 0 ]; then
    if mcp_config="$(JURISTID_MCP_ENV_FILE="$MCP_ENV" JURISTID_MCP_TUNNEL_ENV_FILE="$MCP_TUNNEL_ENV" \
      docker compose -p "$JURISTID_PROJECT" -f "$JURISTID_COMPOSE_FILE" config "${mcp_services[@]}" 2>&1)"; then
      pass "the AI-access services resolve (${mcp_services[*]})"
      if grep -qE '^[[:space:]]*published:' <<<"$mcp_config"; then
        fail "an AI-access service publishes a host port. Both are reachable only from the internal network."
      fi
      if grep -q 'network_mode: host' <<<"$mcp_config"; then
        fail "an AI-access service uses host networking"
      fi
    else
      # The error only: on failure Compose prints what it could not resolve.
      fail "the AI-access services do not resolve: $(head -n 3 <<<"$mcp_config")"
    fi
    mcp_config=""
  fi
fi

# The file Compose interpolates from is the one beside the Compose file, not the
# one the services read. A secret copied there would be read by Compose, echoed
# into `config` output, and — since it sits in the checkout — be one `git add`
# away from a public repository.
compose_dir="$(cd -- "$(dirname -- "$JURISTID_COMPOSE_FILE")" && pwd)"
if [ -f "$compose_dir/.env" ]; then
  fail "there is a .env beside the Compose file at $compose_dir/.env. The deployment's secrets belong in the appdata config directory; this one is inside the checkout of a public repository and Compose will interpolate from it."
else
  pass "no .env beside the Compose file"
fi

for pair in "data root:$DATA_ROOT" "backup root:$BACKUP_ROOT"; do
  label="${pair%%:*}"
  path="${pair#*:}"
  [ -n "$path" ] || continue
  if [ -d "$path" ]; then
    free_mib=$(( $(free_kib "$path") / 1024 ))
    pass "$label exists ($free_mib MiB free)"
    if [ "$free_mib" -lt 2048 ]; then
      fail "$label has under 2 GiB free. Do not make room by pruning Docker objects on this host."
    fi
  else
    fail "$label does not exist: $path"
  fi
done

# -- the nightly cycle -----------------------------------------------------

# A release never runs beside the nightly cycle (docs/adr/0229 §5). The release
# itself takes the cycle lock (fd 7) before the host lock and holds it to its end,
# which is what makes the exclusion real, overrunning cycle or not. Standalone,
# this read-only preflight only asks — taking and dropping the lock at once — and
# fails while anybody holds it. Called by a release that already holds it, the
# caller hands the descriptor down and names it (JURISTID_CYCLE_LOCK_FD=7); the
# preflight passes only when lib.sh `lock_fd_proven` proves that descriptor is
# the cycle lock file and holds its lock. The owner line and the variable are
# never proof: a claim that cannot be proved fails, whoever holds the lock.
step "The nightly cycle"
if [ -n "${JURISTID_CYCLE_LOCK_FD:-}" ]; then
  if lock_fd_proven "$JURISTID_CYCLE_LOCK" "$JURISTID_CYCLE_LOCK_FD"; then
    pass "this release holds the nightly cycle lock (fd $JURISTID_CYCLE_LOCK_FD, inherited and proven): the cycle cannot start under it"
  else
    fail "JURISTID_CYCLE_LOCK_FD=$JURISTID_CYCLE_LOCK_FD is not this release's hold of $JURISTID_CYCLE_LOCK (not open on it, not locked, or another process holds it: $(cycle_lock_owner)). A release must take the cycle lock itself (fd 7) before it runs the preflight."
  fi
else
  cycle_rc=0
  cycle_lock_is_free || cycle_rc=$?
  case "$cycle_rc" in
    0) pass "the nightly cycle is not running ($JURISTID_CYCLE_LOCK is free)" ;;
    1) fail "the nightly cycle lock is held ($(cycle_lock_owner)): the nightly cycle, a restore or a release is running. Wait for it to end (nightly/last-cycle.txt); a release must not start under it." ;;
    *) fail "could not ask $JURISTID_CYCLE_LOCK (is flock installed?). A release must hold the cycle lock." ;;
  esac
fi

# -- verdict ---------------------------------------------------------------

step "Verdict"

if [ "$problems" -gt 0 ]; then
  die "$problems problem(s). Nothing has been changed."
fi

cat <<'NEXT'
Ready. Nothing has been changed yet. The deployment, in order:

NEXT

deployment_plan "$JURISTID_PROJECT" "$JURISTID_COMPOSE_FILE" "$REPO" "$TARGET" \
  "$(mcp_container_state "$JURISTID_PROJECT")" \
  "$(mcp_container_state "$JURISTID_PROJECT" juristid-main-mcp-writer)" \
  "$migrate_state" \
  "$(mcp_container_state "$JURISTID_PROJECT" juristid-main-file-scanner)"

cat <<'NEXT'

Nothing in it builds an image, and nothing on this host may. The release image
is built off-host by .github/workflows/release-image.yml for exactly this
commit, transferred as juristid-main-web-<sha12>.tar.gz with its .sha256 and
manifest, verified against that digest, and docker-loaded here as
juristid-main-web:<sha12> — after the two `export`s above, which name the
archive and the tag it is loaded under, and before the first command in the
printed plan that resolves the release image. That ordering is README step 5.
The `docker run ... /app/GIT_SHA` line proves that the loaded image is this
commit; if it prints anything else, or no such image exists, stop there.

The two `export`s come before the first command that resolves the release image
on purpose, and stay set for everything after it: the migration plan, the
migration and the replacement all resolve that one loaded image.
`migration_plan` and `migrate` use `run --rm web` — a one-off container from
the loaded release image — because `exec` would enter the container still
running the *previous* release, whose migration graph does not contain this
one's migrations at all. The replacement says `up -d --no-build` because
compose.yml carries a `build:` stanza for CI, and the command itself is what
keeps this host from ever using it.

deploy/unraid-main/README.md has the reasoning for each step.
NEXT
