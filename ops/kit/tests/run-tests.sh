#!/usr/bin/env bash
# shellcheck disable=SC2034  # variables set here are read by the sourced lib.sh functions under test
# ops/kit self-test: every lib.sh function against synthetic deployment states. No host, no database, no network:
# psql is a shell function that prints fixture rows; docker is never called; time is KIT_NOW_UTC; locks live in a temp dir.
#   bash tests/run-tests.sh            -> «RESULT: N passed, 0 failed (k skipped: reason)»; exit 0 only when nothing failed
# The r108 cases are reproduced from the deployed kit's own logs (evidence/production-20261203, evidence/night-20261204).
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
KIT="$(cd "$HERE/.." && pwd)"
FX="$HERE/fixtures"
# shellcheck source=/dev/null
source "$KIT/expected-state/r108.state"
# shellcheck source=/dev/null
source "$KIT/lib.sh"
PASSED=0; FAILED=0; SKIPPED=0; SKIPS=""
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
ok() { PASSED=$((PASSED + 1)); echo "ok    $*"; }
bad() { FAILED=$((FAILED + 1)); echo "FAIL  $*"; }
skip() { SKIPPED=$((SKIPPED + 1)); SKIPS="$SKIPS$*; "; echo "skip  $*"; }
# expect_rc WANT NAME CMD… — run CMD, compare its exit status
expect_rc() { local want="$1" name="$2" rc=0; shift 2; "$@" > "$WORK/out" 2> "$WORK/err" || rc=$?; if [ "$rc" = "$want" ]; then ok "$name"; else bad "$name (rc $rc, want $want): $(head -c 300 "$WORK/out" "$WORK/err" | tr '\n' ' ')"; fi; }
out_has() { if grep -qF -- "$2" "$WORK/out" "$WORK/err"; then ok "$1"; else bad "$1: «$2» not in [$(cat "$WORK/out" "$WORK/err" | tr '\n' ' ' | head -c 400)]"; fi; }

echo "== 1. migrate --plan (kit_plan_block)"
P="$FX/plan"; W059="$P/w059-production-20261203.txt"
want_block="$(printf 'Planned operations:\nmatters.0055_entry_revision_occurred_at\n    Add field occurred_at to entryrevision')"
expect_rc 0 "the real production W059 preamble (d1 #1, 3.12) is accepted" kit_plan_block "$W059"
[ "$(cat "$WORK/out")" = "$want_block" ] && ok "… and exactly the plan block is printed" || bad "plan block printed: [$(cat "$WORK/out")]"
sed -n '/^Planned operations:$/,$p' "$W059" > "$WORK/clean.txt"
expect_rc 0 "a plan with no preamble (the rehearsal's shape)" kit_plan_block "$WORK/clean.txt"
printf 'No planned migration operations.\n' > "$WORK/none.txt"
expect_rc 0 "«No planned migration operations.» (a no-migration release)" kit_plan_block "$WORK/none.txt"
{ head -3 "$W059"; cat "$WORK/none.txt"; } > "$WORK/w059-none.txt"
expect_rc 1 "a header and WARNINGS: without any check is refused" kit_plan_block "$WORK/w059-none.txt"
{ sed -n 1,5p "$W059"; cat "$WORK/none.txt"; } > "$WORK/w059-none-ok.txt"
expect_rc 0 "W059 preamble before «No planned migration operations.»" kit_plan_block "$WORK/w059-none-ok.txt"
neg() { # NAME SEDSCRIPT — mutate the production text and expect a refusal with an empty stdout
  sed "$2" "$W059" > "$WORK/neg.txt"
  local rc=0; kit_plan_block "$WORK/neg.txt" > "$WORK/out" 2> "$WORK/err" || rc=$?
  if [ "$rc" = 1 ] && [ ! -s "$WORK/out" ]; then ok "refused: $1"; else bad "not refused: $1 (rc $rc, out [$(cat "$WORK/out")])"; fi
}
neg "ERRORS: instead of WARNINGS:" 's/^WARNINGS:$/ERRORS:/'
neg "another check id (juristid.W060)" 's/juristid\.W059/juristid.W060/'
neg "a Django core check (models.W042)" 's/(juristid\.W059)/(models.W042)/'
neg "W059 with a different message" 's/The application is connected/The application was connected/'
neg "the HINT line removed" '/HINT:/d'
neg "W059 twice" '/HINT:/{p;s/.*/?: (juristid.W059) The application is connected to PostgreSQL as role x/;}'
neg "an extra preamble line" '1i Some unexpected output'
neg "a second «Planned operations:» block" '$a Planned operations:'
neg "the plan block missing" '/^Planned operations:$/,$d'
neg "a HINT without a check" '/^?: (juristid/d'
# the deployed r108_plan_block, for comparison: it accepts W059 with ANY message, a duplicated W059 and a HINT without a check
r108_plan_block() {
  local f="$1" pre
  pre="$(tr -d '\r' < "$f" | sed -n '/^Planned operations:$/q;p' | sed '/^[[:space:]]*$/d')"
  if [ -n "$pre" ] && grep -qvE '^(System check identified some issues:|WARNINGS:|\?: \(juristid\.W059\) .*|[[:space:]]+HINT: .*)$' <<<"$pre"; then return 1; fi
  tr -d '\r' < "$f" | sed -n '/^Planned operations:$/,$p' | sed '/^[[:space:]]*$/d'
}
sed '/^?: (juristid/d' "$W059" > "$WORK/hint-only.txt"
if r108_plan_block "$WORK/hint-only.txt" > /dev/null && ! kit_plan_block "$WORK/hint-only.txt" > /dev/null 2>&1; then ok "difference shown: r108_plan_block accepts a bare HINT preamble, kit_plan_block refuses it"; else bad "the r108/next difference on a bare HINT did not reproduce"; fi

