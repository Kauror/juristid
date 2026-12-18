#!/usr/bin/env bash
# ops/kit/tests/e2e-kit.sh — build a kit with build.sh and run the GENERATED kit's d1-gates.sh against isolated synthetic
# deployment states: a fake host (checkout, loaded image, catalogue, migrate --plan output) made of shim executables in a temp dir.
# No host, no database, no docker, no network. Linux (flock, ps, GNU tar); run on KOCORP or in CI.
#   bash ops/kit/tests/e2e-kit.sh     -> «E2E: N passed, 0 failed»; exit 0 only when nothing failed
# Reproduces both r108 d1 interruptions of 3.12 and shows the generated kit handles each safely:
#   d1 #1 (05:14Z) STOPped on migrate --plan's juristid.W059 preamble after the checkout had moved;
#   d1 #2 (05:32Z) STOPped because $REL/d1 (holding the r107 hash record) had been moved aside, and the checkout was no longer r107.
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
KIT_SRC="$(cd "$HERE/.." && pwd)"
FX="$HERE/fixtures"
PASSED=0; FAILED=0
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
ok() { PASSED=$((PASSED + 1)); echo "ok    $*"; }
bad() { FAILED=$((FAILED + 1)); echo "FAIL  $*"; }
check() { local name="$1"; shift; if "$@"; then ok "$name"; else bad "$name"; return 1; fi; }

PREV=680251c185026f400ee5c1809338ba919aa2182a
TGT=c4beea3a3c2327714eed06e41a4fcb13ee3c1a27
OTHER=1111111111111111111111111111111111111111
TID="sha256:$(printf 'a%.0s' $(seq 64))"; WRONG_ID="sha256:$(printf 'b%.0s' $(seq 64))"
PLAN_0055="$(printf 'Planned operations:\nmatters.0055_entry_revision_occurred_at\n    Add field occurred_at to entryrevision')"

# ---- the synthetic host: every answer comes from a file under $H, so each case edits a file ----
H="$W/host"; B="$W/bin"; mkdir -p "$H" "$B"
cat > "$B/git" <<'SH'
#!/usr/bin/env bash
# git -C REPO rev-parse HEAD | status --porcelain | checkout -q --detach SHA
shift 2
case "$1" in
  rev-parse) cat "$FAKE_HOST/HEAD";;
  status) cat "$FAKE_HOST/DIRTY" 2> /dev/null; true;;
  checkout) echo "$4" > "$FAKE_HOST/HEAD"; echo "$4" >> "$FAKE_HOST/checkouts";;
  *) exit 1;;
esac
SH
cat > "$B/docker" <<'SH'
#!/usr/bin/env bash
case "$1" in
  image) cat "$FAKE_HOST/IMAGE_ID";;
  run) [ "$5" = "$(cat "$FAKE_HOST/IMAGE_ID")" ] && cat "$FAKE_HOST/BAKED_SHA";;
  inspect) cat "$FAKE_HOST/SERVING_ID";;
  exec) cat "$FAKE_HOST/SERVING_SHA";;
  *) exit 1;;
esac
SH
cat > "$B/psql" <<'SH'
#!/usr/bin/env bash
# the catalogue reads of lib.sh, answered from files; any other statement is refused (d1 must not run one)
q="$*"
case "$q" in
  *"relkind = 'S'"*) case "$q" in *"'$READER'"*) cat "$FAKE_HOST/seq-reader";; *) cat "$FAKE_HOST/seq-writer";; esac;;
  *"has_any_column_privilege"*) case "$q" in *"'$READER'"*) cat "$FAKE_HOST/cat-reader";; *) cat "$FAKE_HOST/cat-writer";; esac;;
  *"pg_get_userbyid(c.relowner) = "*) cat "$FAKE_HOST/owned";;
  *) echo "unexpected statement: $q" >&2; echo "$q" >> "$FAKE_HOST/unexpected-sql"; exit 1;;
