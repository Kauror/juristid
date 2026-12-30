#!/usr/bin/env bash
# devtools/db_roles_compose_e2e.sh — the database-role cutover, end to end, with the REAL production compose file, the REAL
# release image, the REAL `migrate` service and the release kit's REAL d1/d2 commands (PR #792 review, P2-01..P3-02, item 7).
#
# Runs on a disposable Docker host (CI: .github/workflows/db-role-cutover-e2e.yml), never on the production host: it starts
# containers under the production project's names (juristid-main-*) on a machine that has no other Juristid. Synthetic data
# only (seed_dev_data), its own data root, volumes, networks, credentials (generated here, mode 600, never printed).
#
#   bash devtools/db_roles_compose_e2e.sh OUT_DIR
#
# Needs: docker with compose v2, sudo (the data root is owned by uid 10001 as on the host), openssl, git.
# Writes OUT_DIR/steps.tsv (STEP PASS|FAIL|INFO text), OUT_DIR/*.log; exit 1 if any FAIL. Every log is scanned at the end for
# every password this run generated: one hit is a FAIL.
#
# The sequence (each line a step of deploy/unraid-main/DATABASE-ROLE-CUTOVER.md, run with its own commands):
#   P   P2-02 first boot: `--env-file juristid.env` cannot initialise a cluster; juristid-db-init.env can; db's resolved
#       definition equals the production (r108) compose file's, and an existing db container is NOT recreated by it
#   S0  stage 0, pre-cutover: migrate through web as the superuser, synthetic data, web + two workers serving with W059,
#       `database_roles --status` pre-cutover everywhere (monitor check_db_roles: ok, no alert), the kit's d1 plan and
#       d2-migrate (declared superuser) PASS; declared split / a stale migrator file STOP before migrating
#   S1  stage 1: generate-then-apply (juristid-role-sql.sh) with the interrupted-generator, incomplete-configuration and
#       failed-SQL cases; runtime grants through the migrate service; the candidate runtime checked; P2-01 negative controls
#       against real logins in real containers
#   S2  stage 2: web and the workers as juristid_app; split everywhere; the runtime writes; enforcement (stage 4) on
#   S3  stage 3: superuser password rotated, pg_hba reject; the previous env no longer logs in
#   R   an ordinary release with an ADDITIVE migration (image B = A + one new table), through the kit's d1 plan and
#       d2-migrate (declared split, verifier declared): missing/incomplete migrator file STOP with A serving; a grant
#       verification failure STOPs before the swap with A serving; then PASS, swap, the runtime uses the new table
#   C   ordinary code rollback to A: the additive migration stays applied, business and revision evidence preserved
#   E   recovery onto a NEW cluster after the split: init with juristid-db-init.env (rotated password), roles before the
#       restore, juristid-restore.sh, grants as the migrator: the right privileged and unprivileged identities, data intact
#   RB  role rollback on the recovered cluster after rotation + pg_hba reject (R3/R5): back to pre-cutover, data intact
set -uo pipefail
OUT="$(mkdir -p "${1:?OUT_DIR}" && cd "$1" && pwd)"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
W="${E2E_WORK:-/tmp/juristid-role-e2e}"
STEPS="$OUT/steps.tsv"
: > "$STEPS"
note() { printf '%s\t%s\t%s\n' "$1" "$2" "$3" | tee -a "$STEPS"; }
log() { echo "--- $* ($(date -u +%T))"; }
ok() { note "$1" PASS "$2"; }
bad() { note "$1" FAIL "$2"; }
check() { # check STEP TEXT COMMAND… — PASS when the command succeeds
  local step="$1" text="$2"; shift 2
  if "$@" >> "$OUT/checks.log" 2>&1; then ok "$step" "$text"; else bad "$step" "$text"; fi
}
refused() { # refused STEP TEXT COMMAND… — PASS when the command FAILS
  local step="$1" text="$2"; shift 2
  if "$@" >> "$OUT/checks.log" 2>&1; then bad "$step" "NOT refused: $text"; else ok "$step" "refused: $text"; fi
}

# -- the isolated environment ---------------------------------------------------------------------------------------------
sudo rm -rf "$W"
mkdir -p "$W"/{config,backups,stage,source} || exit 1
DATA="$W/data"; CFG="$W/config"; STAGE="$W/stage"; BACKUPS="$W/backups"
chmod 700 "$STAGE" "$CFG"
sudo install -d -o 10001 -g 10001 -m 750 "$DATA/evidence" "$DATA/derivatives" "$DATA/legacy-source"
sudo install -d -m 755 "$DATA/postgres"
chmod 700 "$BACKUPS"
pw() { openssl rand -base64 33 | tr -d '/+=\n' | cut -c1-40; }
SUPER_PW="$(pw)"; SUPER_PW2="$(pw)"; APP_PW="$(pw)"; MIG_PW="$(pw)"; BAK_PW="$(pw)"; VER_PW="$(pw)"; MCP_PW="$(pw)"; MCPW_PW="$(pw)"
printf '%s\n' "$SUPER_PW" "$SUPER_PW2" "$APP_PW" "$MIG_PW" "$BAK_PW" "$VER_PW" "$MCP_PW" "$MCPW_PW" > "$W/all-passwords.txt"
chmod 600 "$W/all-passwords.txt"

envfile() { # envfile PATH KEY=VALUE… — mode 600, written without printing
  local f="$1"; shift
  (umask 077 && printf '%s\n' "$@" > "$f")
}
sed -e '/^#/d' -e '/^$/d' deploy/unraid-main/.env.example \
  | sed -e "s|^JURISTID_SHARED_GATE_PASSWORD=.*|JURISTID_SHARED_GATE_PASSWORD=$(pw)$(pw)|" \
        -e "s|^LOCAL_AUTH_MFA_ENCRYPTION_KEY=.*|LOCAL_AUTH_MFA_ENCRYPTION_KEY=$(openssl rand -base64 48 | tr -d '\n')|" \
        -e "s|^DJANGO_SECRET_KEY=.*|DJANGO_SECRET_KEY=$(pw)$(pw)|" \
        -e "s|replace-me.example.com|juristid.example.test|g" \
        -e "s|^MCP_RESOURCE_URLS=.*|MCP_RESOURCE_URLS=https://api.openai.com/v1/mcp/tunnel_e2e|" \
        -e "s|^APPLICATION_ENVIRONMENT=.*|APPLICATION_ENVIRONMENT=role-cutover-e2e|" \
        -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$SUPER_PW|" > "$W/juristid.env.tmp"
(umask 077 && cp "$W/juristid.env.tmp" "$CFG/juristid.env") && rm -f "$W/juristid.env.tmp"
envfile "$CFG/juristid-db-init.env" "JURISTID_DB_BOOTSTRAP_PASSWORD=$SUPER_PW"
for f in juristid-mcp.env juristid-mcp-tunnel.env juristid-mcp-writer.env; do envfile "$CFG/$f" "UNUSED=1"; done

export JURISTID_DATA_ROOT="$DATA" JURISTID_SOURCE_ROOT="$W/source" JURISTID_EXPORT_ROOT="$W/eksport" JURISTID_ENV_FILE="$CFG/juristid.env"
export JURISTID_MIGRATE_ENV_FILE="$CFG/juristid-migrate.env" JURISTID_MCP_ENV_FILE="$CFG/juristid-mcp.env"
export JURISTID_MCP_TUNNEL_ENV_FILE="$CFG/juristid-mcp-tunnel.env" JURISTID_MCP_WRITER_ENV_FILE="$CFG/juristid-mcp-writer.env"
SHA="$(git rev-parse HEAD)"
export JURISTID_GIT_SHA="$SHA"
TAG_A="e2ea${SHA:0:8}"; TAG_B="e2eb${SHA:0:8}"
export JURISTID_IMAGE_TAG="$TAG_A"
COMPOSE_FILE="$ROOT/deploy/unraid-main/compose.yml"
C="docker compose -p juristid-main -f $COMPOSE_FILE"
SU="docker exec -i juristid-main-db psql -X -q -v ON_ERROR_STOP=1 -U juristid -d juristid"
SQ() { docker exec -i juristid-main-db psql -X -At -v ON_ERROR_STOP=1 -U juristid -d juristid -c "$1" < /dev/null; }
ROLESQL="$ROOT/scripts/deploy/juristid-role-sql.sh"
APP_SERVICES="web searchindex notifications"
# The two workers with a long start period (and the parser they need): started, waited for as running, asked too.
WORKERS="intake-reader intake-sweeper"
ALL_SERVICES="$APP_SERVICES $WORKERS"
cleanup() { $C --profile ops down -v --remove-orphans > /dev/null 2>&1 || true; }
trap cleanup EXIT