echo "== 2. MCP privilege shapes (kit_reader_shape / kit_writer_shape), r106 shape from the declared state"
# a synthetic catalogue: 187 ordinary tables, the 15 withheld, the view; the writer's 21; rows built per case
mk_reader() { # extra sed to apply -> rows on stdout
  { for i in $(seq -w 1 187); do echo "t$i|r|t|"; done
    for t in $KIT_READER_WITHHELD; do echo "$t|r|f|"; done
    echo "accounts_user_mcp|v|t|"; } | LC_ALL=C sort | sed "${1:-}"
}
mk_writer() {
  { for i in $(seq -w 1 187); do echo "t$i|r|f|"; done
    for t in $KIT_READER_WITHHELD; do echo "$t|r|f|"; done
    echo "accounts_user_mcp|v|t|"; } | LC_ALL=C sort > "$WORK/w0"
  # the declared readable tables are named among the t-numbers' places: rename the rest of them
  local i=1 out; out="$(cat "$WORK/w0")"
  for t in $KIT_WRITER_READABLE; do
    [ "$t" = accounts_user_mcp ] && continue
    out="$(sed "s/^t$(printf '%03d' "$i")|r|f|/$t|r|t|/" <<<"$out")"; i=$((i + 1))
  done
  out="$(sed -e 's/^audit_securityauditevent|r|t|$/audit_securityauditevent|r|t|INSERT/' -e 's/^mcp_writes_mcpwritecounter|r|t|$/mcp_writes_mcpwritecounter|r|t|INSERT,UPDATE/' \
    -e 's/^mcp_writes_mcpwriteevent|r|t|$/mcp_writes_mcpwriteevent|r|t|INSERT/' -e 's/^mcp_writes_mcpwriteproposal|r|t|$/mcp_writes_mcpwriteproposal|r|t|INSERT/' -e 's/^mcp_writes_mcptoolcall|r|t|$/mcp_writes_mcptoolcall|r|t|INSERT/' <<<"$out")"
  LC_ALL=C sort <<<"$out" | sed "${1:-}"
}
SQ=fake_psql
fake_psql() { cat "$WORK/catalogue"; }
reader_case() { mk_reader "$2" > "$WORK/catalogue"; expect_rc "$1" "reader: $3" kit_reader_shape; }
writer_case() { mk_writer "$2" > "$WORK/catalogue"; expect_rc "$1" "writer: $3" kit_writer_shape; }
reader_case 0 "" "the declared shape (15 withheld incl. accounts_user, 187|202 + view = 188|203) passes"
out_has "reader PASS names 188|203" "= 188|203"
reader_case 1 's/^accounts_user|r|f|$/accounts_user|r|t|/' "accounts_user readable again (the r105 shape) fails"
reader_case 1 's/^django_session|r|f|$/django_session|r|t|/' "a withheld table readable fails"
reader_case 1 '$a zz_new_table|r|f|' "an undeclared new table (unreadable: no default privilege) fails — not «accept 203»"
reader_case 1 '$a zz_new_table|r|t|' "an undeclared new readable table fails"
reader_case 1 's/^t001|r|t|$/t001|r|t|INSERT/' "an INSERT anywhere fails"
reader_case 1 's/^t002|r|t|$/t002|r|t|TRUNCATE/' "a TRUNCATE anywhere fails"
reader_case 1 '/^accounts_user_mcp|/d' "the view missing fails"
reader_case 1 's/^accounts_user_mcp|v|t|$/accounts_user_mcp|v|f|/' "the view unreadable fails"
reader_case 1 '$a zz_view|v|t|' "a second readable view fails"
reader_case 1 's/^t003|r|t|$/t003|r|f|/' "one ordinary table not readable fails (186)"
# the r104 frozen pins on the same correct catalogue: what the r108 night reported as 4 of its 5 FAILs
mk_reader "" > "$WORK/catalogue"
total=$(wc -l < "$WORK/catalogue"); readable=$(awk -F'|' '$3=="t"' "$WORK/catalogue" | wc -l)
if [ "$readable|$total" = "188|203" ] && [ "$readable" != $((total - 13)) ]; then ok "the r104 pins on the correct shape: readable = total − 13 and 168|181 both FAIL (188|203) — the night's F-3, reproduced"; else bad "r104-pin reproduction: $readable|$total"; fi
writer_case 0 "" "the r106 writer shape (21 readable incl. the view, 5 tables / 6 privileges) passes"
writer_case 1 's/^t100|r|f|$/t100|r|t|/' "the writer reading one more table fails"
writer_case 1 's/^matters_matter|r|t|$/matters_matter|r|t|UPDATE/' "the writer updating a business table fails"
writer_case 1 's/^mcp_writes_mcpwritecounter|r|t|INSERT,UPDATE$/mcp_writes_mcpwritecounter|r|t|INSERT/' "the writer missing UPDATE on its counter fails"
writer_case 1 's/^mcp_writes_mcpwriteproposal|r|t|INSERT$/mcp_writes_mcpwriteproposal|r|t|INSERT,UPDATE/' "the writer updating a proposal fails (only web ends one)"
writer_case 1 's/^accounts_user|r|f|$/accounts_user|r|t|/' "the writer reading accounts_user fails"
writer_case 1 's/^audit_securityauditevent|r|t|INSERT$/audit_securityauditevent|r|t|INSERT,DELETE/' "a DELETE on the audit table fails"

