#!/usr/bin/env bash
# ops/kit/d2-migrate.sh — the release-independent migration core of a kit's d2 (PR #792 review, P2-03).
#
# A release's own d2 (its window, backup and pre-migration proofs) calls this AFTER its verified backup and BEFORE its swap:
#
#   bash $REL/d2-migrate.sh                       migrate everything the plan holds
#   bash $REL/d2-migrate.sh matters 0056_x …      migrate BY NAME (app and migration pairs), as r103-r108 did
#
# What it runs is the path the release takes, chosen by the DECLARED stage (KIT_DB_ROLE_STAGE in expected-state.env) and only
# after the catalogue and the host's migrator env file agree with it (lib.sh kit_db_role_stage_check):
#
#   superuser  (before the cutover)  `run --rm --no-deps -T web python manage.py migrate …` as juristid.env's login, as today;
#                                     then `database_roles --status` must report the known pre-cutover state, not drift.
#   split      (after stage 1)       `--profile ops run --rm --no-deps -T migrate python manage.py migrate …` (migrate-guard.sh:
#                                     the migrator, SET ROLE juristid_owner, confirmed by the database before anything runs);
#                                     `… migrate python manage.py database_roles --apply-runtime-grants` (exact, rolls back on a
#                                     gap); then, as the RUNTIME itself, `run --rm --no-deps -T web python manage.py
#                                     database_roles --check` must say «STATE split login=juristid_app acting=juristid_app»;
#                                     and, when the release declares the kit's verifier (KIT_VERIFIER_ROLE), its exact shape.
#
# What it may change: the schema (the release's additive migrations) and, in split, the runtime's grants (re-asserted). Never a
# container that serves: the swap is the release's next step and runs only when this exits 0, so on ANY STOP the PREVIOUS image
# keeps serving. A migration that was applied before a STOP stays applied (additive; never migrate back — the rollback policy in
# deploy/unraid-main/DATABASE-ROLE-CUTOVER.md «Rollback»).
# Exit: 0 migrated (or nothing to migrate) and verified; 2 STOP.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
source "$HERE/release.env"
# shellcheck source=/dev/null
source "$HERE/expected-state.env"
# shellcheck source=ops/kit/lib.sh
source "$HERE/lib.sh"
: "${REL:?release.env sets REL}" "${REPO:?release.env sets REPO}" "${KIT_TARGET_IMAGE:?}" "${KIT_TARGET_SHA:?}"
SQ="${SQ:-docker exec -i juristid-main-db psql -U juristid -d juristid -At -v ON_ERROR_STOP=1}"
OUT="$REL/d2-migrate.runs/$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir -p "$OUT" || { echo "STOP: cannot create $OUT"; exit 2; }
# The compose project reads the host's env files from KIT_CONFIG_DIR, never from the checkout.
KIT_COMPOSE_ENV="JURISTID_ENV_FILE=$KIT_CONFIG_DIR/juristid.env JURISTID_MIGRATE_ENV_FILE=$KIT_CONFIG_DIR/juristid-migrate.env ${KIT_COMPOSE_ENV:-}"
MIGRATED=0

stop() {
  echo "STOP: $*"
  if [ "$MIGRATED" = 1 ]; then
    echo "      A migration WAS applied before this STOP. It stays (additive); NEVER migrate back. PREVIOUS keeps serving on the"
    echo "      expanded schema: nothing was swapped. Kaur decides (DATABASE-ROLE-CUTOVER.md «Rollback»)."
  else
    echo "      Nothing was migrated and nothing was swapped: PREVIOUS keeps serving, the schema is as it was."
  fi
  echo "=== END d2-migrate (stopped) $(date -u +%FT%TZ) logs=$OUT"
  exit 2
}

