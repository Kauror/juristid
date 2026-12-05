#!/usr/bin/env bash
# ops/kit/d1-gates.sh — the release-independent core of a kit's d1 (preflight, load, plan): the gates every release runs in the
# same order, built from ops/kit/lib.sh. A release's own d1 (its payload pins, schema proofs, preflight) runs AFTER this core and
# only when it passed. Safe to re-run at any point: the baseline is written once to $REL/d1.baseline/ and reused, each run logs to
# its own $REL/d1.runs/<n>-<time>/, and the phase journal $REL/STATE says how far it got.
#
#   bash $REL/d1-gates.sh            (with $REL/release.env, expected-state.env and lib.sh beside it, as build.sh lays them out)
#
# What d1 may change on the host: the checkout (PREVIOUS -> TARGET, detached), $REL/, the host lock (taken, and released on EVERY
# exit, a STOP included, when it still holds this run's token). Never the database, never a container, never cron.
# Exit: 0 every gate passed (phase d1-pass); 2 STOP (the reason, then the safe next step from kit_resume_advice).
#
# The host commands are variables so that tests/e2e-kit.sh can run the generated kit against synthetic states:
#   KIT_GIT, KIT_DOCKER (identity), SQ (psql -At as the owner of the catalogue reads), KIT_MIGRATE_PLAN (prints `manage.py migrate
#   --plan` run in the TARGET image), KIT_INFRA_HASH (prints the infrastructure fingerprint of the running PREVIOUS release),
#   KIT_HOST_LOCK, KIT_LOCK_CHECK (host-lock-check.sh), KIT_NOW_UTC (tests only).
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
source "$HERE/release.env"
# shellcheck source=/dev/null
source "$HERE/expected-state.env"
# shellcheck source=ops/kit/lib.sh
source "$HERE/lib.sh"
: "${REL:?release.env sets REL}" "${REPO:?release.env sets REPO}" "${PREVIOUS:?release.env sets PREVIOUS}"
: "${KIT_TARGET_SHA:?}" "${KIT_TARGET_IMAGE:?}" "${KIT_TARGET_IMAGE_ID:?}" "${KIT_EXPECTED_PLAN:?release.env declares the plan block}"
KIT_GIT="${KIT_GIT:-git}"
KIT_HOST_LOCK="${KIT_HOST_LOCK:-/tmp/juristid-host-lock}"
KIT_LOCK_CHECK="${KIT_LOCK_CHECK:-$HERE/host-lock-check.sh}"
export HOST_LOCK="$KIT_HOST_LOCK"   # host-lock-check.sh reads the same path
KIT_MIGRATE_PLAN="${KIT_MIGRATE_PLAN:-kit_default_migrate_plan}"
KIT_INFRA_HASH="${KIT_INFRA_HASH:-kit_default_infra_hash}"
SQ="${SQ:-docker exec -i juristid-main-db psql -U juristid -d juristid -At -v ON_ERROR_STOP=1}"
LOCK_TOKEN="d1-$$-$(date -u +%s)"; LOCK_HELD=0

kit_default_migrate_plan() { "${KIT_DOCKER:-docker}" run --rm --network juristid-main_default --env-file "$REPO/deploy/unraid-main/juristid.env" "$KIT_TARGET_IMAGE_ID" python manage.py migrate --plan 2>&1; }
kit_default_infra_hash() { "${KIT_DOCKER:-docker}" ps --filter label=com.docker.compose.project=juristid-main --format '{{.Names}} {{.Image}}' | LC_ALL=C sort; }

release_lock() {
  if [ "$LOCK_HELD" = 1 ] && [ -f "$KIT_HOST_LOCK" ] && grep -qF "run=$LOCK_TOKEN " "$KIT_HOST_LOCK"; then
    rm -f "$KIT_HOST_LOCK" && echo "host lock released (this run's token)"
  elif [ "$LOCK_HELD" = 1 ]; then
    echo "NOTE: $KIT_HOST_LOCK no longer holds this run's token — left alone"
  fi
  LOCK_HELD=0
}
trap release_lock EXIT
stop() {
  echo "STOP: $*"
  release_lock
  echo "--- the safe next step:"; kit_resume_advice; kit_state_show | sed 's/^/STATE /'
  echo "=== END d1 (stopped) $(date -u +%FT%TZ)"
  exit 2
}