echo "== 3. business counts (kit_growth_check): the 4.12 night, SENT_2026 234 -> 238"
seq -f 'R%04g' 1 234 > "$WORK/base"
{ cat "$WORK/base"; printf '2026_254\n2026_265\n2026_274\n2026_276\n'; } > "$WORK/now"
printf '2026_254\n2026_265\n2026_274\n2026_276\n' > "$WORK/why"
expect_rc 0 "+4, each an applied sync «sent» decision of the night (2026_254/265/274/276) — PASS, not a WARN" kit_growth_check SENT_2026 "$WORK/base" "$WORK/now" "$WORK/why"
out_has "the tally says 234 -> 238" "234 -> 238 (4 entered, 0 left"
printf '2026_254\n2026_265\n2026_274\n' > "$WORK/why3"
expect_rc 1 "+4 with one Teema no record explains — FAIL naming it" kit_growth_check SENT_2026 "$WORK/base" "$WORK/now" "$WORK/why3"
out_has "the unexplained Teema is named" "2026_276"
grep -v '^R0007$' "$WORK/base" > "$WORK/now-down"
expect_rc 1 "a Teema leaving the population unexplained (234 -> 233) — FAIL" kit_growth_check SENT_2026 "$WORK/base" "$WORK/now-down" "$WORK/why"
{ grep -v '^R0007$' "$WORK/base"; echo 2026_254; } > "$WORK/swap"
expect_rc 1 "an equal count (234 -> 234) that hides a swap — FAIL (a count pin would PASS here)" kit_growth_check SENT_2026 "$WORK/base" "$WORK/swap" "$WORK/why"
printf 'R0007\n2026_254\n' > "$WORK/why-swap"
expect_rc 0 "the same swap with both Teemad named by the night's records (a void + a send) — PASS" kit_growth_check SENT_2026 "$WORK/base" "$WORK/swap" "$WORK/why-swap"

echo "== 4. SKIPPED-READONLY accounting (kit_readonly_skips) on the 4.12 night's own log"
NIGHT="$FX/readonly/night-e-r105-skips.txt"
expect_rc 0 "the 4.12 night: exactly the 5 declared skips" kit_readonly_skips "$NIGHT"
expect_rc 0 "the night-check log's prefixed form («e_r105_readonly.py: …»)" kit_readonly_skips "$FX/readonly/night-r108-skips.txt"
{ cat "$NIGHT"; echo "SKIPPED-READONLY  /arvamused/ for the head: 200 — the page needs a database write; this session is read-only (not a PASS)"; } > "$WORK/extra.txt"
expect_rc 1 "a sixth, undeclared skip — FAIL (a check silently stopped running)" kit_readonly_skips "$WORK/extra.txt"
grep -v 'teemad/uus' "$NIGHT" > "$WORK/missing.txt"
expect_rc 1 "/teemad/uus/ NOT skipped — FAIL (its write went through, or the shim is not in force)" kit_readonly_skips "$WORK/missing.txt"
{ cat "$NIGHT"; grep 'teemad/uus' "$NIGHT"; } > "$WORK/twice.txt"
expect_rc 1 "a declared skip seen twice — FAIL" kit_readonly_skips "$WORK/twice.txt"