esac
SH
printf '#!/usr/bin/env bash\ncat "$FAKE_HOST/plan.txt"\n' > "$B/migrate-plan"
printf '#!/usr/bin/env bash\ncat "$FAKE_HOST/infra.txt"\n' > "$B/infra-hash"
chmod +x "$B"/*

# ---- catalogue rows in the declared r108 shape (same construction as run-tests.sh section 2) ----
# shellcheck source=/dev/null
source "$KIT_SRC/expected-state/r108.state"
{ for i in $(seq -w 1 187); do echo "t$i|r|t|"; done; for t in $KIT_READER_WITHHELD; do echo "$t|r|f|"; done
  echo "accounts_user_mcp|v|t|"; } | LC_ALL=C sort > "$W/cat-reader.ok"
out="$( { for i in $(seq -w 1 187); do echo "t$i|r|f|"; done; for t in $KIT_READER_WITHHELD; do echo "$t|r|f|"; done; echo "accounts_user_mcp|v|t|"; } | LC_ALL=C sort)"
i=1; for t in $KIT_WRITER_READABLE; do [ "$t" = accounts_user_mcp ] && continue; out="$(sed "s/^t$(printf '%03d' "$i")|r|f|/$t|r|t|/" <<<"$out")"; i=$((i + 1)); done
sed -e 's/^audit_securityauditevent|r|t|$/audit_securityauditevent|r|t|INSERT/' -e 's/^mcp_writes_mcpwritecounter|r|t|$/mcp_writes_mcpwritecounter|r|t|INSERT,UPDATE/' \
  -e 's/^mcp_writes_mcpwriteevent|r|t|$/mcp_writes_mcpwriteevent|r|t|INSERT/' -e 's/^mcp_writes_mcpwriteproposal|r|t|$/mcp_writes_mcpwriteproposal|r|t|INSERT/' -e 's/^mcp_writes_mcptoolcall|r|t|$/mcp_writes_mcptoolcall|r|t|INSERT/' <<<"$out" | LC_ALL=C sort > "$W/cat-writer.ok"
printf 'audit_securityauditevent_id_seq|f|\nmatters_entry_id_seq|f|\n' > "$W/seq.ok"

host_reset() { # a clean host at PREVIOUS with TARGET's image loaded, the declared catalogue and the r108 W059 plan output
  rm -rf "$H"; mkdir -p "$H"
  echo "$PREV" > "$H/HEAD"; echo "$TID" > "$H/IMAGE_ID"; echo "$TGT" > "$H/BAKED_SHA"
  cp "$W/cat-reader.ok" "$H/cat-reader"; cp "$W/cat-writer.ok" "$H/cat-writer"
  cp "$W/seq.ok" "$H/seq-reader"; cp "$W/seq.ok" "$H/seq-writer"; : > "$H/owned"
  cp "$FX/plan/w059-production-20261203.txt" "$H/plan.txt"
  printf 'juristid-main-db postgres:18\njuristid-main-web juristid-main-web:680251c18502\n' > "$H/infra.txt"
}

# ---- build the kit twice from the same input: byte-identical (requirement 11) ----
REL="$W/releases/r109"; mkdir -p "$W/releases"
cat > "$W/release.env" <<EOF
REL=$REL
REPO=$W/repo
PREVIOUS=$PREV
KIT_TARGET_SHA=$TGT
KIT_TARGET_IMAGE=juristid-main-web:${TGT:0:12}
KIT_TARGET_IMAGE_ID=$TID
KIT_EXPECTED_PLAN='$PLAN_0055'
EOF
export KIT_SOURCE_REV=0123456789abcdef0123456789abcdef01234567 KIT_SOURCE_EPOCH=1764720000
echo "== build"
bash "$KIT_SRC/build.sh" --release r109 --state r108 --release-env "$W/release.env" --out "$W/out1" > /dev/null || bad "build 1 failed"
sleep 1; touch "$KIT_SRC/lib.sh" 2> /dev/null || true
bash "$KIT_SRC/build.sh" --release r109 --state r108 --release-env "$W/release.env" --out "$W/out2" > /dev/null || bad "build 2 failed"
check "two builds of the same input are byte-identical (archive sha256 equal)" cmp -s "$W/out1/kit-r109.tar.gz" "$W/out2/kit-r109.tar.gz"
check "VERSION names the source, the state and the exact target" grep -qx "kit-r109 source=$KIT_SOURCE_REV state=r108 target=$TGT image=$TID previous=$PREV" <(head -1 "$W/out1/kit-r109/VERSION")
check "VERSION lists the sha256 of every kit file" test "$(tail -n +2 "$W/out1/kit-r109/VERSION" | wc -l)" = "$(find "$W/out1/kit-r109" -type f ! -name VERSION | wc -l)"
check "every archive entry is owned 0/0 with the fixed mtime" test -z "$(tar -tvzf "$W/out1/kit-r109.tar.gz" --numeric-owner | awk '$2 != "0/0"')"
sed "s/^KIT_TARGET_SHA=.*/KIT_TARGET_SHA=${TGT:0:8}/" "$W/release.env" > "$W/short.env"
check "a release.env with a short TARGET sha is refused" bash -c "! bash '$KIT_SRC/build.sh' --release r109 --state r108 --release-env '$W/short.env' --out '$W/out3' 2> /dev/null"
sed "s/^KIT_TARGET_IMAGE_ID=.*/KIT_TARGET_IMAGE_ID=juristid-main-web:latest/" "$W/release.env" > "$W/tag.env"
check "a release.env with an image tag instead of an id is refused" bash -c "! bash '$KIT_SRC/build.sh' --release r109 --state r108 --release-env '$W/tag.env' --out '$W/out3' 2> /dev/null"