kit_d1_layout_guard 2>&1 || stop "the release directory is not in the kit's own layout (above)"
RUN="$(kit_run_dir_new)" || stop "cannot create a run directory under $REL/d1.runs"
exec > >(tee "$RUN/d1.log") 2>&1
echo "=== START d1 $(date -u +%FT%TZ) target=$KIT_TARGET_SHA image=$KIT_TARGET_IMAGE_ID previous=$PREVIOUS run=$RUN"

echo "== 1. window and locks"
kit_window_gate d1 || stop "outside d1's window"
KIT_LOCK_REPORT="$RUN/host-lock-check.txt" kit_host_lock_guard "$KIT_LOCK_CHECK" || stop "the host lock is not free (above)"
( set -o noclobber; printf 'owner=%s kit=%s run=%s token=r96 d1 pid=%s %s\n' "${USER:-root}@$(uname -n)" "$(head -1 "$HERE/VERSION" 2> /dev/null | cut -d' ' -f1)" "$LOCK_TOKEN" "$$" "$(date -u +%FT%TZ)" > "$KIT_HOST_LOCK" ) 2> /dev/null \
  || stop "could not take $KIT_HOST_LOCK (another run took it just now)"
LOCK_HELD=1; echo "host lock taken ($LOCK_TOKEN)"
kit_state_mark d1-start

echo "== 2. the checkout: PREVIOUS (first run) or TARGET (a re-run)"
head_now="$("$KIT_GIT" -C "$REPO" rev-parse HEAD 2> /dev/null)" || head_now=""
case "$head_now" in
  "$PREVIOUS") AT_PREVIOUS=1; echo "checkout at PREVIOUS $PREVIOUS (first run: the previous state is still observable)";;
  "$KIT_TARGET_SHA") AT_PREVIOUS=0; echo "checkout already at TARGET (a re-run: the previous state is read from d1.baseline/)";;
  *) stop "the checkout is [${head_now:-unreadable}], neither PREVIOUS nor TARGET — another session moved it; ask before touching it";;
esac
[ -z "$("$KIT_GIT" -C "$REPO" status --porcelain 2> /dev/null)" ] || stop "the checkout is dirty — do not touch it"

echo "== 3. the write-once baseline (taken only while PREVIOUS is still what runs)"
kit_record_once infra-previous.txt "$AT_PREVIOUS" "$KIT_INFRA_HASH" || stop "the PREVIOUS infrastructure record (above)"
kit_baseline_verify || stop "d1.baseline/ does not match its MANIFEST"

echo "== 4. move the checkout (only from PREVIOUS)"
if [ "$AT_PREVIOUS" = 1 ]; then
  "$KIT_GIT" -C "$REPO" checkout -q --detach "$KIT_TARGET_SHA" || stop "git checkout TARGET failed"
  kit_state_mark d1-checkout-moved
fi

echo "== 5. exact identity of what was loaded"
kit_identity_check loaded || stop "the checkout or the loaded image is not exactly TARGET (above)"

echo "== 6. migrate --plan: strict parse, compared with the declared plan"
"$KIT_MIGRATE_PLAN" > "$RUN/migrate-plan.txt" 2>&1 || stop "migrate --plan failed (its output: $RUN/migrate-plan.txt)"
got="$(kit_plan_block "$RUN/migrate-plan.txt")" || stop "migrate --plan printed something other than the declared preamble and a plan (above; $RUN/migrate-plan.txt)"
[ "$got" = "$KIT_EXPECTED_PLAN" ] || { printf 'got:\n%s\ndeclared:\n%s\n' "$got" "$KIT_EXPECTED_PLAN"; stop "the migration plan is not the declared one"; }
echo "PASS plan: $(head -1 <<<"$got")$( [ "$(wc -l <<<"$got")" -gt 1 ] && echo " … $(($(wc -l <<<"$got") - 1)) line(s)")"

echo "== 7. MCP privilege shapes from the declared state"
bad=0
kit_reader_shape || bad=1
kit_writer_shape || bad=1
kit_sequence_shape "$KIT_READER_ROLE" "$KIT_READER_SEQUENCE_PRIVS" || bad=1
kit_sequence_shape "$KIT_WRITER_ROLE" "$KIT_WRITER_SEQUENCE_PRIVS" || bad=1
[ "$bad" = 0 ] || stop "the MCP roles are not the declared shape — r109 changes no role; Kaur decides"

kit_state_mark d1-pass
echo "=== END d1 PASS $(date -u +%FT%TZ)"
kit_state_show | sed 's/^/STATE /'