echo "== 5. d1 baseline records (kit_record_once): the 3.12 d1 #1 -> #2 -> #3 sequence"
REL="$WORK/rel1"; mkdir -p "$REL"
hash3() { printf 'db 1111\nmcp-tunnel 3333\ntunnel 2222\n'; }
expect_rc 0 "d1 #1 at r107: the infra-hash record is written once" kit_record_once hash-infra-previous.txt 1 hash3
[ -f "$REL/d1.baseline/hash-infra-previous.txt" ] && { [ ! -w "$REL/d1.baseline/hash-infra-previous.txt" ] || [ "$(id -u)" = 0 ]; } && ok "… read-only (444)" || bad "the record is not read-only"
mkdir -p "$REL/d1.runs/1-x" && echo "STOP W059" > "$REL/d1.runs/1-x/d1.log"
mv "$REL/d1.runs/1-x" "$WORK/aside"   # what the operator did to $REL/d1 on 3.12 — now only a run's own log goes
expect_rc 0 "d1 #2 after the checkout moved (AT_PREVIOUS=0): the record is reused, not re-observed" kit_record_once hash-infra-previous.txt 0 false
[ "$(cat "$WORK/out")" = "$REL/d1.baseline/hash-infra-previous.txt" ] && ok "… the same file" || bad "reused path: $(cat "$WORK/out")"
expect_rc 0 "the whole baseline verifies" kit_baseline_verify
expect_rc 1 "a record missing after the move — refused with the restore-by-copy instruction" kit_record_once monitor-record.txt 0 false
out_has "the instruction says cp -p, never mv" "cp -p"
chmod 644 "$REL/d1.baseline/hash-infra-previous.txt"; echo "db 9999" >> "$REL/d1.baseline/hash-infra-previous.txt"
expect_rc 1 "a record edited after it was written — refused" kit_record_once hash-infra-previous.txt 0 false
REL="$WORK/rel2"; mkdir -p "$REL"
kit_record_once a.txt 1 hash3 > /dev/null; touch "$REL/d1.baseline/stray.txt"
expect_rc 1 "an unlisted file in the baseline — refused" kit_baseline_verify
REL="$WORK/rel3"; mkdir -p "$REL/d1.baseline-moved"
expect_rc 1 "a moved/renamed d1 directory is refused before any gate" kit_d1_layout_guard
REL="$WORK/rel4"; mkdir -p "$REL/d1.runs" "$REL/d1.baseline"; : > "$REL/d1.log"
expect_rc 0 "the kit's own layout passes the guard" kit_d1_layout_guard
: > "$REL/d1-gates.sh"; : > "$REL/d1-preflight-load-plan.sh"
expect_rc 0 "… with the kit's own d1-*.sh scripts beside it (files, not a moved d1 directory; found by e2e E1)" kit_d1_layout_guard
d="$(kit_run_dir_new)"; d2="$(kit_run_dir_new)"
[ -d "$d" ] && [ -d "$d2" ] && [ "$d" != "$d2" ] && ok "each run gets its own directory ($(basename "$d"), $(basename "$d2"))" || bad "run dirs: $d $d2"
# the deployed r108 logic on the same sequence: the record lived in $REL/d1, which the operator moved -> STOP (d1 #2, 05:32Z)
REL="$WORK/rel5"; OUT="$REL/d1"; mkdir -p "$OUT"; hash3 > "$OUT/hash-infra-previous.txt"; mv "$OUT" "$REL/d1.stopped-w059"; mkdir -p "$OUT"
HEAD_NOW=target; HOST_CHECKOUT_BEFORE=r107
if [ ! -s "$OUT/hash-infra-previous.txt" ] && [ "$HEAD_NOW" != "$HOST_CHECKOUT_BEFORE" ]; then ok "the r108 logic reproduces the 3.12 d1 #2 STOP «no hash recorded and the checkout is not at r107»"; else bad "r108 hashgate not reproduced"; fi

echo "== 6. interrupted deployment (kit_state_mark / kit_resume_advice)"
REL="$WORK/rel6"; mkdir -p "$REL"
expect_rc 0 "no journal: advice" kit_resume_advice; out_has "nothing ran" "nothing ran"
for p in d1-start d1-checkout-moved; do kit_state_mark "$p"; done
expect_rc 0 "d1 stopped after the checkout moved" kit_resume_advice; out_has "names the safe next step" "Never move d1.baseline/"
kit_state_mark d1-pass; kit_state_mark d2-start; kit_state_mark d2-backup-verified; kit_state_mark d2-migrated
expect_rc 0 "d2 interrupted after the migrate" kit_resume_advice; out_has "never migrate back" "NEVER migrate back"
expect_rc 1 "an unknown phase is refused" kit_state_mark d3-whatever
: > "$WORK/lockfile"; KIT_HOST_LOCK="$WORK/lockfile" kit_resume_advice > "$WORK/out"; out_has "a lock left behind is pointed at host-lock-check" "host-lock-check.sh"

echo "== 7. one timing table (kit_window_gate)"
win() { KIT_NOW_UTC="$2" expect_rc "$1" "$3 at $2 UTC" kit_window_gate "$3"; }
win 0 05:14 d1; win 0 19:09 d1; win 1 19:10 d1; win 0 19:19 d2; win 1 19:20 d2; win 0 19:43 accept; win 1 19:44 accept
win 1 20:35 d1; win 1 22:10 read; win 0 04:10 read; win 1 23:45 d2; win 0 23:31 read
[ "$(kit_hm "$(kit_latest_start d1)")" = 19:10 ] && ok "d1's latest start derives to 19:10 (r108 hand-set 19:00)" || bad "d1 latest start $(kit_hm "$(kit_latest_start d1)")"