wait_healthy() { # wait_healthy CONTAINER [SECONDS]
  local c="$1" n="${2:-180}" s
  for _ in $(seq "$n"); do
    s="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$c" 2> /dev/null)"
    [ "$s" = healthy ] && return 0
    case "$s" in exited | dead) return 1 ;; esac
    sleep 1
  done
  return 1
}
up_app() { # the three health-checked services, then the workers (with their parser; db unchanged)
  # shellcheck disable=SC2086
  $C up -d --no-build --no-deps $APP_SERVICES && $C up -d --no-build $WORKERS && wait_running $WORKERS
}
wait_running() {
  local c
  sleep 15
  for c in "$@"; do [ "$(docker inspect -f '{{.State.Status}}' "juristid-main-$c" 2> /dev/null)" = running ] || return 1; done
}
web_run() { $C run --rm --no-deps -T web "$@" < /dev/null; }
status_of() { docker exec "juristid-main-$1" python manage.py database_roles --status 2>&1 < /dev/null; }
# status_has SERVICE PATTERN — the status output matches (whatever its exit code: drift exits 1)
status_has() { local o; o="$(status_of "$1")"; grep -q -- "$2" <<< "$o"; }
fingerprint() { # business and revision evidence: counts and an md5 over the revision rows
  SQ "SELECT (SELECT count(*) FROM matters_matter) || '|' || (SELECT count(*) FROM matters_entry) || '|' ||
      (SELECT count(*) FROM matters_entryrevision) || '|' || coalesce((SELECT md5(string_agg(id::text || '/' || entry_id::text
      || '/' || revision_number::text || '/' || md5(coalesce(body, '')) || '/' || created_at::text, ',' ORDER BY id))
      FROM matters_entryrevision), '-')"
}
revise() { # the runtime corrects one entry: a new EntryRevision row (the append-only evidence)
  $C exec -T web python manage.py shell -c "from app.matters.models import Entry, EntryRevision
from app.matters.entry_services import edit_entry
e = Entry.objects.order_by('pk').first()
edit_entry(entry=e, body='<p>e2e parandus $1</p>')
print('revisions', EntryRevision.objects.count())" < /dev/null
}
db_owner() { SQ "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()"; }
monitor_db_roles() { # the monitor's own check_db_roles function, with report() capturing its verdict
  bash -c '
    container_name() { printf "juristid-main-%s" "$1"; }
    report() { printf "%s %s %s\n" "$1" "$2" "$3"; }
    eval "$(sed -n "/^check_db_roles() {/,/^}/p" scripts/deploy/juristid-monitor.sh)"
    check_db_roles'
}

# -- images ---------------------------------------------------------------------------------------------------------------
log "images: A = this tree; B = A + one additive migration"
if ! docker image inspect "juristid-main-web:$TAG_A" > /dev/null 2>&1; then
  docker build -q -t "juristid-main-web:$TAG_A" --build-arg GIT_SHA="$SHA" . > "$OUT/build-a.log" 2>&1 \
    || { bad setup "docker build A (build-a.log)"; exit 1; }
fi
LEAF="$(find app/core/migrations -maxdepth 1 -name '[0-9][0-9][0-9][0-9]_*.py' -printf '%f\n' | sort | tail -n 1 | sed 's/\.py$//')"
mkdir -p "$W/image-b"
cat > "$W/image-b/0999_e2e_additive_probe.py" << PY
# An additive migration of the e2e rehearsal's «next release» (devtools/db_roles_compose_e2e.sh). Never in the repository.
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "$LEAF")]
    operations = [
        migrations.CreateModel(
            name="E2eAdditiveProbe",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("note", models.CharField(max_length=40)),
            ],
        ),
    ]
PY
printf 'FROM juristid-main-web:%s\nCOPY 0999_e2e_additive_probe.py /app/app/core/migrations/0999_e2e_additive_probe.py\n' "$TAG_A" > "$W/image-b/Dockerfile"
docker build -q -t "juristid-main-web:$TAG_B" "$W/image-b" > "$OUT/build-b.log" 2>&1 || { bad setup "docker build B"; exit 1; }
ok setup "images A ($TAG_A) and B ($TAG_B, + core.0999_e2e_additive_probe after $LEAF)"

# -- P: first boot (P2-02) --------------------------------------------------------------------------------------------------
log "P: first boot"
git show "origin/main:deploy/unraid-main/compose.yml" > "$W/compose-main.yml" 2> /dev/null \
  || git show "HEAD~0:deploy/unraid-main/compose.yml" > /dev/null
h_new="$($C config --hash db 2> /dev/null | awk '{print $2}')"
h_env="$($C --env-file "$CFG/juristid.env" config --hash db 2> /dev/null | awk '{print $2}')"
h_init="$($C --env-file "$CFG/juristid-db-init.env" config --hash db 2> /dev/null | awk '{print $2}')"
[ -n "$h_new" ] && [ "$h_new" = "$h_env" ] && ok P "db's resolved definition is the same with --env-file juristid.env: the runtime env file cannot reach db" || bad P "db hash differs with --env-file juristid.env ($h_new vs $h_env)"
[ "$h_init" != "$h_new" ] && ok P "juristid-db-init.env (and only it) changes db's definition: it supplies the bootstrap password" || bad P "juristid-db-init.env does not change db's definition"
if [ -s "$W/compose-main.yml" ]; then
  h_main="$(docker compose -p juristid-main -f "$W/compose-main.yml" config --hash db 2> /dev/null | awk '{print $2}')"
  # An announced db image move (ADR 0179; PINNED_DEFINITIONS in tests/test_service_secret_isolation.py) is the one
  # deliberate change: compare with origin/main's definition given this release's image, so everything else still has to
  # be identical, and expect the recreate below.
  img_new="$($C config --images db 2> /dev/null | head -n 1)"
  printf 'services:\n  db:\n    image: "%s"\n' "$img_new" > "$W/compose-main-db-image.yml"
  h_main_img="$(docker compose -p juristid-main -f "$W/compose-main.yml" -f "$W/compose-main-db-image.yml" config --hash db 2> /dev/null | awk '{print $2}')"
  # The other announced kind: db's server settings, mounts and container hardening (ADR 0257 connection log, ADR 0258
  # H-02). Production's definition given this release's image, command, volumes and hardening keys must equal this
  # release's, so the environment, health check and everything else are still held identical; the pin in
  # PINNED_DEFINITIONS is what announces it.
  # Only the keys whose value differs from production's go in the overlay: Compose APPENDS list-valued keys
  # (security_opt, cap_add) when merging, so restating an unchanged list duplicates it and invalidates the result.
  $C config --format json > "$W/compose-new.json" 2> /dev/null
  docker compose -p juristid-main -f "$W/compose-main.yml" config --format json > "$W/compose-main.json" 2> /dev/null
  python3 - "$W/compose-new.json" "$W/compose-main.json" > "$W/compose-main-db-settings.json" <<'PY'
import json, sys
db = json.load(open(sys.argv[1]))["services"]["db"]
main = json.load(open(sys.argv[2]))["services"]["db"]
print(json.dumps({"services": {"db": {k: db[k] for k in ("image", "command", "volumes", "cap_drop", "cap_add",
                                                "security_opt", "pids_limit", "mem_limit", "memswap_limit", "shm_size", "read_only", "tmpfs", "stop_grace_period")
                                      if k in db and db[k] != main.get(k)}}}))