# ---- run the GENERATED kit ----
export FAKE_HOST="$H" READER="$KIT_READER_ROLE" HOST_LOCK="$W/host-lock" CYCLE_LOCK="$W/cycle.lock" LOCK_LOG_DIR="$W/locklog"
export KIT_GIT="$B/git" KIT_DOCKER="$B/docker" SQ="$B/psql" KIT_MIGRATE_PLAN="$B/migrate-plan" KIT_INFRA_HASH="$B/infra-hash"
export KIT_HOST_LOCK="$HOST_LOCK" KIT_NOW_UTC=05:14
mkdir -p "$LOCK_LOG_DIR"
fresh_rel() { rm -rf "$REL"; cp -a "$W/out1/kit-r109" "$REL"; }
d1() { RC=0; bash "$REL/d1-gates.sh" > "$W/d1.out" 2>&1 || RC=$?; }
has() { grep -qF -- "$1" "$W/d1.out"; }
state() { grep "^STATE $1=" "$W/d1.out" | tail -1 | cut -d= -f2-; }
no_lock() { [ ! -e "$HOST_LOCK" ]; }
show() { sed 's/^/      | /' "$W/d1.out" | tail -"${1:-12}"; }

echo "== E1 a clean first run"
host_reset; fresh_rel; d1
check "PASS (rc 0)" test "$RC" = 0 || show
check "the checkout moved PREVIOUS -> TARGET exactly once" test "$(cat "$H/checkouts" 2> /dev/null)" = "$TGT"
check "the baseline holds the PREVIOUS record, read-only, listed in MANIFEST" bash -c "[ -f '$REL/d1.baseline/infra-previous.txt' ] && grep -q ' infra-previous.txt$' '$REL/d1.baseline/MANIFEST'"
check "STATE: FURTHEST=d1-pass NEXT=run-d2 MIGRATED=no" test "$(state FURTHEST)|$(state NEXT)|$(state MIGRATED)" = "d1-pass|run-d2|no"
check "the host lock is released" no_lock
check "the W059 preamble is accepted as declared; the plan equals the declared 0055 block" has "PASS plan: Planned operations:"
check "every MCP shape passes, sequences included" bash -c "grep -qx 4 <<<\"\$(grep -c '^PASS \(reader\|writer\|sequences\)' '$W/d1.out')\""
check "no SQL other than the catalogue reads was sent" test ! -e "$H/unexpected-sql"
check "the run logged to its own directory" test -s "$(ls -d "$REL"/d1.runs/1-*)/d1.log"