echo "== 8. locks (kit_cycle_lock_state / kit_host_lock_guard with the r108 host-lock-check.sh)"
if command -v flock > /dev/null && [ -f "$KIT/host-lock-check.sh" ]; then
  export HOST_LOCK="$WORK/host-lock" CYCLE_LOCK="$WORK/cycle.lock" LOCK_LOG_DIR="$WORK/locklog"; mkdir -p "$LOCK_LOG_DIR"
  [ "$(kit_cycle_lock_state "$CYCLE_LOCK")" = absent ] && ok "cycle lock absent" || bad "cycle absent"
  : > "$CYCLE_LOCK"; [ "$(kit_cycle_lock_state "$CYCLE_LOCK")" = free ] && ok "cycle lock file without a holder = free (a stale file is not a held lock)" || bad "cycle free"
  ( exec 9> "$CYCLE_LOCK"; flock -x 9; sleep 5 ) & holder=$!; sleep 1
  [ "$(kit_cycle_lock_state "$CYCLE_LOCK")" = held ] && ok "cycle lock held by a live flock = held" || bad "cycle held"
  kill "$holder" 2> /dev/null; wait "$holder" 2> /dev/null
  KIT_NOW_UTC=05:30 expect_rc 0 "no host lock" kit_host_lock_guard "$KIT/host-lock-check.sh"
  printf 'owner=root@KOCORP kit=r109 token=r96 d1 pid=999999 2026-12-04T05:14:02Z\n' > "$HOST_LOCK"
  KIT_NOW_UTC=20:10 expect_rc 1 "a STOP's lock with a dead owner (r104 d1 #1, 30.11) is STALE" kit_host_lock_guard "$KIT/host-lock-check.sh"
  out_has "… with the clear command and the minutes left before the backup" "BEFORE 20:45 UTC (35 min left)"
  printf 'owner=root@KOCORP kit=r109 token=r96 d1 pid=%s 2026-12-04T05:14:02Z\n' "$$" > "$HOST_LOCK"
  KIT_NOW_UTC=05:30 expect_rc 1 "a lock whose owner lives is reported held" kit_host_lock_guard "$KIT/host-lock-check.sh"
  out_has "… as a live owner" "LIVE owner"
  rm -f "$HOST_LOCK"
else
  skip "section 8 needs flock and host-lock-check.sh (Linux); run on KOCORP"
fi

echo "== 9. run_in_web.sh starts every streamed script read-only and proves it first (OPS-14)"
mkdir -p "$WORK/bin" "$WORK/rel9/acceptance108"
cp "$KIT/acceptance/run_in_web.sh" "$WORK/rel9/acceptance108/"
printf 'print("persona prelude")\n' > "$WORK/rel9/acceptance108/persona_prelude.py"
printf 'print("the check")\n' > "$WORK/rel9/acceptance108/x.py"
cat > "$WORK/bin/docker" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$@" > "$DOCKER_ARGS"; cat > "$DOCKER_STDIN"
SH
chmod +x "$WORK/bin/docker"
DOCKER_ARGS="$WORK/args" DOCKER_STDIN="$WORK/stdin" PATH="$WORK/bin:$PATH" REL="$WORK/rel9" bash "$WORK/rel9/acceptance108/run_in_web.sh" x.py > /dev/null 2>&1
grep -qx 'PGOPTIONS=-c default_transaction_read_only=on' "$WORK/args" && ok "docker exec carries PGOPTIONS=-c default_transaction_read_only=on" || bad "no PGOPTIONS in [$(tr '\n' ' ' < "$WORK/args")]"
grep -q 'from django.db import connection' <<<"$(head -1 "$WORK/stdin")" && grep -q "raise SystemExit('STOP: this session is NOT read-only" "$WORK/stdin" && ok "the write probe runs before the persona prelude and the check" || bad "probe missing"
[ "$(grep -n 'the check' "$WORK/stdin" | cut -d: -f1)" -gt "$(grep -n 'READ-ONLY session proven' "$WORK/stdin" | cut -d: -f1)" ] && ok "… and before the check itself" || bad "probe order"
if python3 -c pass > /dev/null 2>&1; then python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" "$WORK/stdin" && ok "the streamed program parses as Python" || bad "the streamed program does not parse"; else skip "python3 absent: the streamed program was not parsed"; fi