PY
  h_main_set="$(docker compose -p juristid-main -f "$W/compose-main.yml" -f "$W/compose-main-db-settings.json" config --hash db 2> /dev/null | awk '{print $2}')"
  DB_IMAGE_MOVES=0
  if [ "$h_main" = "$h_new" ]; then
    ok P "db's resolved definition equals production's (origin/main compose.yml): $h_new"
  elif [ -n "$img_new" ] && [ "$h_main_img" = "$h_new" ]; then
    DB_IMAGE_MOVES=1
    ok P "db's definition equals production's except its image ($img_new): an announced maintenance step (ADR 0179)"
  elif [ -n "$h_main_set" ] && [ "$h_main_set" = "$h_new" ]; then
    DB_IMAGE_MOVES=1
    ok P "db's definition equals production's except its image, command, mounts, shared memory, hardening and time to stop: an announced maintenance step (ADR 0257, 0258; speed review 2026-12-15; OPERATOR.md)"
  else
    bad P "db's definition differs from origin/main ($h_main vs $h_new): the release would recreate db"
  fi
else
  note P INFO "origin/main not fetched: the production-definition comparison is the CI container job's"
fi
$C --env-file "$CFG/juristid.env" up -d db > "$OUT/P-init-with-juristid-env.log" 2>&1
sleep 8
docker logs juristid-main-db > "$OUT/P-init-with-juristid-env.db.log" 2>&1
if grep -q "superuser password is not specified" "$OUT/P-init-with-juristid-env.db.log" && ! sudo test -e "$DATA/postgres/18/docker/PG_VERSION"; then
  ok P "--env-file juristid.env on an empty cluster: the image refuses to initialise (no superuser with the runtime file's password)"
else
  bad P "--env-file juristid.env initialised a cluster or failed otherwise (P-init-with-juristid-env.db.log)"
fi
$C down > /dev/null 2>&1; sudo rm -rf "$DATA/postgres"; sudo install -d -m 755 "$DATA/postgres"
if [ -s "$W/compose-main.yml" ]; then
  # Start db with PRODUCTION's compose file, as the host has it today, then let this release's file take over.
  # Both files: an r108-shaped compose file reads POSTGRES_PASSWORD (juristid.env), one with the P2-02 change reads
  # JURISTID_DB_BOOTSTRAP_PASSWORD (juristid-db-init.env); each ignores the other's variable. origin/main is whichever
  # of the two production runs once this branch's base is merged.
  docker compose -p juristid-main -f "$W/compose-main.yml" --env-file "$CFG/juristid.env" --env-file "$CFG/juristid-db-init.env" \
    up -d db > "$OUT/P-init-main.log" 2>&1
  wait_healthy juristid-main-db 90 || bad P "db did not start with production's compose file (initialised the r108 way)"
  docker compose -p juristid-main -f "$W/compose-main.yml" up -d db > /dev/null 2>&1   # the day-to-day shape (password empty)
  wait_healthy juristid-main-db 90
  id_before="$(docker inspect -f '{{.Id}}' juristid-main-db)"
  $C up -d --no-build db > "$OUT/P-up-new.log" 2>&1; wait_healthy juristid-main-db 90; up_rc=$?
  id_after="$(docker inspect -f '{{.Id}}' juristid-main-db)"
  if [ "$DB_IMAGE_MOVES" = 1 ]; then
    [ "$up_rc" = 0 ] && [ "$id_before" != "$id_after" ] && sudo test -e "$DATA/postgres/18/docker/PG_VERSION" \
      && ok P "db recreated by the announced change (maintenance step) and healthy on the existing cluster" \
      || bad P "db did not come up after the announced change over the existing cluster (P-up-new.log)"
  else
    [ "$id_before" = "$id_after" ] && ok P "an existing cluster's db container is NOT recreated by this release's compose file" || bad P "this release's compose file recreated db (P-up-new.log)"
  fi
  $C down > /dev/null 2>&1; sudo rm -rf "$DATA/postgres"; sudo install -d -m 755 "$DATA/postgres"
fi
$C --env-file "$CFG/juristid-db-init.env" up -d db > "$OUT/P-init.log" 2>&1
wait_healthy juristid-main-db 90 && ok P "juristid-db-init.env initialises the cluster" || { bad P "db did not initialise with juristid-db-init.env"; exit 1; }
docker exec -i juristid-main-db sh -c 'PGPASSWORD="$(cat)" psql -X -h 127.0.0.1 -U juristid -d juristid -Atc "select rolsuper from pg_roles where rolname = current_user"' \
  <<< "$SUPER_PW" > "$OUT/P-super-login.txt" 2>&1
grep -qx t "$OUT/P-super-login.txt" && ok P "the bootstrap superuser is juristid with the init file's password (over TCP)" || bad P "superuser login over TCP (P-super-login.txt)"
$C up -d --no-build db > /dev/null 2>&1; wait_healthy juristid-main-db 90   # day to day: the password empty again

# -- S0: stage 0, pre-cutover --------------------------------------------------------------------------------------------
log "S0: stage 0"
web_run python manage.py migrate --no-input > "$OUT/S0-migrate.log" 2>&1 && ok S0 "migrate through web as the superuser (today's path)" || { bad S0 "migrate (S0-migrate.log)"; exit 1; }
$C run --rm --no-deps -T -e REAL_DATA_ALLOWED=0 -e DJANGO_DEBUG=1 web python manage.py seed_dev_data < /dev/null > "$OUT/S0-seed.log" 2>&1 \
  && ok S0 "synthetic data (seed_dev_data)" || bad S0 "seed_dev_data (S0-seed.log)"
# shellcheck disable=SC2086
up_app > "$OUT/S0-up.log" 2>&1
for s in $APP_SERVICES; do wait_healthy "juristid-main-$s" 240 || bad S0 "$s not healthy"; done
docker logs juristid-main-web > "$OUT/S0-web-start.log" 2>&1
grep -q "juristid.W059" "$OUT/S0-web-start.log" && grep -q "connected to PostgreSQL as role juristid" "$OUT/S0-web-start.log" \
  && ok S0 "web serves with the declared pre-cutover W059" || bad S0 "web's start log has no pre-cutover W059 (S0-web-start.log)"
revise s0 > "$OUT/S0-revise.log" 2>&1 && ok S0 "an entry corrected (revision evidence) as the superuser" || bad S0 "revise (S0-revise.log)"
for s in $ALL_SERVICES; do
  status_of "$s" > "$OUT/S0-status-$s.txt"; rc=$?
  [ "$rc" = 0 ] && grep -q '^STATE pre-cutover login=juristid ' "$OUT/S0-status-$s.txt" \
    && ok S0 "$s: database_roles --status pre-cutover, exit 0 (no alert)" || bad S0 "$s status (S0-status-$s.txt)"
done
monitor_db_roles > "$OUT/S0-monitor.txt" 2>&1
grep -q '^db-roles ok pre-cutover' "$OUT/S0-monitor.txt" && ok S0 "monitor check_db_roles: ok, pre-cutover (no false alert)" || bad S0 "monitor (S0-monitor.txt)"