echo "=== START d2-migrate $(date -u +%FT%TZ) target=$KIT_TARGET_SHA image=$KIT_TARGET_IMAGE stage=${KIT_DB_ROLE_STAGE:-undeclared}"
[ $(($# % 2)) = 0 ] || stop "migrations are named in pairs: APP MIGRATION …"

echo "== 1. the declared database-role stage against the catalogue and the host"
kit_db_role_stage_check || stop "the database-role stage is not the declared one (above) — no migration path is safe"
if [ "$KIT_DB_ROLE_STAGE" = split ]; then
  SERVICE=(--profile ops run --rm --no-deps -T migrate)
else
  SERVICE=(run --rm --no-deps -T web)
fi

echo "== 2. migrate as the $KIT_DB_ROLE_STAGE path: ${SERVICE[*]}"
if [ "$#" = 0 ]; then
  set -- "" ""
fi
while [ "$#" -gt 0 ]; do
  app="$1" name="$2"; shift 2
  log="$OUT/migrate${app:+-$app}.txt"; rc=0
  # shellcheck disable=SC2086 # an empty app/name means «everything», no argument at all
  kit_compose "${SERVICE[@]}" python manage.py migrate $app $name --no-input > "$log" 2>&1 < /dev/null || rc=$?
  sed 's/^/  | /' "$log"
  # In the journal at once: a later pair that fails must not leave it saying nothing was applied.
  # A migration that prints has its «OK» on another line, so a run that ended well needs no «OK».
  if [ "$MIGRATED" = 0 ] && { grep -qE '^  Applying .* OK$' "$log" || { [ "$rc" = 0 ] && grep -qE '^  Applying ' "$log"; }; }; then
    MIGRATED=1; kit_state_mark d2-migrated
  fi
  [ "$rc" = 0 ] || stop "migrate ${app:-(all)} ${name} failed rc=$rc ($log)"
done
if [ "$MIGRATED" = 1 ]; then echo "PASS migrate: applied"; else echo "PASS migrate: nothing to apply"; fi

if [ "$KIT_DB_ROLE_STAGE" = split ]; then
  echo "== 3. the runtime's grants, re-asserted as the owner (through the migrator) and verified exactly"
  kit_compose --profile ops run --rm --no-deps -T migrate python manage.py database_roles --apply-runtime-grants \
    > "$OUT/grants.txt" 2>&1 < /dev/null || { sed 's/^/  | /' "$OUT/grants.txt"; stop "the runtime grants were not applied or not exact ($OUT/grants.txt); they rolled back"; }
  sed 's/^/  | /' "$OUT/grants.txt"
  echo "== 4. as the runtime itself: exactly juristid_app, exactly its grants"
  kit_compose run --rm --no-deps -T web python manage.py database_roles --check > "$OUT/runtime-check.txt" 2>&1 < /dev/null
  rc=$?; sed 's/^/  | /' "$OUT/runtime-check.txt"
  [ "$rc" = 0 ] && grep -qx "STATE split login=$KIT_RUNTIME_ROLE acting=$KIT_RUNTIME_ROLE process=web" "$OUT/runtime-check.txt" \
    || stop "the runtime is not exactly $KIT_RUNTIME_ROLE with exactly its grants ($OUT/runtime-check.txt)"
  if [ -n "${KIT_VERIFIER_ROLE:-}" ]; then
    echo "== 5. the kit's verifier role ($KIT_VERIFIER_ROLE), declared active: the reader's shape, no sequence, owns nothing"
    KIT_READER_ROLE="$KIT_VERIFIER_ROLE" kit_reader_shape || stop "the verifier role is not the reader's shape"
    kit_sequence_shape "$KIT_VERIFIER_ROLE" "" || stop "the verifier role holds a sequence privilege or owns something"
  else
    echo "== 5. the kit's verifier role: not declared active by this release (KIT_VERIFIER_ROLE empty) — not checked"
  fi
else
  echo "== 3. before the cutover: the runtime is the known pre-cutover state, not drift"
  kit_compose run --rm --no-deps -T web python manage.py database_roles --status > "$OUT/runtime-status.txt" 2>&1 < /dev/null
  rc=$?; sed 's/^/  | /' "$OUT/runtime-status.txt"
  [ "$rc" = 0 ] && grep -q '^STATE pre-cutover ' "$OUT/runtime-status.txt" \
    || stop "declared superuser, but the runtime does not report the pre-cutover state ($OUT/runtime-status.txt)"
fi
kit_state_mark d2-grants-verified
echo "=== END d2-migrate PASS $(date -u +%FT%TZ) logs=$OUT — the release's swap may follow"