echo "== 10. exact revision and image identity (kit_identity_check)"
T40=c4beea3a0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a; P40=b24030be0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a
TID="sha256:$(printf 'a%.0s' $(seq 64))"; PID="sha256:$(printf 'b%.0s' $(seq 64))"
# shims answering as the host would; FAKE_* say what each command prints (empty = the command fails)
fake_git() { [ "$1 $3 $4" = "-C rev-parse HEAD" ] && [ -n "$FAKE_HEAD" ] && echo "$FAKE_HEAD"; }
fake_docker() {
  case "$1" in
    image) [ -n "$FAKE_IMG" ] && echo "$FAKE_IMG";;
    run) [ "$5" = "$KIT_TARGET_IMAGE_ID" ] && [ -n "$FAKE_BAKED" ] && echo "$FAKE_BAKED";;
    inspect) [ -n "$FAKE_CIMG" ] && echo "$FAKE_CIMG";;
    exec) [ -n "$FAKE_CSHA" ] && echo "$FAKE_CSHA";;
    *) return 1;;
  esac
}
id_reset() { KIT_GIT=fake_git; KIT_DOCKER=fake_docker; REPO=/repo; KIT_TARGET_IMAGE=juristid-main-web:c4beea3a
  KIT_TARGET_SHA="$T40"; KIT_TARGET_IMAGE_ID="$TID"; FAKE_HEAD="$T40"; FAKE_IMG="$TID"; FAKE_BAKED="$T40"; FAKE_CIMG="$TID"; FAKE_CSHA="$T40"; }
id_reset; expect_rc 0 "loaded: checkout, loaded image and its baked /app/GIT_SHA all exactly TARGET" kit_identity_check loaded
id_reset; expect_rc 0 "serving: the web container runs TARGET's image id and says TARGET" kit_identity_check serving
id_reset; KIT_TARGET_SHA=c4beea3a; expect_rc 1 "a short sha is refused (r108 compared 8-hex prefixes)" kit_identity_check loaded
id_reset; KIT_TARGET_SHA=main; expect_rc 1 "a branch name is refused" kit_identity_check loaded
id_reset; KIT_TARGET_IMAGE_ID=juristid-main-web:c4beea3a; expect_rc 1 "an image tag instead of sha256:<64 hex> is refused" kit_identity_check loaded
id_reset; FAKE_HEAD="$P40"; expect_rc 1 "the checkout still at PREVIOUS fails" kit_identity_check loaded
out_has "… naming the revision it found" "$P40"
id_reset; FAKE_IMG="$PID"; expect_rc 1 "the tag pointing at another image (a re-tag or a rebuild) fails" kit_identity_check loaded
id_reset; FAKE_IMG=""; expect_rc 1 "the image not loaded fails" kit_identity_check loaded
id_reset; FAKE_BAKED="$P40"; expect_rc 1 "an image whose baked /app/GIT_SHA is another revision fails" kit_identity_check loaded
id_reset; FAKE_BAKED=""; expect_rc 1 "an image with no /app/GIT_SHA fails (unreadable is not a match)" kit_identity_check loaded
id_reset; FAKE_CIMG="$PID"; expect_rc 1 "serving: PREVIOUS's image still running (swap not done) fails" kit_identity_check serving
id_reset; FAKE_CIMG=""; expect_rc 1 "serving: no web container fails" kit_identity_check serving
id_reset; FAKE_CSHA="${T40:0:39}0"; expect_rc 1 "serving: a revision differing in the last hex digit fails" kit_identity_check serving
id_reset; expect_rc 1 "an unknown stage is refused" kit_identity_check swapped
unset FAKE_HEAD FAKE_IMG FAKE_BAKED FAKE_CIMG FAKE_CSHA KIT_GIT KIT_DOCKER

echo "== 11. sequence privileges and ownership (kit_sequence_shape)"
# the fake answers the sequence query from $WORK/seqs and the ownership query from $WORK/owned
fake_seq_psql() { case "$*" in *"relkind = 'S'"*) cat "$WORK/seqs";; *) cat "$WORK/owned";; esac; }
SQ=fake_seq_psql
seq_case() { # WANT ROLE DECLARED NAME SEQS OWNED
  printf '%b' "$5" > "$WORK/seqs"; printf '%b' "$6" > "$WORK/owned"
  expect_rc "$1" "sequences $2: $4" kit_sequence_shape "$2" "$3"
}
S3='audit_securityauditevent_id_seq|f|\nmatters_entry_id_seq|f|\nmcp_writes_mcpwritecounter_id_seq|f|\n'
seq_case 0 mcp_db_role "$KIT_READER_SEQUENCE_PRIVS" "the declared shape: no privilege on any sequence, owns nothing" "$S3" ""
out_has "… and the PASS counts the sequences it looked at" "3 public sequence(s)"
seq_case 0 mcp_writer_db_role "$KIT_WRITER_SEQUENCE_PRIVS" "the writer: none either (its inserts use identity columns)" "$S3" ""
seq_case 1 mcp_db_role "" "USAGE on one sequence (nextval possible: the r108 table check never looked) fails" \
  'audit_securityauditevent_id_seq|f|\nmatters_entry_id_seq|f|USAGE\n' ""