# the kit, as the next real release runs it
REL="$W/rel"; mkdir -p "$REL"
cp ops/kit/lib.sh ops/kit/d2-migrate.sh "$REL/"
kit_release() { # kit_release IMAGE_TAG STATE_FILE
  cat > "$REL/release.env" << ENV
REL=$REL
REPO=$ROOT
PREVIOUS=$SHA
KIT_TARGET_SHA=$SHA
KIT_TARGET_IMAGE=juristid-main-web:$1
KIT_TARGET_IMAGE_ID=$(docker image inspect -f '{{.Id}}' "juristid-main-web:$1")
KIT_EXPECTED_PLAN=declared-by-the-e2e
KIT_CONFIG_DIR=$CFG
ENV
  cp "$2" "$REL/expected-state.env"
}
d2() { bash "$REL/d2-migrate.sh"; }
kit_release "$TAG_A" ops/kit/expected-state/r108.state
(source "$REL/release.env"; source "$REL/expected-state.env"; source "$REL/lib.sh"; kit_default_migrate_plan) > "$OUT/S0-kit-plan.txt" 2>&1
(source "$REL/release.env"; source "$REL/expected-state.env"; source "$REL/lib.sh"; kit_plan_block "$OUT/S0-kit-plan.txt") > "$OUT/S0-kit-plan-block.txt" 2>&1 \
  && grep -q "No planned migration operations" "$OUT/S0-kit-plan-block.txt" \
  && ok S0 "kit d1 plan (compose, juristid-main-internal, the host's juristid.env): the declared W059 preamble, no operations" \
  || bad S0 "kit d1 plan (S0-kit-plan.txt)"
d2 > "$OUT/S0-d2.txt" 2>&1 && grep -q "PASS db roles: declared superuser" "$OUT/S0-d2.txt" && grep -q '^  | STATE pre-cutover' "$OUT/S0-d2.txt" \
  && ok S0 "kit d2-migrate, declared superuser: web path, pre-cutover confirmed, PASS" || bad S0 "kit d2-migrate superuser (S0-d2.txt)"
sed 's/^KIT_DB_ROLE_STAGE=superuser/KIT_DB_ROLE_STAGE=split/' ops/kit/expected-state/r108.state > "$W/split-wrong.state"
kit_release "$TAG_A" "$W/split-wrong.state"
refused S0 "kit d2-migrate declared split on a pre-cutover database (nothing migrated)" d2
envfile "$CFG/juristid-migrate.env" "POSTGRES_USER=juristid_migrator" "POSTGRES_PASSWORD=$MIG_PW" "POSTGRES_ASSUME_ROLE=juristid_owner"
kit_release "$TAG_A" ops/kit/expected-state/r108.state
refused S0 "kit d2-migrate declared superuser with a stale juristid-migrate.env present" d2
( source scripts/deploy/lib.sh; s="$(db_role_cutover_state "$CFG" "$(db_owner)")"; echo "$s"; case "$s" in inconsistent:*) exit 0 ;; *) exit 1 ;; esac ) \
  > "$OUT/S0-lib-state-stale.txt" 2>&1 && ok S0 "scripts/deploy/lib.sh: a stale migrator file on a pre-cutover database is inconsistent, not split" || bad S0 "lib state stale (S0-lib-state-stale.txt)"
rm -f "$CFG/juristid-migrate.env"
refused S0 "the migrate service without juristid-migrate.env (migrate-guard STOP)" $C --profile ops run --rm --no-deps -T migrate python manage.py migrate
FP0="$(fingerprint)"; note S0 INFO "business|revision fingerprint $FP0"

# -- S1: stage 1 -------------------------------------------------------------------------------------------------------------
log "S1: stage 1"
# shellcheck disable=SC2024 # the log is the runner's, written by the runner
sudo --preserve-env scripts/deploy/juristid-backup.sh --project juristid-main --compose-file "$COMPOSE_FILE" --data-root "$DATA" --backup-root "$BACKUPS" \
  --minimum-free-mib 64 --allow-empty evidence --allow-empty legacy-source > "$OUT/S1-backup.log" 2>&1 \
  && ok S1 "juristid-backup.sh before the bootstrap" || bad S1 "backup (S1-backup.log)"
envfile "$CFG/juristid-migrate.env" "POSTGRES_USER=juristid_migrator" "POSTGRES_PASSWORD=$MIG_PW" "POSTGRES_ASSUME_ROLE=juristid_owner"
envfile "$STAGE/cutover-stage.pw" "juristid_app $APP_PW" "juristid_migrator $MIG_PW" "juristid_backup $BAK_PW"
envfile "$CFG/juristid-verify.env" "POSTGRES_USER=juristid_verify" "POSTGRES_PASSWORD=$VER_PW"
envfile "$CFG/juristid-mcp.env" "POSTGRES_USER=juristid_mcp" "POSTGRES_PASSWORD=$MCP_PW"
envfile "$CFG/juristid-mcp-writer.env" "POSTGRES_USER=juristid_mcp_writer" "POSTGRES_PASSWORD=$MCPW_PW"
# P3-01 failure cases first: nothing may be applied from them
refused S1 "generate: an interrupted generator (output cut before the marker) leaves no file" \
  bash -c "$ROLESQL generate $STAGE/cut.sql -- sh -c '$C run --rm --no-deps -T web python manage.py database_roles --print-bootstrap-sql --previous-owner juristid < /dev/null | head -n 4'"
check S1 "generate: nothing of the interrupted output remains" test ! -e "$STAGE/cut.sql" -a ! -e "$STAGE/cut.sql.partial"
refused S1 "generate: incomplete configuration (--print-rollback-sql without --previous-owner) leaves no file" \
  "$ROLESQL" generate "$STAGE/incomplete.sql" -- $C run --rm --no-deps -T web python manage.py database_roles --print-rollback-sql
check S1 "generate: no file from the incomplete configuration" test ! -e "$STAGE/incomplete.sql"
"$ROLESQL" generate "$STAGE/bootstrap.sql" -- $C run --rm --no-deps -T web python manage.py database_roles --print-bootstrap-sql \
  --previous-owner juristid --passwords-stdin < "$STAGE/cutover-stage.pw" > "$OUT/S1-generate.log" 2>&1 \
  && ok S1 "generate bootstrap.sql (complete, verifiers only)" || bad S1 "generate bootstrap (S1-generate.log)"
"$ROLESQL" generate "$STAGE/mcp.sql" -- $C run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --owner juristid_owner < /dev/null >> "$OUT/S1-generate.log" 2>&1
"$ROLESQL" generate "$STAGE/writer.sql" -- $C run --rm --no-deps -T web python manage.py mcp_writer_db_role --print-sql --owner juristid_owner < /dev/null >> "$OUT/S1-generate.log" 2>&1
sed -n 's/^POSTGRES_PASSWORD=//p' "$CFG/juristid-verify.env" | "$ROLESQL" generate "$STAGE/verify.sql" -- $C run --rm --no-deps -T web \
  python manage.py mcp_db_role --print-sql --role juristid_verify --owner juristid_owner --password-stdin >> "$OUT/S1-generate.log" 2>&1
check S1 "every generated file ends with the completion marker" bash -c "for f in $STAGE/bootstrap.sql $STAGE/mcp.sql $STAGE/writer.sql $STAGE/verify.sql; do grep -qx -- '-- juristid-sql: complete' <<<\"\$(tail -n 1 \$f)\" || exit 1; done"
check S1 "no generated file holds a password (verifiers only)" bash -c "! grep -F -f $W/all-passwords.txt $STAGE/*.sql"
(umask 077 && { sed '$d' "$STAGE/bootstrap.sql"; echo "SELECT 1/0;"; echo "-- juristid-sql: complete"; } > "$STAGE/failing.sql")
refused S1 "apply: a failing statement rolls the whole transaction back" "$ROLESQL" apply "$STAGE/failing.sql"
check S1 "after the failed apply nothing changed: the database is still owned by juristid, no juristid_owner role" \
  bash -c "[ \"\$(docker exec -i juristid-main-db psql -X -At -U juristid -d juristid -c \"select pg_get_userbyid(datdba) || (select count(*) from pg_roles where rolname = 'juristid_owner') from pg_database where datname = 'juristid'\" < /dev/null)\" = juristid0 ]"
refused S1 "apply: a .partial file" "$ROLESQL" apply "$STAGE/bootstrap.sql.partial"
rm -f "$STAGE/failing.sql"
"$ROLESQL" apply "$STAGE/bootstrap.sql" "$STAGE/mcp.sql" "$STAGE/writer.sql" "$STAGE/verify.sql" > "$OUT/S1-apply.log" 2>&1 \
  && ok S1 "apply bootstrap + MCP roles + verifier in one transaction" || { bad S1 "apply (S1-apply.log)"; exit 1; }