echo "== E2 a re-run after a pass (checkout at TARGET)"
d1
check "PASS again; the baseline is reused, not re-observed" bash -c "[ $RC = 0 ] && grep -qF 'checkout already at TARGET' '$W/d1.out'"
check "the checkout was not moved a second time" test "$(wc -l < "$H/checkouts")" = 1
check "a second run directory, the first one kept" test "$(find "$REL/d1.runs" -mindepth 1 -maxdepth 1 -type d | wc -l)" = 2

echo "== E3 r108 d1 #1 (3.12 05:14Z): migrate --plan carries a preamble the kit did not declare, after the checkout moved"
host_reset; fresh_rel
sed 's/juristid\.W059/juristid.W060/' "$FX/plan/w059-production-20261203.txt" > "$H/plan.txt"
d1
check "STOP (rc 2) on the plan" bash -c "[ $RC = 2 ] && grep -qF 'STOP: migrate --plan printed something other than' '$W/d1.out'" || show
check "… after the checkout moved: STATE FURTHEST=d1-checkout-moved, NEXT=rerun-d1, PREVIOUS still serves" \
  test "$(state FURTHEST)|$(state NEXT)|$(state SERVING)" = "d1-checkout-moved|rerun-d1|previous"
check "… the STOP released the host lock (1.12: a STOP's lock made the backup and the cycle skip)" no_lock
check "… and printed the safe next step" has "NEXT: run d1 again (it recognises TARGET and reads d1.baseline/)"
check "the baseline was written before the move" test -f "$REL/d1.baseline/infra-previous.txt"
cp "$FX/plan/w059-production-20261203.txt" "$H/plan.txt"   # the real r108 output: W059, which this kit declares
d1
check "d1 #2 with the real W059 output: PASS from TARGET, reading the baseline (no PREVIOUS needed)" bash -c "[ $RC = 0 ] && grep -qF 'checkout already at TARGET' '$W/d1.out'" || show

echo "== E4 r108 d1 #2 (3.12 05:32Z): the operator moved the d1 directory aside between the runs"
host_reset; fresh_rel; sed 's/juristid\.W059/juristid.W060/' "$FX/plan/w059-production-20261203.txt" > "$H/plan.txt"; d1
cp "$FX/plan/w059-production-20261203.txt" "$H/plan.txt"
mv "$REL/d1.runs" "$W/runs-aside"   # moving the run logs aside is harmless now: the records are not in them
d1
check "the run logs moved aside: PASS (the records live in d1.baseline/, not in a run's directory)" test "$RC" = 0 || show
mv "$REL/d1.baseline" "$REL/d1.stopped-w060"   # what was done to \$REL/d1 on 3.12
d1
check "the baseline moved aside: STOP before any gate, naming the moved path" bash -c "[ $RC = 2 ] && grep -qF 'd1.stopped-w060' '$W/d1.out'"
check "… the instruction is restore by copy, never move" has "Restore it by copy (cp -a), never move"
check "… no host lock was taken or left" no_lock
check "… the checkout was not touched" test "$(cat "$H/HEAD")" = "$TGT"
cp -a "$REL/d1.stopped-w060" "$REL/d1.baseline"; rm -rf "$REL/d1.stopped-w060"
d1
check "restored by copy: PASS" test "$RC" = 0 || show
rm -rf "$REL/d1.baseline"
d1
check "the baseline gone and the checkout at TARGET: STOP «cannot be observed again» (never re-recorded from the moved state)" \
  bash -c "[ $RC = 2 ] && grep -qF 'the previous state cannot be' '$W/d1.out'"