out_has "… naming sequence:privilege" "matters_entry_id_seq:USAGE"
seq_case 1 mcp_db_role "" "UPDATE (setval) on one sequence fails" 'matters_entry_id_seq|f|UPDATE\n' ""
seq_case 1 mcp_db_role "" "SELECT alone (currval/last_value) fails too: only the declaration is allowed" 'matters_entry_id_seq|f|SELECT\n' ""
seq_case 1 mcp_writer_db_role "" "the role owning a sequence fails (an owner can grant itself anything)" 'matters_entry_id_seq|t|USAGE,SELECT,UPDATE\n' "matters_entry_id_seq\n"
seq_case 1 mcp_db_role "" "the role owning a table (no sequence involved) fails" "$S3" "zz_scratch\n"
seq_case 1 mcp_writer_db_role "mcp_writes_mcpwritecounter_id_seq:USAGE" "a declared privilege that is missing fails" "$S3" ""
seq_case 0 mcp_writer_db_role "mcp_writes_mcpwritecounter_id_seq:USAGE" "… and passes when it is held exactly" \
  'audit_securityauditevent_id_seq|f|\nmcp_writes_mcpwritecounter_id_seq|f|USAGE\n' ""
seq_case 0 mcp_db_role "" "no sequences at all, nothing held: passes (counts nothing frozen)" "" ""
SQ=fake_psql

echo "== 12. machine-readable phase state (kit_state_show)"
REL="$WORK/rel12"; mkdir -p "$REL"
st() { kit_state_show | grep "^$1=" | cut -d= -f2-; }
[ "$(st FURTHEST)|$(st NEXT)|$(st PHASES)|$(st AT)" = "none|run-d1|0|-" ] && ok "no journal: FURTHEST=none NEXT=run-d1 PHASES=0 AT=-" || bad "empty state: $(kit_state_show | tr '\n' ' ')"
kit_state_mark d1-start; kit_state_mark d1-checkout-moved
[ "$(st NEXT)|$(st MIGRATED)|$(st SERVING)" = "rerun-d1|no|previous" ] && ok "d1 stopped after the checkout moved (r108 d1 #1): NEXT=rerun-d1, nothing migrated, PREVIOUS serves" || bad "d1 moved: $(kit_state_show | tr '\n' ' ')"
[[ "$(st AT)" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$ ]] && ok "AT is the UTC time of the furthest mark" || bad "AT [$(st AT)]"
kit_state_mark d1-pass; [ "$(st NEXT)" = run-d2 ] && ok "d1 passed: NEXT=run-d2" || bad "d1-pass next $(st NEXT)"
kit_state_mark d2-start; kit_state_mark d2-backup-verified; [ "$(st NEXT)|$(st MIGRATED)" = "rerun-d2|no" ] && ok "d2 stopped with a verified backup: NEXT=rerun-d2, MIGRATED=no" || bad "d2 backup"
kit_state_mark d2-migrated; [ "$(st NEXT)|$(st MIGRATED)|$(st SERVING)" = "owner-decides|yes|previous" ] && ok "d2 interrupted after the migrate: NEXT=owner-decides, MIGRATED=yes, PREVIOUS serves" || bad "d2 migrated: $(kit_state_show | tr '\n' ' ')"
kit_state_mark d2-swapped; [ "$(st NEXT)|$(st SERVING)" = "accept|target" ] && ok "swapped: NEXT=accept, SERVING=target" || bad "swapped"
kit_state_mark accept-pass; [ "$(st NEXT)|$(st PHASES)" = "night-check|8" ] && ok "accepted: NEXT=night-check, all 8 marks" || bad "accepted: $(kit_state_show | tr '\n' ' ')"
[ "$(kit_state_show | grep -cvE '^(FURTHEST|AT|PHASES|NEXT|MIGRATED|SERVING)=[^ ]+$')" = 0 ] && ok "every line is KEY=VALUE with no spaces (parseable by «. <(kit_state_show)»)" || bad "unparseable line"
REL="$WORK/rel12b"; mkdir -p "$REL"; kit_state_mark d1-start; kit_state_mark d1-start
[ "$(st NEXT)|$(st PHASES)" = "rerun-d1|2" ] && ok "a d1 run twice (r108 d1 #1 then #2): still rerun-d1, both marks kept" || bad "twice"