# the MCP roles' own passwords (their roles existed with none here): set as verifiers, the same way
for r in mcp:juristid-mcp.env:mcp_db_role writer:juristid-mcp-writer.env:mcp_writer_db_role; do
  IFS=: read -r k f cmd <<< "$r"
  sed -n 's/^POSTGRES_PASSWORD=//p' "$CFG/$f" | "$ROLESQL" generate "$STAGE/$k-pw.sql" -- $C run --rm --no-deps -T web python manage.py "$cmd" \
    --print-sql --owner juristid_owner --password-stdin > /dev/null 2>&1 && "$ROLESQL" apply "$STAGE/$k-pw.sql" > /dev/null 2>&1
done
$C --profile ops run --rm --no-deps -T migrate python manage.py database_roles --apply-runtime-grants < /dev/null > "$OUT/S1-grants.log" 2>&1 \
  && ok S1 "runtime grants through the migrate service (guard confirmed the migrator acting as the owner)" || bad S1 "grants (S1-grants.log)"
check S1 "the database is owned by juristid_owner; nothing in public is the superuser's" \
  bash -c "[ \"\$(docker exec -i juristid-main-db psql -X -At -U juristid -d juristid -c \"select pg_get_userbyid(datdba) || '/' || (select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = 'public' and pg_get_userbyid(c.relowner) = 'juristid') from pg_database where datname = 'juristid'\" < /dev/null)\" = juristid_owner/0 ]"
check S1 "business and revision evidence unchanged by the bootstrap" test "$(fingerprint)" = "$FP0"
envfile "$STAGE/cutover-app.env" "POSTGRES_USER=juristid_app" "POSTGRES_PASSWORD=$APP_PW"
cand() { docker run --rm --network juristid-main-internal --env-file "$CFG/juristid.env" --env-file "$1" "${@:2}" < /dev/null; }
cand "$STAGE/cutover-app.env" "juristid-main-web:$TAG_A" python manage.py database_roles --check > "$OUT/S1-candidate.txt" 2>&1 \
  && grep -qx "STATE split login=juristid_app acting=juristid_app process=web" "$OUT/S1-candidate.txt" \
  && ok S1 "the candidate runtime (real login juristid_app): exactly the runtime with exactly its grants" || bad S1 "candidate runtime (S1-candidate.txt)"
# P2-01 negative controls: real logins, real containers
cand "$CFG/juristid-migrate.env" -e JURISTID_DB_ROLE_ENFORCE=1 "juristid-main-web:$TAG_A" python manage.py check --database default > "$OUT/S1-neg1.txt" 2>&1
grep -q "juristid.E059" "$OUT/S1-neg1.txt" && grep -q "logs in as juristid_migrator, designed juristid_app" "$OUT/S1-neg1.txt" \
  && ok S1 "neg 1: web given the migrator's credentials is E059 (enforced)" || bad S1 "neg 1 (S1-neg1.txt)"
cand "$CFG/juristid-migrate.env" -e JURISTID_DB_ROLE_ENFORCE=0 -e JURISTID_PROCESS_ROLE=web "juristid-main-web:$TAG_A" python manage.py database_roles --status > "$OUT/S1-neg2.txt" 2>&1
grep -q "a runtime process has POSTGRES_ASSUME_ROLE=juristid_owner" "$OUT/S1-neg2.txt" && grep -q '^STATE drift' "$OUT/S1-neg2.txt" \
  && ok S1 "neg 2: a runtime process with POSTGRES_ASSUME_ROLE (acting as the owner) is drift, not a migration" || bad S1 "neg 2 (S1-neg2.txt)"
cand "$CFG/juristid-verify.env" -e JURISTID_DB_ROLE_ENFORCE=1 "juristid-main-web:$TAG_A" python manage.py check --database default > "$OUT/S1-neg3.txt" 2>&1
grep -q "juristid.E059" "$OUT/S1-neg3.txt" && grep -q "logs in as juristid_verify" "$OUT/S1-neg3.txt" \
  && ok S1 "neg 3: the verifier configured as the runtime is E059" || bad S1 "neg 3 (S1-neg3.txt)"
cand "$CFG/juristid-mcp.env" -e JURISTID_DB_ROLE_ENFORCE=1 "juristid-main-web:$TAG_A" python manage.py check --database default > "$OUT/S1-neg3b.txt" 2>&1
grep -q "juristid.E059" "$OUT/S1-neg3b.txt" && ok S1 "neg 3: the MCP reader configured as the runtime is E059" || bad S1 "neg 3b (S1-neg3b.txt)"
SQ "REVOKE DELETE ON matters_matter FROM juristid_app" > /dev/null
cand "$STAGE/cutover-app.env" "juristid-main-web:$TAG_A" python manage.py database_roles --status > "$OUT/S1-neg4.txt" 2>&1; rc=$?
[ "$rc" != 0 ] && grep -q "juristid_app lacks its privileges on 1 relation(s): matters_matter (DELETE)" "$OUT/S1-neg4.txt" \
  && ok S1 "neg 4: a missing business-table privilege is drift (status exit 1)" || bad S1 "neg 4 (S1-neg4.txt)"
SQ "GRANT DELETE ON matters_matter TO juristid_app" > /dev/null
SQ "ALTER ROLE juristid_migrator CREATEDB" > /dev/null
$C --profile ops run --rm --no-deps -T migrate python manage.py migrate --plan < /dev/null > "$OUT/S1-neg5a.txt" 2>&1; rc=$?
[ "$rc" = 2 ] && grep -q "role juristid_migrator has CREATEDB" "$OUT/S1-neg5a.txt" \
  && ok S1 "neg 5: a migrator with an extra attribute: migrate-guard STOP, nothing run" || bad S1 "neg 5a (S1-neg5a.txt)"
SQ "ALTER ROLE juristid_migrator NOCREATEDB" > /dev/null
SQ "GRANT pg_read_all_data TO juristid_migrator" > /dev/null
$C --profile ops run --rm --no-deps -T migrate python manage.py migrate --plan < /dev/null > "$OUT/S1-neg5b.txt" 2>&1; rc=$?
[ "$rc" = 2 ] && grep -q "memberships are \[juristid_owner" "$OUT/S1-neg5b.txt" \
  && ok S1 "neg 5: a migrator with an extra membership: migrate-guard STOP" || bad S1 "neg 5b (S1-neg5b.txt)"
SQ "REVOKE pg_read_all_data FROM juristid_migrator" > /dev/null
seq_name="$(SQ "select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = 'public' and c.relkind = 'S' order by 1 limit 1")"
SQ "GRANT UPDATE ON SEQUENCE public.$seq_name TO juristid_app" > /dev/null
cand "$STAGE/cutover-app.env" "juristid-main-web:$TAG_A" python manage.py database_roles --status > "$OUT/S1-neg6.txt" 2>&1; rc=$?
[ "$rc" != 0 ] && grep -q "holds more than its privileges.*$seq_name (UPDATE)" "$OUT/S1-neg6.txt" \
  && ok S1 "neg 6: UPDATE on a sequence (setval) beyond the runtime's scope is drift" || bad S1 "neg 6 (S1-neg6.txt)"
SQ "REVOKE UPDATE ON SEQUENCE public.$seq_name FROM juristid_app" > /dev/null
$C --profile ops run --rm --no-deps -T -e POSTGRES_USER=juristid -e POSTGRES_PASSWORD="$SUPER_PW" migrate python manage.py migrate --plan < /dev/null > "$OUT/S1-neg7a.txt" 2>&1; rc=$?
[ "$rc" = 2 ] && grep -q "POSTGRES_USER must be exactly juristid_migrator" "$OUT/S1-neg7a.txt" \
  && ok S1 "neg 7: the migrate service with the superuser login: guard STOP" || bad S1 "neg 7a (S1-neg7a.txt)"