check "… reproduces r108's d1 #2 condition (no record, not at PREVIOUS) with the way back named" has "git checkout --detach PREVIOUS"
check "… and the lock was released" no_lock

echo "== E5 locks"
host_reset; fresh_rel
printf 'owner=root@KOCORP kit=r108 token=r96 d1 pid=999999 2026-12-03T05:14:02Z\n' > "$HOST_LOCK"
d1
check "a stale lock (owner pid gone): STOP with the clear command and the minutes before the backup" bash -c "[ $RC = 2 ] && grep -qF -- '--clear-if-stale --reason' '$W/d1.out' && grep -qF '(931 min left)' '$W/d1.out'"
check "… d1 does not remove another run's lock" test -f "$HOST_LOCK"
check "… and nothing moved" test "$(cat "$H/HEAD")" = "$PREV"
rm -f "$HOST_LOCK"
printf 'owner=root@KOCORP kit=r109 token=r96 d1 pid=%s 2026-12-04T05:14:02Z\n' "$$" > "$HOST_LOCK"
d1
check "a lock whose owner lives: STOP «LIVE owner», lock untouched" bash -c "[ $RC = 2 ] && grep -qF 'LIVE owner' '$W/d1.out' && [ -f '$HOST_LOCK' ]"
rm -f "$HOST_LOCK"

echo "== E6 identity, checkout, window, privileges: each STOPs and releases the lock"
stop_case() { # NAME TEXT (after host_reset + fresh_rel + the change)
  d1
  if [ "$RC" = 2 ] && grep -qF -- "$2" "$W/d1.out"; then ok "$1: STOP"; else bad "$1: STOP (rc $RC) not «$2»"; show 6; fi
  check "$1: lock released" no_lock
}
host_reset; fresh_rel; echo "$WRONG_ID" > "$H/IMAGE_ID"; stop_case "the tag resolves to another image id" "is [$WRONG_ID], not $TID"
check "… and STATE says the checkout moved, so the next step is rerun-d1" test "$(state NEXT)" = rerun-d1
host_reset; fresh_rel; echo "$PREV" > "$H/BAKED_SHA"; stop_case "the loaded image says another revision" "the image's /app/GIT_SHA is [$PREV]"
host_reset; fresh_rel; echo "$OTHER" > "$H/HEAD"; stop_case "the checkout is a third revision" "neither PREVIOUS nor TARGET"
check "… nothing was recorded" test ! -e "$REL/d1.baseline/infra-previous.txt"
host_reset; fresh_rel; echo " M app/x.py" > "$H/DIRTY"; stop_case "a dirty checkout" "the checkout is dirty"
host_reset; fresh_rel; KIT_NOW_UTC=19:30 stop_case "19:30 UTC is after d1's latest start" "outside d1's window"
host_reset; fresh_rel; printf 'audit_securityauditevent_id_seq|f|\nmatters_entry_id_seq|f|USAGE\n' > "$H/seq-reader"
stop_case "the reader can nextval() a sequence" "matters_entry_id_seq:USAGE"
host_reset; fresh_rel; echo "zz_scratch" > "$H/owned"; stop_case "an MCP role owns a table" "owns [zz_scratch"
host_reset; fresh_rel; echo "zz_new|r|f|" >> "$H/cat-reader"; stop_case "an undeclared table appeared" "public tables, declared 202"
host_reset; fresh_rel; printf 'No planned migration operations.\n' > "$H/plan.txt"; stop_case "a plan other than the declared one" "the migration plan is not the declared one"

echo "E2E: $PASSED passed, $FAILED failed"
[ "$FAILED" = 0 ]