echo "== 13. verdicts (kit_verdict_summary): a real failure is never a skip, a skip never a pass"
V="$WORK/verdicts"; NIGHT="$FX/readonly/night-e-r105-skips.txt"
{ printf 'PASS a\nPASS b\n'; cat "$NIGHT"; } > "$V"
expect_rc 0 "passes + exactly the declared skips = ACCEPTED" kit_verdict_summary "$V"
out_has "… the skips are reported apart from the passes" "2 passed, 0 failed, 5 skipped by declaration"
{ printf 'PASS a\nFAIL b: 500\n'; cat "$NIGHT"; } > "$V"; expect_rc 1 "one FAIL = NOT ACCEPTED" kit_verdict_summary "$V"
{ printf 'PASS a\nSKIP b: could not connect\n'; cat "$NIGHT"; } > "$V"; expect_rc 1 "a «SKIP» in another form (a hidden failure) = NOT ACCEPTED" kit_verdict_summary "$V"
out_has "… and the odd skip is quoted" "could not connect"
{ printf 'PASS a\nSKIPPED b: no fixture\n'; cat "$NIGHT"; } > "$V"; expect_rc 1 "«SKIPPED b» is not SKIPPED-READONLY = NOT ACCEPTED" kit_verdict_summary "$V"
{ printf 'PASS a\n'; cat "$NIGHT"; echo "SKIPPED-READONLY  /arvamused/ for the head: 200 — needs a database write; this session is read-only (not a PASS)"; } > "$V"
expect_rc 1 "a check that became write-dependent (an undeclared SKIPPED-READONLY) = NOT ACCEPTED" kit_verdict_summary "$V"
{ printf 'PASS a\n'; grep -v 'teemad/uus' "$NIGHT"; } > "$V"; expect_rc 1 "a declared skip missing = NOT ACCEPTED" kit_verdict_summary "$V"
cat "$NIGHT" > "$V"; expect_rc 1 "only skips, no PASS (a truncated log) = NOT ACCEPTED" kit_verdict_summary "$V"
: > "$V"; expect_rc 1 "an empty log = NOT ACCEPTED" kit_verdict_summary "$V"
expect_rc 1 "a missing log = NOT ACCEPTED" kit_verdict_summary "$WORK/no-such-log"

echo "== 14. run_in_web.sh with the verifier role (KIT_VERIFY_ENV_FILE): credentials on stdin only, role proven first"
VENV="$WORK/verify.env"; VPW='s3cret-Verifier-pw'
printf 'POSTGRES_USER=juristid_verify\nPOSTGRES_PASSWORD=%s\n' "$VPW" > "$VENV"; chmod 600 "$VENV"
KIT_VERIFY_ENV_FILE="$VENV" DOCKER_ARGS="$WORK/args" DOCKER_STDIN="$WORK/stdin" PATH="$WORK/bin:$PATH" REL="$WORK/rel9" bash "$WORK/rel9/acceptance108/run_in_web.sh" x.py > "$WORK/out" 2>&1
grep -qx 'from django.db import connections as _v_cs' <<<"$(head -1 "$WORK/stdin")" && ok "the role switch is the first thing the streamed program does" || bad "role switch not first: $(head -1 "$WORK/stdin")"
[ "$(grep -n "current_user, session_user" "$WORK/stdin" | cut -d: -f1)" -lt "$(grep -n 'READ-ONLY session proven' "$WORK/stdin" | cut -d: -f1)" ] && ok "… the role is proven before the write probe and the check" || bad "verifier order"
! grep -qF "$VPW" "$WORK/args" && ok "the password is not in docker's argv" || bad "password in argv"
! grep -qF "$VPW" "$WORK/stdin" "$WORK/out" && ok "… nor in clear on stdin or in the log (hex-encoded on stdin only)" || bad "password in clear"
grep -qF "$(printf '%s' "$VPW" | od -An -tx1 | tr -d ' \n')" "$WORK/stdin" && ok "… and it reaches the program" || bad "password not streamed"
grep -qF "'permission denied' not in str(_e)" "$WORK/stdin" && ok "the probe accepts a privilege refusal as proof (the verifier's own error)" || bad "probe does not accept permission denied"
if python3 -c pass > /dev/null 2>&1; then python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" "$WORK/stdin" && ok "the verifier program parses as Python" || bad "verifier program does not parse"; else skip "python3 absent: the verifier program was not parsed"; fi
chmod 644 "$VENV"
rc=0; KIT_VERIFY_ENV_FILE="$VENV" DOCKER_ARGS="$WORK/args" DOCKER_STDIN="$WORK/stdin" PATH="$WORK/bin:$PATH" REL="$WORK/rel9" bash "$WORK/rel9/acceptance108/run_in_web.sh" x.py > "$WORK/out" 2>&1 || rc=$?
[ "$rc" = 2 ] && grep -qF "must be mode 600" "$WORK/out" && ok "a credentials file readable by others is refused" || bad "644 accepted (rc $rc)"
printf 'POSTGRES_USER=Bad Name\nPOSTGRES_PASSWORD=x\n' > "$VENV"; chmod 600 "$VENV"
rc=0; KIT_VERIFY_ENV_FILE="$VENV" DOCKER_ARGS="$WORK/args" DOCKER_STDIN="$WORK/stdin" PATH="$WORK/bin:$PATH" REL="$WORK/rel9" bash "$WORK/rel9/acceptance108/run_in_web.sh" x.py > "$WORK/out" 2>&1 || rc=$?
[ "$rc" = 2 ] && ok "a role name that is not an identifier is refused (nothing is interpolated into Python)" || bad "bad role name accepted"

echo "RESULT: $PASSED passed, $FAILED failed${SKIPPED:+ ($SKIPPED skipped: ${SKIPS:-none})}"
[ "$FAILED" = 0 ]