cand "$CFG/juristid.env" -e JURISTID_PROCESS_ROLE=migrate -e POSTGRES_ASSUME_ROLE=juristid_owner -e JURISTID_DB_ROLE_ENFORCE=0 \
  "juristid-main-web:$TAG_A" python manage.py check --database default > "$OUT/S1-neg7b.txt" 2>&1
grep -q "juristid.E059" "$OUT/S1-neg7b.txt" && grep -q "the migration process logs in as juristid, designed juristid_migrator" "$OUT/S1-neg7b.txt" \
  && ok S1 "neg 7: a process claiming the migration marker with another login is E059 even unenforced" || bad S1 "neg 7b (S1-neg7b.txt)"
$C --profile ops run --rm --no-deps -T --entrypoint python migrate manage.py database_roles --check < /dev/null > "$OUT/S1-pos-mig.txt" 2>&1
grep -q "^STATE migration login=juristid_migrator acting=juristid_owner process=migrate" "$OUT/S1-pos-mig.txt" \
  && ok S1 "positive: the migrate service is exactly juristid_migrator acting as juristid_owner" || bad S1 "migration positive (S1-pos-mig.txt)"
check S1 "after the negative controls the runtime is exact again" bash -c "docker run --rm --network juristid-main-internal --env-file $CFG/juristid.env --env-file $STAGE/cutover-app.env juristid-main-web:$TAG_A python manage.py database_roles --check < /dev/null"

# -- S2: stage 2 -------------------------------------------------------------------------------------------------------------
log "S2: stage 2"
cp -p "$CFG/juristid.env" "$CFG/juristid.env.bak-w059"
(umask 077 && sed -e "s|^POSTGRES_USER=.*|POSTGRES_USER=juristid_app|" -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$APP_PW|" "$CFG/juristid.env.bak-w059" > "$CFG/juristid.env")
# shellcheck disable=SC2086
up_app > "$OUT/S2-up.log" 2>&1
for s in $APP_SERVICES; do wait_healthy "juristid-main-$s" 240 && ok S2 "$s healthy as juristid_app" || bad S2 "$s not healthy"; done
docker logs juristid-main-web > "$OUT/S2-web-start.log" 2>&1
! grep -q "juristid.[EW]059" "$OUT/S2-web-start.log" && ok S2 "web's start: no W059" || bad S2 "W059 at web start after the switch (S2-web-start.log)"
for s in $ALL_SERVICES; do
  status_of "$s" > "$OUT/S2-status-$s.txt" && grep -q "^STATE split login=juristid_app acting=juristid_app" "$OUT/S2-status-$s.txt" \
    && ok S2 "$s: split, exactly the runtime" || bad S2 "$s status (S2-status-$s.txt)"
done
monitor_db_roles > "$OUT/S2-monitor.txt" 2>&1
grep -q '^db-roles ok every application process' "$OUT/S2-monitor.txt" && ok S2 "monitor: ok (split everywhere)" || bad S2 "monitor (S2-monitor.txt)"
SQ "GRANT TRUNCATE ON matters_entry TO juristid_app" > /dev/null
monitor_db_roles > "$OUT/S2-monitor-drift.txt" 2>&1
grep -q '^db-roles CRIT database-role drift: web:' "$OUT/S2-monitor-drift.txt" && ok S2 "monitor: genuine drift (an extra TRUNCATE) is CRIT, naming the process" || bad S2 "monitor drift (S2-monitor-drift.txt)"
SQ "REVOKE TRUNCATE ON matters_entry FROM juristid_app" > /dev/null
revise s2 > "$OUT/S2-revise.log" 2>&1 && ok S2 "the runtime corrects an entry (revision evidence)" || bad S2 "revise as runtime (S2-revise.log)"
echo "JURISTID_DB_ROLE_ENFORCE=1" >> "$CFG/juristid.env"
# shellcheck disable=SC2086
up_app > /dev/null 2>&1
for s in $APP_SERVICES; do wait_healthy "juristid-main-$s" 240 || bad S2 "$s not healthy with enforcement"; done
ok S2 "stage 4: JURISTID_DB_ROLE_ENFORCE=1, web and the workers serve"
FP2="$(fingerprint)"; note S2 INFO "fingerprint $FP2"

# -- S3: stage 3 -------------------------------------------------------------------------------------------------------------
log "S3: stage 3"
printf '%s\n' "$SUPER_PW2" | "$ROLESQL" generate "$STAGE/rotate.sql" -- $C run --rm --no-deps -T web python -c \
  "import sys; from app.mcp_server.db_role import scram_verifier; print(\"ALTER ROLE juristid PASSWORD '\" + scram_verifier(sys.stdin.readline().strip()) + \"';\"); print('-- juristid-sql: complete')" > /dev/null 2>&1
"$ROLESQL" apply "$STAGE/rotate.sql" > /dev/null 2>&1 && ok S3 "superuser password rotated (as a verifier; the procedure's psql \\password is the interactive equivalent)" || bad S3 "rotation"
envfile "$CFG/juristid-db-init.env" "JURISTID_DB_BOOTSTRAP_PASSWORD=$SUPER_PW2"
hba() { docker exec -i juristid-main-db sh -c 'f=/var/lib/postgresql/18/docker/pg_hba.conf; '"$1"; }
hba 'grep -q "^host all juristid all reject" $f || sed -i "0,/^host/s//host all juristid all reject\nhost/" $f' && SQ "SELECT pg_reload_conf()" > /dev/null
docker run --rm --network juristid-main-internal --env-file "$CFG/juristid.env.bak-w059" "juristid-main-web:$TAG_A" python manage.py database_roles --status < /dev/null > "$OUT/S3-old-env.txt" 2>&1
grep -qiE "password authentication failed|rejects connection|pg_hba.conf rejects" "$OUT/S3-old-env.txt" \
  && ok S3 "the pre-switch juristid.env no longer logs in (rotated + pg_hba reject)" || bad S3 "old env (S3-old-env.txt)"
check S3 "the superuser is still reachable over the local socket" bash -c "$SU -c 'select 1' < /dev/null"
for s in $ALL_SERVICES; do status_has "$s" '^STATE split' || bad S3 "$s left split"; done
ok S3 "the runtime keeps serving through the rotation"

# -- R: an ordinary release with an additive migration, through the kit -----------------------------------------------------
log "R: release B"
tables_a="$(SQ "select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = 'public' and c.relkind in ('r','p')")"
{ sed -e 's/^KIT_DB_ROLE_STAGE=.*/KIT_DB_ROLE_STAGE=split/' -e 's/^KIT_VERIFIER_ROLE=.*/KIT_VERIFIER_ROLE=juristid_verify/' \
    -e "s/^KIT_PUBLIC_TABLES=.*/KIT_PUBLIC_TABLES=$((tables_a + 1))/" ops/kit/expected-state/r108.state
  r_now="$(SQ "select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = 'public' and c.relkind in ('r','p') and has_table_privilege('juristid_verify', c.oid, 'SELECT')")"
  echo "KIT_READER_READABLE_TABLES=$((r_now + 1))"
  echo "KIT_READER_RELATIONS=\"$((r_now + 2))|$((tables_a + 2))\""
} > "$W/split-b.state"
kit_release "$TAG_B" "$W/split-b.state"
(source "$REL/release.env"; source "$REL/expected-state.env"; source "$REL/lib.sh"; kit_default_migrate_plan) > "$OUT/R-kit-plan.txt" 2>&1
grep -q "core.0999_e2e_additive_probe" "$OUT/R-kit-plan.txt" && ! grep -q "juristid.W059" "$OUT/R-kit-plan.txt" \
  && ok R "kit d1 plan for B as the runtime: exactly the additive migration, no W059 preamble" || bad R "kit plan B (R-kit-plan.txt)"
web_image() { docker inspect -f '{{.Config.Image}}' juristid-main-web; }
migrations_n() { SQ "select count(*) from django_migrations"; }
n0="$(migrations_n)"
JURISTID_IMAGE_TAG="$TAG_B" $C run --rm --no-deps -T web python manage.py migrate --no-input < /dev/null > "$OUT/R-web-migrate.txt" 2>&1
[ "$(migrations_n)" = "$n0" ] && grep -qi "must be owner\|permission denied" "$OUT/R-web-migrate.txt" \
  && ok R "after the split web (the runtime) cannot migrate B's migration: refused by PostgreSQL, nothing applied" || bad R "web migrate after the split (R-web-migrate.txt)"
mv "$CFG/juristid-migrate.env" "$W/juristid-migrate.env.aside"
refused R "d2-migrate, declared split, juristid-migrate.env missing" d2
check R "… nothing migrated, A still serving" bash -c "[ \"$(migrations_n)\" = $n0 ] && [ \"\$(docker inspect -f '{{.Config.Image}}' juristid-main-web)\" = juristid-main-web:$TAG_A ]"
grep -v '^POSTGRES_ASSUME_ROLE=' "$W/juristid-migrate.env.aside" > "$W/incomplete.env"; (umask 077 && cp "$W/incomplete.env" "$CFG/juristid-migrate.env"); rm -f "$W/incomplete.env"
chmod 600 "$CFG/juristid-migrate.env"
refused R "d2-migrate, declared split, juristid-migrate.env without POSTGRES_ASSUME_ROLE" d2
check R "… nothing migrated, A still serving" test "$(migrations_n)" = "$n0" -a "$(web_image)" = "juristid-main-web:$TAG_A"
(umask 077 && cp "$W/juristid-migrate.env.aside" "$CFG/juristid-migrate.env"); rm -f "$W/juristid-migrate.env.aside"
SQ "CREATE TABLE public.e2e_foreign_owned (i int)" > /dev/null   # a relation the superuser made by hand: the grants cannot cover it
d2 > "$OUT/R-d2-grant-fail.txt" 2>&1; rc=$?
[ "$rc" = 2 ] && grep -q "the runtime grants were not applied or not exact" "$OUT/R-d2-grant-fail.txt" && grep -q "A migration WAS applied before this STOP" "$OUT/R-d2-grant-fail.txt" \
  && ok R "d2-migrate: grant verification fails (a foreign-owned table) → STOP before the swap; the additive migration stays" || bad R "grant failure (R-d2-grant-fail.txt)"
check R "… A still serving after the grant STOP" test "$(web_image)" = "juristid-main-web:$TAG_A"
for s in $ALL_SERVICES; do
  status_of "$s" > "$OUT/R-status-after-stop-$s.txt"
  grep -q '^STATE drift login=juristid_app' "$OUT/R-status-after-stop-$s.txt" && grep -q 'e2e_foreign_owned' "$OUT/R-status-after-stop-$s.txt" \
    && ok R "$s after the grant STOP: drift naming the unowned table (the monitor would be CRIT), still serving A" || bad R "$s status after the grant STOP"
done
SQ "DROP TABLE public.e2e_foreign_owned" > /dev/null
d2 > "$OUT/R-d2.txt" 2>&1 && grep -q "PASS db roles: declared split" "$OUT/R-d2.txt" && grep -q "STATE split login=juristid_app acting=juristid_app" "$OUT/R-d2.txt" \
  && grep -q "PASS reader:" "$OUT/R-d2.txt" && grep -q "PASS sequences juristid_verify" "$OUT/R-d2.txt" \
  && ok R "d2-migrate re-run, declared split: migrate service, grants exact, runtime exact, verifier shape PASS" || bad R "d2 split (R-d2.txt)"
export JURISTID_IMAGE_TAG="$TAG_B"
# shellcheck disable=SC2086
up_app > "$OUT/R-swap.log" 2>&1
for s in $APP_SERVICES; do wait_healthy "juristid-main-$s" 240 && ok R "swap: $s healthy on B" || bad R "swap: $s"; done
$C exec -T web python manage.py shell -c "from django.db import connection
c = connection.cursor(); c.execute(\"INSERT INTO core_e2eadditiveprobe (note) VALUES ('runtime') RETURNING id\"); print('probe', c.fetchone()[0])" < /dev/null > "$OUT/R-probe.txt" 2>&1 \
  && ok R "the runtime writes the release's new table and its sequence (default privileges + re-asserted grants)" || bad R "probe (R-probe.txt)"
check R "business and revision evidence preserved across the release" test "$(fingerprint)" = "$FP2"
revise r > /dev/null 2>&1 && FPR="$(fingerprint)" && ok R "a correction recorded on B"

# -- C: ordinary code rollback to A (the additive migration stays) ------------------------------------------------------------
log "C: code rollback"
export JURISTID_IMAGE_TAG="$TAG_A"
# shellcheck disable=SC2086
up_app > "$OUT/C-up.log" 2>&1
for s in $APP_SERVICES; do wait_healthy "juristid-main-$s" 240 && ok C "$s healthy on A (code rollback, no migration reversed)" || bad C "$s"; done
check C "core.0999_e2e_additive_probe is still applied and its table still there" bash -c "[ \"\$(docker exec -i juristid-main-db psql -X -At -U juristid -d juristid -c \"select count(*) from django_migrations where app = 'core' and name = '0999_e2e_additive_probe'\" < /dev/null)\" = 1 ] && docker exec -i juristid-main-db psql -X -At -U juristid -d juristid -c 'select count(*) from core_e2eadditiveprobe' < /dev/null"
check C "business and revision evidence preserved by the code rollback" test "$(fingerprint)" = "$FPR"
for s in $ALL_SERVICES; do status_has "$s" "^STATE split login=juristid_app" && ok C "$s on A: split, exact (the extra table's grants included)" || bad C "$s status on A"; done
revise c > /dev/null 2>&1 && ok C "a correction recorded on A after the rollback"
FPC="$(fingerprint)"

# -- E: recovery onto a new cluster after the split ---------------------------------------------------------------------------
log "E: recovery"
# shellcheck disable=SC2024 # the log is the runner's, written by the runner
sudo --preserve-env scripts/deploy/juristid-backup.sh --project juristid-main --compose-file "$COMPOSE_FILE" --data-root "$DATA" --backup-root "$BACKUPS" \
  --minimum-free-mib 64 --allow-empty evidence --allow-empty legacy-source > "$OUT/E-backup.log" 2>&1 \
  && ok E "juristid-backup.sh after the split (superuser over the local socket, unchanged)" || bad E "backup (E-backup.log)"
SET="$(sudo find "$BACKUPS/sets" -mindepth 1 -maxdepth 1 -type d ! -name '*.partial' | sort | tail -n 1)"
[ -n "$SET" ] && ok E "the new backup set found: $SET" || { bad E "no finished backup set under $BACKUPS/sets"; exit 1; }
# shellcheck disable=SC2086
$C stop $ALL_SERVICES db > /dev/null 2>&1; $C rm -f db > /dev/null 2>&1
sudo mv "$DATA/postgres" "$W/postgres-lost"; sudo install -d -m 755 "$DATA/postgres"
$C --env-file "$CFG/juristid.env" up -d db > /dev/null 2>&1; sleep 8
docker logs juristid-main-db > "$OUT/E-init-runtime-env.log" 2>&1
grep -q "superuser password is not specified" "$OUT/E-init-runtime-env.log" && ok E "recovery: --env-file juristid.env (the runtime's) cannot initialise the new cluster" || bad E "init with juristid.env (E-init-runtime-env.log)"
$C rm -sf db > /dev/null 2>&1; sudo rm -rf "$DATA/postgres"; sudo install -d -m 755 "$DATA/postgres"
$C --env-file "$CFG/juristid-db-init.env" up -d db > /dev/null 2>&1
wait_healthy juristid-main-db 90 && ok E "the new cluster initialised with juristid-db-init.env (the rotated password)" || { bad E "init"; exit 1; }
docker exec -i juristid-main-db sh -c 'PGPASSWORD="$(cat)" psql -X -h 127.0.0.1 -U juristid -d juristid -Atc "select rolsuper from pg_roles where rolname = current_user"' <<< "$SUPER_PW2" > "$OUT/E-super.txt" 2>&1
grep -qx t "$OUT/E-super.txt" && ok E "privileged identity: juristid, superuser, the rotated password" || bad E "superuser on the new cluster"
$C up -d --no-build db > /dev/null 2>&1; wait_healthy juristid-main-db 90
rm -f "$STAGE"/*.sql
"$ROLESQL" generate "$STAGE/recover-roles.sql" -- $C run --rm --no-deps -T web python manage.py database_roles --print-bootstrap-sql --passwords-stdin \
  < "$STAGE/cutover-stage.pw" > /dev/null 2>&1
{ printf 'CREATE ROLE juristid_mcp LOGIN;\nCREATE ROLE juristid_mcp_writer LOGIN;\nCREATE ROLE juristid_verify LOGIN;\n-- juristid-sql: complete\n'; } > "$STAGE/recover-mcp.sql"; chmod 600 "$STAGE/recover-mcp.sql"
"$ROLESQL" apply "$STAGE/recover-roles.sql" "$STAGE/recover-mcp.sql" > "$OUT/E-roles.log" 2>&1 && ok E "roles before the restore (generate-then-apply)" || bad E "roles (E-roles.log)"
# shellcheck disable=SC2024 # the log is the runner's, written by the runner
sudo --preserve-env scripts/deploy/juristid-restore.sh --project juristid-main --compose-file "$COMPOSE_FILE" --set "$SET" --backup-root "$BACKUPS" \
  --data-root "$DATA" --database-only > "$OUT/E-restore.log" 2>&1 && ok E "juristid-restore.sh (one transaction)" || bad E "restore (E-restore.log)"
for k in mcp:juristid-mcp.env:mcp_db_role:juristid_mcp writer:juristid-mcp-writer.env:mcp_writer_db_role:juristid_mcp_writer verify:juristid-verify.env:mcp_db_role:juristid_verify; do
  IFS=: read -r name f cmd role <<< "$k"
  sed -n 's/^POSTGRES_PASSWORD=//p' "$CFG/$f" | "$ROLESQL" generate "$STAGE/re-$name.sql" -- $C run --rm --no-deps -T web python manage.py "$cmd" \
    --print-sql --role "$role" --owner juristid_owner --password-stdin > /dev/null 2>&1
done
"$ROLESQL" apply "$STAGE/re-mcp.sql" "$STAGE/re-writer.sql" "$STAGE/re-verify.sql" > "$OUT/E-mcp.log" 2>&1 && ok E "MCP roles and the verifier re-asserted for juristid_owner" || bad E "MCP re-assert (E-mcp.log)"
$C --profile ops run --rm --no-deps -T migrate python manage.py database_roles --apply-runtime-grants < /dev/null > "$OUT/E-grants.log" 2>&1 \
  && ok E "runtime grants as the migrator on the recovered database" || bad E "grants (E-grants.log)"
# shellcheck disable=SC2086
up_app > /dev/null 2>&1
for s in $APP_SERVICES; do wait_healthy "juristid-main-$s" 240 || bad E "$s not healthy after recovery"; done
for s in $ALL_SERVICES; do status_has "$s" "^STATE split login=juristid_app acting=juristid_app" && ok E "$s: unprivileged identity juristid_app, exact" || bad E "$s after recovery"; done
check E "the recovered database is owned by juristid_owner; juristid_app is no superuser" test "$(db_owner)/$(SQ "select rolsuper from pg_roles where rolname = 'juristid_app'")" = "juristid_owner/f"
check E "business and revision evidence identical after the recovery" test "$(fingerprint)" = "$FPC"
$C --profile ops run --rm --no-deps -T --entrypoint python migrate manage.py database_roles --check < /dev/null > "$OUT/E-mig.txt" 2>&1
grep -q "^STATE migration login=juristid_migrator acting=juristid_owner" "$OUT/E-mig.txt" && ok E "the migrator acts as the owner on the recovered cluster" || bad E "migrator after recovery (E-mig.txt)"

# -- RB: role rollback after rotation and pg_hba reject (R3 on the recovered cluster = R5) -----------------------------------
log "RB: role rollback"
hba 'grep -q "^host all juristid all reject" $f || sed -i "0,/^host/s//host all juristid all reject\nhost/" $f' && SQ "SELECT pg_reload_conf()" > /dev/null
ok RB "pg_hba reject for juristid in place before the rollback (as after stage 3)"
hba 'sed -i "/^host all juristid all reject$/d" $f' && SQ "SELECT pg_reload_conf()" > /dev/null
rm -f "$STAGE"/*.sql
"$ROLESQL" generate "$STAGE/rb-roles.sql" -- $C run --rm --no-deps -T web python manage.py database_roles --print-rollback-sql --previous-owner juristid < /dev/null > /dev/null 2>&1
"$ROLESQL" generate "$STAGE/rb-mcp.sql" -- $C run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --owner juristid < /dev/null > /dev/null 2>&1
"$ROLESQL" generate "$STAGE/rb-writer.sql" -- $C run --rm --no-deps -T web python manage.py mcp_writer_db_role --print-sql --owner juristid < /dev/null > /dev/null 2>&1
"$ROLESQL" generate "$STAGE/rb-verify.sql" -- $C run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --role juristid_verify --owner juristid < /dev/null > /dev/null 2>&1
"$ROLESQL" apply "$STAGE/rb-roles.sql" "$STAGE/rb-mcp.sql" "$STAGE/rb-writer.sql" "$STAGE/rb-verify.sql" > "$OUT/RB-apply.log" 2>&1 \
  && ok RB "rollback SQL (generate-then-apply) through the local socket" || bad RB "rollback apply (RB-apply.log)"
(umask 077 && sed -e "s|^POSTGRES_USER=.*|POSTGRES_USER=juristid|" -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$SUPER_PW2|" -e '/^JURISTID_DB_ROLE_ENFORCE=/d' "$CFG/juristid.env" > "$CFG/juristid.env.new") && mv "$CFG/juristid.env.new" "$CFG/juristid.env"
rm -f "$CFG/juristid-migrate.env"
# shellcheck disable=SC2086
up_app > /dev/null 2>&1
for s in $APP_SERVICES; do wait_healthy "juristid-main-$s" 240 && ok RB "$s healthy as the superuser with the ROTATED password" || bad RB "$s"; done
for s in $ALL_SERVICES; do status_has "$s" "^STATE pre-cutover login=juristid " && ok RB "$s: pre-cutover again" || bad RB "$s status after rollback"; done
check RB "the database is owned by juristid again; the runtime holds nothing" test "$(db_owner)/$(SQ "select count(*) from information_schema.role_table_grants where grantee = 'juristid_app'")" = "juristid/0"
check RB "business and revision evidence preserved by the role rollback" test "$(fingerprint)" = "$FPC"
kit_release "$TAG_A" ops/kit/expected-state/r108.state
d2 > "$OUT/RB-d2.txt" 2>&1 && ok RB "kit d2-migrate, declared superuser, PASS after the rollback" || bad RB "d2 after rollback (RB-d2.txt)"
"$ROLESQL" cleanup "$STAGE" > /dev/null && check RB "the staging directory holds no generated or password file after cleanup" bash -c "[ -z \"\$(ls -A $STAGE)\" ]"

# -- secrets --------------------------------------------------------------------------------------------------------------------
log "secrets"
if grep -rF -f "$W/all-passwords.txt" "$OUT" > /dev/null 2>&1; then bad secrets "a generated password appears in the evidence"; else ok secrets "no generated password in any log or evidence file"; fi
echo
awk -F'\t' '{c[$2]++} END {for (k in c) printf "%s %d\n", k, c[k]}' "$STEPS" | sort | tee "$OUT/summary.txt"
! grep -q $'\tFAIL\t' "$STEPS"
