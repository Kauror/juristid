# shellcheck shell=bash
# ops/kit/lib.sh — the release kit's shared gates, version-controlled (OPS-05 / TQ-E-13). Moved from the r108 review's kit-next
# (_worklogs/tech-quality-r108/E/kit-next, 95/95 on the host) and extended (identity, sequence privileges, verdict tally, machine-
# readable state). SOURCED after expected-state/<rel>.state by the kit scripts that ops/kit/build.sh puts into a release kit. Each
# function is standalone and is exercised by ops/kit/tests/run-tests.sh against synthetic deployment states (fixture directories +
# shimmed docker/git/psql/date), and the generated kit itself by ops/kit/tests/e2e-kit.sh.
#
# What is here, and which r108 trap it closes:
#   kit_identity_check      the exact revision (40-hex) and image id (sha256:…) of checkout, loaded image and serving container
#   kit_plan_block          migrate --plan with a DECLARED system-check preamble (generalises r108_plan_block; d1 #1 STOP 3.12)
#   kit_record_once / kit_baseline_*   write-once d1 baseline records outside the per-run directory (d1 #2 STOP 3.12: $REL/d1
#                           was moved aside and the r107 hash record went with it) — reruns are safe by design
#   kit_state_* / kit_resume_advice    a phase journal, its machine-readable summary and the one safe next step after an
#                           interrupted deployment
#   kit_window_gate         ONE timing table for d1 / d2 / acceptance / night check (r108 had three hand-set constants)
#   kit_cycle_lock_state / kit_host_lock_guard   lock state, stale-lock detection with the deadline before the 20:45 backup
#   kit_reader_shape / kit_writer_shape / kit_sequence_shape  exact MCP privilege pins from the declared state, sequences and
#                           ownership included (replaces r104's frozen 12 / 168|180)
#   kit_growth_check        a business count may move only by changes the night's own records explain (replaces «= 233»)
#   kit_readonly_skips / kit_verdict_summary  a deliberate SKIPPED-READONLY is told apart from a real FAIL by check name
# Conventions: functions print one line per finding and RETURN non-zero; the caller decides to stop(). Nothing here writes
# outside $REL (and the files the caller names); nothing touches the database except through the caller's $SQ (psql -At).

# ---------------------------------------------------------------------------------------------------------------------------
# migrate --plan
# ---------------------------------------------------------------------------------------------------------------------------
# kit_plan_block FILE — print the plan block (CR stripped, blank lines dropped): «Planned operations:» and what follows, or the
# single line «No planned migration operations.». Returns 1 and prints NOTHING on stdout (the caller's compare then fails) unless
# the text before the block is either empty or EXACTLY Django's system-check preamble with only the declared checks:
#     System check identified some issues:
#     WARNINGS:
#     ?: (<id in KIT_PLAN_ALLOWED_CHECKS>) <KIT_PLAN_CHECK_PREFIX_<id>>…
#     <TAB/space>HINT: …                      (exactly one per check, directly after it)
# Refused: ERRORS:, CRITICALS:, any other check id, a check without its HINT, a HINT without a check, the same check twice, a
# second header, any other text, no block at all, a block that appears twice. The reason goes to stderr.
kit_plan_block() {
  local f="$1" text pre block state="start" line id allowed prefix var seen=" "
  [ -r "$f" ] || { echo "plan: $f unreadable" >&2; return 1; }
  text="$(tr -d '\r' < "$f")"
  if grep -qx 'Planned operations:' <<<"$text"; then
    [ "$(grep -cx 'Planned operations:' <<<"$text")" = 1 ] || { echo "plan: «Planned operations:» appears more than once" >&2; return 1; }
    pre="$(sed -n '/^Planned operations:$/q;p' <<<"$text" | sed '/^[[:space:]]*$/d')"
    block="$(sed -n '/^Planned operations:$/,$p' <<<"$text" | sed '/^[[:space:]]*$/d')"
  elif grep -qx 'No planned migration operations.' <<<"$text"; then
    pre="$(sed -n '/^No planned migration operations\.$/q;p' <<<"$text" | sed '/^[[:space:]]*$/d')"
    block="$(sed -n '/^No planned migration operations\.$/,$p' <<<"$text" | sed '/^[[:space:]]*$/d')"
    [ "$block" = "No planned migration operations." ] || { echo "plan: text after «No planned migration operations.»" >&2; return 1; }
  else
    echo "plan: neither «Planned operations:» nor «No planned migration operations.»" >&2; return 1
  fi
  if [ -n "$pre" ]; then
    while IFS= read -r line; do
      case "$state:$line" in
        "start:System check identified some issues:") state=header;;
        "header:WARNINGS:") state=warnings;;
        warnings:\?:\ \(*\)\ *|hinted:\?:\ \(*\)\ *)
          id="${line#\?: (}"; id="${id%%)*}"
          allowed=0; for a in ${KIT_PLAN_ALLOWED_CHECKS:-}; do [ "$a" = "$id" ] && allowed=1; done
          [ "$allowed" = 1 ] || { echo "plan: system check $id is not declared (KIT_PLAN_ALLOWED_CHECKS)" >&2; return 1; }
          case "$seen" in *" $id "*) echo "plan: $id appears twice" >&2; return 1;; esac
          seen="$seen$id "
          var="KIT_PLAN_CHECK_PREFIX_${id//./_}"; prefix="${!var:-}"
          [ -n "$prefix" ] || { echo "plan: no declared message prefix for $id ($var)" >&2; return 1; }
          case "${line#*) }" in "$prefix"*) ;; *) echo "plan: $id's message is not the declared one" >&2; return 1;; esac
          state=check;;
        check:[[:space:]]HINT:\ *|check:\ *HINT:\ *) state=hinted;;
        *) echo "plan: unexpected preamble line in state $state: ${line:0:80}" >&2; return 1;;
      esac
    done <<<"$pre"
    [ "$state" = hinted ] || { echo "plan: the preamble ends in state $state (a check without its HINT, or a bare header)" >&2; return 1; }
  fi
  printf '%s\n' "$block"
}

# ---------------------------------------------------------------------------------------------------------------------------
# d1 baseline records: write-once, outside the per-run directory
# ---------------------------------------------------------------------------------------------------------------------------
# Layout under $REL:
#   d1.baseline/            records of the PREVIOUS state, written ONLY while the checkout is still PREVIOUS; read-only once
#                           written; MANIFEST holds «sha256  name» per record. Never moved, never rewritten.
#   d1.runs/<n>-<stamp>/    each d1 run's own output (logs, plans, gates); a rerun makes a new directory.
#   d1.runs/PASSED          the path of the run that ended «all gates passed» (d2 reads it).
# A rerun therefore never depends on an operator NOT moving a directory: nothing a rerun needs lives in a run directory.
kit_baseline_dir() { printf '%s/d1.baseline' "$REL"; }

# kit_run_dir_new — create and print the next run directory
kit_run_dir_new() {
  local runs="$REL/d1.runs" n d
  mkdir -p "$runs" || return 1
  n=$(( $(find "$runs" -mindepth 1 -maxdepth 1 -type d | wc -l) + 1 ))
  d="$runs/$n-$(date -u +%Y%m%dT%H%M%SZ)"
  mkdir "$d" || return 1
  printf '%s\n' "$d"
}

# kit_record_once NAME AT_PREVIOUS CMD [ARGS…] — the baseline record NAME: if it exists, verify it against MANIFEST and print its
# path; if not, and AT_PREVIOUS=1 (the checkout and the running containers are still the previous release), run CMD into it,
# make it read-only and add it to MANIFEST. If it is missing and AT_PREVIOUS=0 the previous state can no longer be observed:
# return 1 with the instruction (never re-create it from the moved state).
kit_record_once() {
  local name="$1" at_previous="$2" base f tmp sum; shift 2
  base="$(kit_baseline_dir)"; f="$base/$name"
  case "$name" in */*|.*|"") echo "record name '$name' is not a plain file name" >&2; return 1;; esac
  if [ -e "$f" ]; then
    kit_baseline_verify_one "$name" || return 1
    printf '%s\n' "$f"; return 0
  fi
  if [ "$at_previous" != 1 ]; then
    echo "the baseline record $name is missing and the checkout is no longer the previous release: the previous state cannot be" \
      "observed again. Look for a copy (ls -la $REL; superseded-*/; an earlier d1.baseline copy) and restore it with cp -p" \
      "(never mv), then re-run d1; if none exists, Kaur decides (rollback the checkout with git checkout --detach PREVIOUS" \
      "while the PREVIOUS image still serves, then re-run d1)." >&2
    return 1
  fi
  mkdir -p "$base" && chmod 755 "$base" || return 1
  tmp="$base/.$name.tmp.$$"
  if ! "$@" > "$tmp"; then rm -f "$tmp"; echo "could not record $name" >&2; return 1; fi
  [ -s "$tmp" ] || { rm -f "$tmp"; echo "the record $name is empty" >&2; return 1; }
  mv "$tmp" "$f" && chmod 444 "$f" || return 1
  sum="$(sha256sum "$f" | cut -d' ' -f1)"
  chmod 644 "$base/MANIFEST" 2> /dev/null || true
  printf '%s  %s\n' "$sum" "$name" >> "$base/MANIFEST" && chmod 444 "$base/MANIFEST" || return 1
  printf '%s\n' "$f"
}

# kit_baseline_verify_one NAME — the record exists, is listed exactly once in MANIFEST and has its recorded sha256
kit_baseline_verify_one() {
  local name="$1" base want got n
  base="$(kit_baseline_dir)"
  [ -f "$base/MANIFEST" ] || { echo "the baseline has no MANIFEST ($base) — a partial copy? Kaur decides" >&2; return 1; }
  n="$(awk -v n="$name" '$2 == n' "$base/MANIFEST" | wc -l)"
  [ "$n" = 1 ] || { echo "the baseline MANIFEST lists $name $n times" >&2; return 1; }
  want="$(awk -v n="$name" '$2 == n {print $1}' "$base/MANIFEST")"
  got="$(sha256sum "$base/$name" 2> /dev/null | cut -d' ' -f1)"
  [ -n "$got" ] && [ "$got" = "$want" ] || { echo "the baseline record $name changed since it was written (sha256 ${got:0:12} != ${want:0:12})" >&2; return 1; }
}

# kit_baseline_verify — every MANIFEST entry verifies and nothing unlisted sits in the baseline directory
kit_baseline_verify() {
  local base listed present name
  base="$(kit_baseline_dir)"
  [ -d "$base" ] || { echo "no baseline directory $base" >&2; return 1; }
  [ -f "$base/MANIFEST" ] || { echo "the baseline has no MANIFEST" >&2; return 1; }
  listed="$(awk '{print $2}' "$base/MANIFEST" | LC_ALL=C sort)"
  present="$(find "$base" -mindepth 1 -maxdepth 1 -type f ! -name MANIFEST -printf '%f\n' | LC_ALL=C sort)"
  [ "$listed" = "$present" ] || { echo "the baseline directory holds [$(tr '\n' ' ' <<<"$present")], MANIFEST lists [$(tr '\n' ' ' <<<"$listed")]" >&2; return 1; }
  while read -r name; do kit_baseline_verify_one "$name" || return 1; done <<<"$listed"
  echo "baseline: $(wc -l <<<"$listed") record(s), each its recorded sha256 ($base)"
}

# kit_d1_layout_guard — refuse the r108 trap shapes before any gate runs: a legacy $REL/d1 that was moved aside
# ($REL/d1* DIRECTORIES other than our own d1.baseline / d1.runs; the kit's own d1-*.sh files are not one), or a renamed baseline.
kit_d1_layout_guard() {
  local odd
  odd="$(find "$REL" -mindepth 1 -maxdepth 1 -type d -name 'd1*' ! -name d1.baseline ! -name d1.runs ! -name d1.log ! -name 'd1.log.*' -printf '%f\n' 2> /dev/null | LC_ALL=C sort | tr '\n' ' ')"
  [ -z "$odd" ] || { echo "unexpected d1 paths in $REL: [$odd] — a moved or renamed d1 directory? Restore it by copy (cp -a), never move; Kaur decides" >&2; return 1; }
}

# ---------------------------------------------------------------------------------------------------------------------------
# Deployment phase journal and the instruction for an interrupted deployment
# ---------------------------------------------------------------------------------------------------------------------------
KIT_PHASES="d1-start d1-checkout-moved d1-pass d2-start d2-backup-verified d2-migrated d2-grants-verified d2-swapped d2-pass accept-pass"
# kit_state_mark PHASE — append «UTC PHASE pid» to $REL/STATE (append-only; never rewritten)
kit_state_mark() {
  local p="$1" ok=0
  for x in $KIT_PHASES; do [ "$x" = "$p" ] && ok=1; done
  [ "$ok" = 1 ] || { echo "unknown phase $p" >&2; return 1; }
  printf '%s %s pid=%s\n' "$(date -u +%FT%TZ)" "$p" "$$" >> "$REL/STATE"
}
# kit_state_last — the furthest phase reached (by KIT_PHASES order), or «none»
kit_state_last() {
  local last=none p
  [ -f "$REL/STATE" ] || { echo none; return 0; }
  for p in $KIT_PHASES; do grep -q " $p pid=" "$REL/STATE" && last="$p"; done
  echo "$last"
}
# kit_resume_advice — what was done, what was not, and the one safe next step. Read-only; prints; returns 0.
kit_resume_advice() {
  local last; last="$(kit_state_last)"
  echo "deployment state: furthest phase reached = $last ($REL/STATE)"
  case "$last" in
    none) echo "NEXT: nothing ran. Run d1.";;
    d1-start) echo "DONE: d1 started, the checkout was NOT moved; the image may be loaded. NOT DONE: nothing else."
              echo "NEXT: read d1.runs/*/d1.log for the STOP, settle it, run d1 again (the baseline in d1.baseline/ is reused, never rewritten).";;
    d1-checkout-moved) echo "DONE: the checkout is at TARGET; the PREVIOUS image still serves; the database is untouched."
              echo "NEXT: run d1 again (it recognises TARGET and reads d1.baseline/). To abandon: git -C \$REPO checkout -q --detach \$PREVIOUS. Never move d1.baseline/.";;
    d1-pass) echo "DONE: d1 passed. NOT DONE: no backup, no migration, no swap. NEXT: d2 (inside its window).";;
    d2-start) echo "DONE: d2 started; no backup was verified; nothing was migrated or swapped. NEXT: read d2.log, settle the STOP, run d2 again.";;
    d2-backup-verified) echo "DONE: a verified backup set exists (keep it; never delete it). NOT DONE: no migration, no swap; PREVIOUS serves."
              echo "NEXT: run d2 again (it takes and verifies a new set) — or stop here: nothing to undo.";;
    d2-migrated) echo "DONE: the TARGET migration is applied; the PREVIOUS image still serves on the expanded schema. NOT DONE: the swap."
              echo "NEXT: NEVER migrate back. Either run d2 again (it recognises the applied migration and continues at the swap) or leave PREVIOUS serving; Kaur decides.";;
    d2-grants-verified) echo "DONE: the TARGET migration is applied and the runtime's grants are re-asserted and verified as the runtime itself; PREVIOUS still serves. NOT DONE: the swap."
              echo "NEXT: NEVER migrate back. Run d2 again (it continues at the swap) or leave PREVIOUS serving; Kaur decides.";;
    d2-swapped) echo "DONE: TARGET serves. NOT DONE: d2's after-swap gates did not all pass."
              echo "NEXT: run the read-only acceptance; if it fails, rollback-code-only.sh is Kaur's decision (the migration stays)."
              echo "After a rollback the host's scripts go back with the checkout: git -C \$REPO rev-parse HEAD must print \$PREVIOUS; if not, git -C \$REPO checkout -q --detach \$PREVIOUS.";;
    d2-pass) echo "DONE: d2 passed. NEXT: the read-only acceptance.";;
    accept-pass) echo "DONE: deployed and accepted. NEXT: the first-night check after the 22:00 UTC cycle.";;
  esac
  [ -e "${KIT_HOST_LOCK:-/tmp/juristid-host-lock}" ] && echo "NOTE: the host lock exists — bash \$REL/host-lock-check.sh (read-only) says whose it is; never remove it by hand"
  return 0
}

# ---------------------------------------------------------------------------------------------------------------------------
# One timing table
# ---------------------------------------------------------------------------------------------------------------------------
# kit_now_min — UTC minutes since midnight (KIT_NOW_UTC=HH:MM overrides it for the tests only)
kit_now_min() {
  local hm="${KIT_NOW_UTC:-$(date -u +%H:%M)}"
  echo $((10#${hm%%:*} * 60 + 10#${hm##*:}))
}
kit_hm() { printf '%02d:%02d' $(($1 / 60)) $(($1 % 60)); }
# kit_latest_start STEP — the latest UTC minute STEP (d1 | d2 | accept) may start: everything still to run after it, doubled,
# must end KIT_END_MARGIN minutes before the backup
kit_latest_start() {
  local need
  case "$1" in
    d1) need=$((KIT_D1_MINUTES + KIT_D2_MINUTES + KIT_ACCEPT_MINUTES));;
    d2) need=$((KIT_D2_MINUTES + KIT_ACCEPT_MINUTES));;
    accept) need=$KIT_ACCEPT_MINUTES;;
    *) echo "unknown step $1" >&2; return 1;;
  esac
  echo $((KIT_BACKUP_AT - KIT_END_MARGIN - 2 * need))
}
# kit_window_gate STEP — 0 if STEP may start now; 1 with the reason otherwise. Read-only check kits (night check) use STEP=read:
# they may run any time OUTSIDE the quiet window.
kit_window_gate() {
  local step="$1" now latest
  now="$(kit_now_min)"
  if [ "$now" -ge "$KIT_QUIET_FROM" ] && [ "$now" -lt "$KIT_QUIET_UNTIL" ]; then
    echo "window: $(kit_hm "$now") UTC is inside $(kit_hm "$KIT_QUIET_FROM")–$(kit_hm "$KIT_QUIET_UNTIL") (backup $(kit_hm "$KIT_BACKUP_AT"), cycle $(kit_hm "$KIT_CYCLE_AT")) — $step does not start"; return 1
  fi
  [ "$step" = read ] && { echo "window: $(kit_hm "$now") UTC — read-only check may run"; return 0; }
  latest="$(kit_latest_start "$step")" || return 1
  if [ "$now" -ge "$latest" ]; then
    echo "window: $(kit_hm "$now") UTC is at or after $step's latest start $(kit_hm "$latest") UTC (the rest must end by $(kit_hm $((KIT_BACKUP_AT - KIT_END_MARGIN))) UTC, x2 margin) — re-plan; after midnight UTC the Tallinn day and the note date move"; return 1
  fi
  echo "window: $(kit_hm "$now") UTC is before $step's latest start $(kit_hm "$latest") UTC"
}

# ---------------------------------------------------------------------------------------------------------------------------
# Locks
# ---------------------------------------------------------------------------------------------------------------------------
# kit_cycle_lock_state FILE — free | held | absent (flock probe; never creates the file)
kit_cycle_lock_state() {
  local f="$1"
  [ -e "$f" ] || { echo absent; return 0; }
  if ( exec 6< "$f" && flock -n -x 6 ) 2> /dev/null; then echo free; else echo held; fi
}
# kit_host_lock_guard CHECK_SCRIPT — run the (read-only) host-lock-check and turn its exit code into a verdict with the deadline:
# a lock whose owner is gone blocks the 20:45 backup and the 22:00 cycle (1.12: the cycle skipped). Returns 0 only with no lock.
kit_host_lock_guard() {
  local script="$1" rc=0 now
  bash "$script" > "${KIT_LOCK_REPORT:-/dev/null}" 2>&1 || rc=$?
  now="$(kit_now_min)"
  case "$rc" in
    0) echo "host lock: none"; return 0;;
    3) echo "host lock: held by a LIVE owner — wait for that run to end";;
    4) echo "host lock: STALE (owner gone, nothing runs) — it blocks the $(kit_hm "$KIT_BACKUP_AT") UTC backup and the cycle; clear it with: bash $script --clear-if-stale --reason \"<who decided>\"$([ "$now" -lt "$KIT_BACKUP_AT" ] && echo " BEFORE $(kit_hm "$KIT_BACKUP_AT") UTC ($((KIT_BACKUP_AT - now)) min left)")";;
    5) echo "host lock: owner gone but a release/backup/cycle/sync process runs — wait; not removable now";;
    6) echo "host lock: unreadable owner (a claim in progress?) — read it again in a minute; never removed by script";;
    *) echo "host lock: host-lock-check exited $rc — read its report";;
  esac
  return 1
}

# ---------------------------------------------------------------------------------------------------------------------------
# MCP privilege shapes, exact, from the declared state
# ---------------------------------------------------------------------------------------------------------------------------
# kit_priv_rows ROLE — one line per public relation: name|relkind|select(t/f)|other privileges (comma list, column-level included)
kit_priv_rows() {
  local r="$1"
  $SQ -c "select c.relname || '|' || c.relkind::text || '|' || case when has_any_column_privilege('$r', c.oid, 'SELECT') then 't' else 'f' end || '|' ||
  concat_ws(',', case when has_any_column_privilege('$r', c.oid, 'INSERT') then 'INSERT' end,
                 case when has_any_column_privilege('$r', c.oid, 'UPDATE') then 'UPDATE' end,
                 case when has_table_privilege('$r', c.oid, 'DELETE') then 'DELETE' end,
                 case when has_table_privilege('$r', c.oid, 'TRUNCATE') then 'TRUNCATE' end,
                 case when has_any_column_privilege('$r', c.oid, 'REFERENCES') then 'REFERENCES' end,
                 case when has_table_privilege('$r', c.oid, 'TRIGGER') then 'TRIGGER' end)
  from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = 'public' and c.relkind in ('r', 'p', 'v', 'm')
  order by c.relname" < /dev/null
}
_kit_words() { tr ' ' '\n' <<<"$1" | sed '/^$/d' | LC_ALL=C sort -u; }

# kit_reader_shape — the reader reads every public table except exactly KIT_READER_WITHHELD, exactly KIT_READER_VIEWS among the
# views, holds no privilege but SELECT anywhere, and the counts are the declared ones. Prints each failed pin; returns 1 on any.
kit_reader_shape() {
  local rows bad=0 tables unreadable readable views_ro other rel
  rows="$(kit_priv_rows "$KIT_READER_ROLE")" || { echo "FAIL reader: could not read the catalogue"; return 1; }
  tables="$(awk -F'|' '$2 == "r" || $2 == "p"' <<<"$rows")"
  unreadable="$(awk -F'|' '$3 == "f" {print $1}' <<<"$tables" | LC_ALL=C sort)"
  readable="$(awk -F'|' '$3 == "t"' <<<"$tables" | sed '/^$/d' | wc -l)"
  views_ro="$(awk -F'|' '($2 == "v" || $2 == "m") && $3 == "t" {print $1}' <<<"$rows" | LC_ALL=C sort)"
  other="$(awk -F'|' '$4 != "" {print $1 ":" $4}' <<<"$rows")"
  [ "$(sed '/^$/d' <<<"$tables" | wc -l)" = "$KIT_PUBLIC_TABLES" ] || { echo "FAIL reader: $(sed '/^$/d' <<<"$tables" | wc -l) public tables, declared $KIT_PUBLIC_TABLES (a table the release did not declare?)"; bad=1; }
  if [ "$unreadable" != "$(_kit_words "$KIT_READER_WITHHELD")" ]; then
    echo "FAIL reader: unreadable tables are not exactly the declared $(wc -w <<<"$KIT_READER_WITHHELD"): readable-but-withheld [$(LC_ALL=C comm -13 <(printf '%s\n' "$unreadable") <(_kit_words "$KIT_READER_WITHHELD") | tr '\n' ' ')] unreadable-but-not-withheld [$(LC_ALL=C comm -23 <(printf '%s\n' "$unreadable") <(_kit_words "$KIT_READER_WITHHELD") | tr '\n' ' ')]"; bad=1
  fi
  [ "$readable" = "$KIT_READER_READABLE_TABLES" ] || { echo "FAIL reader: reads $readable tables, declared $KIT_READER_READABLE_TABLES"; bad=1; }
  [ "$views_ro" = "$(_kit_words "$KIT_READER_VIEWS")" ] || { echo "FAIL reader: readable views [$(tr '\n' ' ' <<<"$views_ro")], declared [$KIT_READER_VIEWS]"; bad=1; }
  [ -z "$other" ] || { echo "FAIL reader: privileges beyond SELECT: [$(tr '\n' ' ' <<<"$other")]"; bad=1; }
  rel="$(awk -F'|' '$3 == "t"' <<<"$rows" | sed '/^$/d' | wc -l)|$(sed '/^$/d' <<<"$rows" | wc -l)"
  [ "$rel" = "$KIT_READER_RELATIONS" ] || { echo "FAIL reader: relations readable|total = $rel, declared $KIT_READER_RELATIONS"; bad=1; }
  [ "$bad" = 0 ] && echo "PASS reader: exactly $(wc -w <<<"$KIT_READER_WITHHELD") withheld incl. accounts_user, $readable of $KIT_PUBLIC_TABLES tables + view(s) [$KIT_READER_VIEWS] = $rel, SELECT only"
  return "$bad"
}

# kit_writer_shape — the writer reads exactly KIT_WRITER_READABLE and writes exactly KIT_WRITER_WRITES (no DELETE, TRUNCATE,
# REFERENCES or TRIGGER anywhere)
kit_writer_shape() {
  local rows bad=0 readable writes
  rows="$(kit_priv_rows "$KIT_WRITER_ROLE")" || { echo "FAIL writer: could not read the catalogue"; return 1; }
  readable="$(awk -F'|' '$3 == "t" {print $1}' <<<"$rows" | LC_ALL=C sort)"
  writes="$(awk -F'|' '$4 != "" {n = split($4, p, ","); for (i = 1; i <= n; i++) print $1 ":" p[i]}' <<<"$rows" | LC_ALL=C sort)"
  if [ "$readable" != "$(_kit_words "$KIT_WRITER_READABLE")" ]; then
    echo "FAIL writer: reads [$(LC_ALL=C comm -23 <(printf '%s\n' "$readable") <(_kit_words "$KIT_WRITER_READABLE") | tr '\n' ' ')] beyond the declared and lacks [$(LC_ALL=C comm -13 <(printf '%s\n' "$readable") <(_kit_words "$KIT_WRITER_READABLE") | tr '\n' ' ')]"; bad=1
  fi
  if [ "$writes" != "$(_kit_words "$KIT_WRITER_WRITES")" ]; then
    echo "FAIL writer: write privileges [$(tr '\n' ' ' <<<"$writes")], declared [$KIT_WRITER_WRITES]"; bad=1
  fi
  [ "$bad" = 0 ] && echo "PASS writer: reads exactly $(wc -w <<<"$KIT_WRITER_READABLE") (view incl.), writes exactly $(cut -d: -f1 <<<"$writes" | sort -u | wc -l) tables ($(wc -l <<<"$writes") privileges)"
  return "$bad"
}

# ---------------------------------------------------------------------------------------------------------------------------
# Business counts: growth the night explains, nothing else
# ---------------------------------------------------------------------------------------------------------------------------
# kit_growth_check KEY BASE_IDS NOW_IDS EXPLAINED_IDS — each file one id per line (Teema references or UUIDs; never names).
# BASE_IDS is the population recorded at the acceptance, NOW_IDS the same population now, EXPLAINED_IDS the Teemad the night's own
# records name as changed in a way that can move this population (applied sync decisions on the population's fields since the
# baseline time, native registrations/voids since then). PASS when every Teema that entered or left is explained; FAIL lists the
# unexplained ones. A move is never accepted because it is «small» or «upward».
kit_growth_check() {
  local key="$1" base="$2" now="$3" why="$4" added removed un_a un_r nb nn
  for f in "$base" "$now" "$why"; do [ -r "$f" ] || { echo "FAIL $key: $f unreadable"; return 1; }; done
  nb="$(sed '/^$/d' "$base" | sort -u | wc -l)"; nn="$(sed '/^$/d' "$now" | sort -u | wc -l)"
  added="$(LC_ALL=C comm -13 <(sed '/^$/d' "$base" | LC_ALL=C sort -u) <(sed '/^$/d' "$now" | LC_ALL=C sort -u))"
  removed="$(LC_ALL=C comm -23 <(sed '/^$/d' "$base" | LC_ALL=C sort -u) <(sed '/^$/d' "$now" | LC_ALL=C sort -u))"
  un_a="$(LC_ALL=C comm -23 <(sed '/^$/d' <<<"$added" | LC_ALL=C sort -u) <(sed '/^$/d' "$why" | LC_ALL=C sort -u))"
  un_r="$(LC_ALL=C comm -23 <(sed '/^$/d' <<<"$removed" | LC_ALL=C sort -u) <(sed '/^$/d' "$why" | LC_ALL=C sort -u))"
  if [ -n "$un_a$un_r" ]; then
    echo "FAIL $key: $nb -> $nn; unexplained entered [$(tr '\n' ' ' <<<"$un_a")] left [$(tr '\n' ' ' <<<"$un_r")] — no applied sync decision or native change names them"
    return 1
  fi
  echo "PASS $key: $nb -> $nn ($(sed '/^$/d' <<<"$added" | wc -l) entered, $(sed '/^$/d' <<<"$removed" | wc -l) left; each named by the night's own records)"
}

# ---------------------------------------------------------------------------------------------------------------------------
# SKIPPED-READONLY accounting
# ---------------------------------------------------------------------------------------------------------------------------
# kit_readonly_skips LOG — the «SKIPPED-READONLY  <text> — …» lines of LOG must be exactly the declared KIT_EXPECTED_READONLY_SKIPS
# (matched by prefix, each once). An extra skip = a check that silently stopped running; a missing one = the write-needing check
# ran (the read-only shim was not in force, or the page stopped writing): both FAIL. Prints the honest tally.
kit_readonly_skips() {
  local log="$1" got want bad=0 extra missing
  got="$(grep -E '^SKIPPED-READONLY  ' "$log" | sed -E 's/^SKIPPED-READONLY  //; s/^[a-z0-9_]+\.py: //; s/ — .*$//; s/: SKIPPED-READONLY;.*$//')"
  want="$(tr '|' '\n' <<<"$KIT_EXPECTED_READONLY_SKIPS")"
  extra=""; missing=""
  while IFS= read -r g; do
    [ -z "$g" ] && continue
    m=0; while IFS= read -r w; do case "$g" in "$w"*) m=1;; esac; done <<<"$want"
    [ "$m" = 1 ] || extra="${extra}[$g] "
  done <<<"$got"
  while IFS= read -r w; do
    n="$(while IFS= read -r g; do case "$g" in "$w"*) echo x;; esac; done <<<"$got" | wc -l)"
    [ "$n" = 1 ] || missing="${missing}[$w ×$n] "
  done <<<"$want"
  [ -z "$extra" ] || { echo "FAIL read-only accounting: unexpected SKIPPED-READONLY $extra"; bad=1; }
  [ -z "$missing" ] || { echo "FAIL read-only accounting: declared skips not seen exactly once: $missing"; bad=1; }
  [ "$bad" = 0 ] && echo "PASS read-only accounting: exactly the $(wc -l <<<"$want") declared SKIPPED-READONLY check(s), none counted as PASS"
  return "$bad"
}


# ---------------------------------------------------------------------------------------------------------------------------
# Exact revision and image identity
# ---------------------------------------------------------------------------------------------------------------------------
# kit_identity_check STAGE — STAGE is «loaded» (before the swap: the checkout is TARGET and the loaded image is TARGET's) or
# «serving» (after the swap: the web container runs TARGET's image and that image says TARGET). Every value must be EXACT:
#   KIT_TARGET_SHA       40 lower-case hex (never a short sha, a branch or a tag)
#   KIT_TARGET_IMAGE_ID  sha256:<64 hex> — the id of the image the release workflow built and the kit verified
#   KIT_TARGET_IMAGE     the local reference the kit loaded it as (e.g. juristid-main-web:<short sha>)
#   REPO                 the host checkout; KIT_WEB_CONTAINER (default juristid-main-web)
# KIT_GIT / KIT_DOCKER default to git / docker and are replaced by shims in the tests only. Prints one line per finding.
kit_identity_check() {
  local stage="$1" bad=0 head img baked cimg csha git="${KIT_GIT:-git}" docker="${KIT_DOCKER:-docker}"
  local web="${KIT_WEB_CONTAINER:-juristid-main-web}"
  [[ "${KIT_TARGET_SHA:-}" =~ ^[0-9a-f]{40}$ ]] || { echo "FAIL identity: KIT_TARGET_SHA [${KIT_TARGET_SHA:-}] is not a full 40-hex revision"; return 1; }
  [[ "${KIT_TARGET_IMAGE_ID:-}" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "FAIL identity: KIT_TARGET_IMAGE_ID [${KIT_TARGET_IMAGE_ID:-}] is not sha256:<64 hex>"; return 1; }
  case "$stage" in
    loaded)
      head="$("$git" -C "$REPO" rev-parse HEAD 2> /dev/null)" || head=""
      [ "$head" = "$KIT_TARGET_SHA" ] || { echo "FAIL identity: the checkout is [${head:-unreadable}], not TARGET $KIT_TARGET_SHA"; bad=1; }
      img="$("$docker" image inspect --format '{{.Id}}' "$KIT_TARGET_IMAGE" 2> /dev/null)" || img=""
      [ "$img" = "$KIT_TARGET_IMAGE_ID" ] || { echo "FAIL identity: $KIT_TARGET_IMAGE is [${img:-not loaded}], not $KIT_TARGET_IMAGE_ID"; bad=1; }
      baked="$("$docker" run --rm --entrypoint cat "$KIT_TARGET_IMAGE_ID" /app/GIT_SHA 2> /dev/null)" || baked=""
      [ "$baked" = "$KIT_TARGET_SHA" ] || { echo "FAIL identity: the image's /app/GIT_SHA is [${baked:-unreadable}], not $KIT_TARGET_SHA"; bad=1; }
      ;;
    serving)
      cimg="$("$docker" inspect --format '{{.Image}}' "$web" 2> /dev/null)" || cimg=""
      [ "$cimg" = "$KIT_TARGET_IMAGE_ID" ] || { echo "FAIL identity: $web runs [${cimg:-no container}], not $KIT_TARGET_IMAGE_ID"; bad=1; }
      csha="$("$docker" exec "$web" cat /app/GIT_SHA 2> /dev/null)" || csha=""
      [ "$csha" = "$KIT_TARGET_SHA" ] || { echo "FAIL identity: $web says revision [${csha:-unreadable}], not $KIT_TARGET_SHA"; bad=1; }
      ;;
    *) echo "FAIL identity: unknown stage $stage (loaded | serving)"; return 1;;
  esac
  [ "$bad" = 0 ] && echo "PASS identity ($stage): revision $KIT_TARGET_SHA, image $KIT_TARGET_IMAGE_ID"
  return "$bad"
}

# ---------------------------------------------------------------------------------------------------------------------------
# Sequence privileges and ownership (the reviewer's addition to the shape checks)
# ---------------------------------------------------------------------------------------------------------------------------
# kit_seq_rows ROLE — one line per public sequence: name|owned-by-ROLE (t/f)|privileges ROLE holds on it (USAGE,SELECT,UPDATE)
kit_seq_rows() {
  local r="$1"
  $SQ -c "select c.relname || '|' || case when pg_get_userbyid(c.relowner) = '$r' then 't' else 'f' end || '|' ||
  concat_ws(',', case when has_sequence_privilege('$r', c.oid, 'USAGE') then 'USAGE' end,
                 case when has_sequence_privilege('$r', c.oid, 'SELECT') then 'SELECT' end,
                 case when has_sequence_privilege('$r', c.oid, 'UPDATE') then 'UPDATE' end)
  from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = 'public' and c.relkind = 'S'
  order by c.relname" < /dev/null
}
# kit_owned_rows ROLE — every public relation (any kind) ROLE owns, one name per line
kit_owned_rows() {
  local r="$1"
  $SQ -c "select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace
  where n.nspname = 'public' and pg_get_userbyid(c.relowner) = '$r' order by c.relname" < /dev/null
}
# kit_sequence_shape ROLE DECLARED — ROLE holds exactly the DECLARED «sequence:PRIVILEGE» words on public sequences (both MCP
# roles: none — app/mcp_server/db_role.py and app/mcp_writes/db_role.py revoke ALL ON ALL SEQUENCES and their default
# privileges) and owns no public relation at all. A privilege the declaration does not name, or one it names that is missing, FAILs.
kit_sequence_shape() {
  local r="$1" declared="$2" rows owned held bad=0
  rows="$(kit_seq_rows "$r")" || { echo "FAIL sequences $r: could not read the catalogue"; return 1; }
  owned="$( { awk -F'|' '$2 == "t" {print $1}' <<<"$rows"; kit_owned_rows "$r"; } | sed '/^$/d' | LC_ALL=C sort -u)"
  held="$(awk -F'|' '$3 != "" {n = split($3, p, ","); for (i = 1; i <= n; i++) print $1 ":" p[i]}' <<<"$rows" | LC_ALL=C sort)"
  [ -z "$owned" ] || { echo "FAIL sequences $r: owns [$(tr '\n' ' ' <<<"$owned")] — a role that owns an object can grant itself anything on it"; bad=1; }
  if [ "$held" != "$(_kit_words "$declared")" ]; then
    echo "FAIL sequences $r: holds [$(tr '\n' ' ' <<<"$held")], declared [${declared:-nothing}]"; bad=1
  fi
  [ "$bad" = 0 ] && echo "PASS sequences $r: $(sed '/^$/d' <<<"$rows" | wc -l) public sequence(s), privileges exactly [${declared:-none}], owns nothing"
  return "$bad"
}

# ---------------------------------------------------------------------------------------------------------------------------
# Machine-readable deployment state
# ---------------------------------------------------------------------------------------------------------------------------
# kit_state_show — KEY=VALUE lines a script (or a person) can read without parsing prose:
#   FURTHEST=<phase|none>  AT=<UTC of that mark|->  PHASES=<n marks>  NEXT=<one token>  MIGRATED=<yes|no>  SERVING=<target|previous>
# NEXT is one of: run-d1 | rerun-d1 | run-d2 | rerun-d2 | accept | night-check | owner-decides
kit_state_show() {
  local last at n next migrated=no serving=previous
  last="$(kit_state_last)"
  at="$( [ -f "$REL/STATE" ] && awk -v p="$last" '$2 == p {t = $1} END {print t}' "$REL/STATE")"
  n="$( [ -f "$REL/STATE" ] && sed '/^$/d' "$REL/STATE" | wc -l || echo 0)"
  case "$last" in
    none) next=run-d1;; d1-start|d1-checkout-moved) next=rerun-d1;; d1-pass) next=run-d2;;
    d2-start|d2-backup-verified) next=rerun-d2;;
    d2-migrated|d2-grants-verified) next="owner-decides"; migrated=yes;;
    d2-swapped) next=accept; migrated=yes; serving=target;; d2-pass) next=accept; migrated=yes; serving=target;;
    accept-pass) next=night-check; migrated=yes; serving=target;;
  esac
  printf 'FURTHEST=%s\nAT=%s\nPHASES=%s\nNEXT=%s\nMIGRATED=%s\nSERVING=%s\n' "$last" "${at:--}" "${n:-0}" "$next" "$migrated" "$serving"
}

# ---------------------------------------------------------------------------------------------------------------------------
# A real failure is never a skip; a skip is never a pass
# ---------------------------------------------------------------------------------------------------------------------------
# kit_verdict_summary LOG — reads a check log whose verdict lines start «PASS », «FAIL » or «SKIPPED-READONLY  ». Any other
# «SKIP…» shape is itself a FAIL (an undeclared way of not running a check). The SKIPPED-READONLY lines are then held to the
# declared set by name (kit_readonly_skips). Prints «ACCEPTED: …» or «NOT ACCEPTED: …»; returns 0 only for ACCEPTED.
kit_verdict_summary() {
  local log="$1" pass fail ro odd rc=0
  [ -r "$log" ] || { echo "NOT ACCEPTED: $log unreadable"; return 1; }
  pass="$(grep -cE '^PASS ' "$log" || true)"
  fail="$(grep -cE '^FAIL ' "$log" || true)"
  ro="$(grep -cE '^SKIPPED-READONLY  ' "$log" || true)"
  odd="$(grep -E '^SKIP' "$log" | grep -vE '^SKIPPED-READONLY  ' | grep -vE '^SKIPPED-READONLY: [0-9]+ check' || true)"
  [ -z "$odd" ] || { echo "FAIL verdicts: a skip in an undeclared form: [$(head -3 <<<"$odd" | tr '\n' ' ')]"; rc=1; }
  [ "$fail" = 0 ] || rc=1
  kit_readonly_skips "$log" || rc=1
  [ "$pass" -gt 0 ] || { echo "FAIL verdicts: no check passed — an empty or truncated log is not an acceptance"; rc=1; }
  if [ "$rc" = 0 ]; then
    echo "ACCEPTED: $pass passed, 0 failed, $ro skipped by declaration (read-only), none counted as PASS"
  else
    echo "NOT ACCEPTED: $pass passed, $fail failed, $ro SKIPPED-READONLY (see the lines above)"
  fi
  return "$rc"
}

# ---------------------------------------------------------------------------------------------------------------------------
# The database roles: declared stage, the real compose commands, migration (PR #792 review, P2-03)
# ---------------------------------------------------------------------------------------------------------------------------
# What the next real release runs is these functions, not a printed plan:
#   d1-gates.sh step 6  kit_default_migrate_plan   `migrate --plan` in the TARGET image through the production compose file
#   d2-migrate.sh       kit_db_role_stage_check, then the migration through `web` (stage superuser) or the `migrate` service
#                       (stage split), the runtime grants re-asserted and verified as the runtime itself, the verifier's shape.
# The stage is DECLARED by the release (KIT_DB_ROLE_STAGE in expected-state/*.state: superuser | split) and must agree with
# BOTH the catalogue (who owns the database) and the host's migrator env file. A credential file's presence alone never selects a
# path: a missing, stale or incomplete file STOPs before anything is migrated.
#
#   KIT_CONFIG_DIR   the host's config directory (default /mnt/user/appdata/juristid-main/config)
#   KIT_PROJECT      the compose project (default juristid-main); REPO the checkout whose compose.yml is used
#   KIT_COMPOSE_ENV  extra `VAR=value` words for compose's environment (the e2e rehearsal's data root and env-file paths)
KIT_CONFIG_DIR="${KIT_CONFIG_DIR:-/mnt/user/appdata/juristid-main/config}"
KIT_PROJECT="${KIT_PROJECT:-juristid-main}"
KIT_DB_OWNER_ROLE="${KIT_DB_OWNER_ROLE:-juristid_owner}"
KIT_DB_BOOTSTRAP_ROLE="${KIT_DB_BOOTSTRAP_ROLE:-juristid}"
KIT_RUNTIME_ROLE="${KIT_RUNTIME_ROLE:-juristid_app}"
KIT_MIGRATOR_ROLE="${KIT_MIGRATOR_ROLE:-juristid_migrator}"

# kit_compose ARGS… — `docker compose` on the production project with the TARGET image (tag from KIT_TARGET_IMAGE), never a build
kit_compose() {
  local tag="${KIT_TARGET_IMAGE##*:}"
  # shellcheck disable=SC2086 # KIT_COMPOSE_ENV is a list of VAR=value words by design
  env JURISTID_IMAGE_TAG="$tag" JURISTID_GIT_SHA="${KIT_TARGET_SHA:-}" ${KIT_COMPOSE_ENV:-} \
    "${KIT_DOCKER:-docker}" compose -p "$KIT_PROJECT" -f "$REPO/deploy/unraid-main/compose.yml" "$@"
}

# kit_default_migrate_plan — `migrate --plan` in the TARGET image, as the runtime `web` would run it: through the production
# compose file (its network juristid-main-internal, its env file $KIT_CONFIG_DIR/juristid.env via JURISTID_ENV_FILE, POSTGRES_HOST
# from the db-env block). The r108 kit's `docker run --network juristid-main_default --env-file $REPO/deploy/unraid-main/
# juristid.env` named a network and a file that do not exist on the host, and no POSTGRES_HOST at all.
kit_default_migrate_plan() {
  KIT_COMPOSE_ENV="JURISTID_ENV_FILE=$KIT_CONFIG_DIR/juristid.env ${KIT_COMPOSE_ENV:-}" \
    kit_compose run --rm --no-deps -T web python manage.py migrate --plan 2>&1 < /dev/null
}

# kit_db_owner_now — the database's owner as the catalogue says it (one name, or nothing)
kit_db_owner_now() {
  $SQ -c "select pg_get_userbyid(datdba) from pg_database where datname = current_database()" < /dev/null 2> /dev/null
}

# kit_migrate_env_problems — why $KIT_CONFIG_DIR/juristid-migrate.env cannot run the migrate service, or nothing. Names and the
# two role names only; the password line's value is never read.
kit_migrate_env_problems() {
  local f="$KIT_CONFIG_DIR/juristid-migrate.env" mode
  [ -f "$f" ] || { echo "juristid-migrate.env is missing"; return 0; }
  mode="$(stat -c '%a' "$f" 2> /dev/null || echo '')"
  [ "$mode" = 600 ] || echo "juristid-migrate.env is mode ${mode:-unknown}, not 600"
  grep -qx "POSTGRES_USER=$KIT_MIGRATOR_ROLE" "$f" || echo "juristid-migrate.env does not say POSTGRES_USER=$KIT_MIGRATOR_ROLE"
  grep -qx "POSTGRES_ASSUME_ROLE=$KIT_DB_OWNER_ROLE" "$f" || echo "juristid-migrate.env does not say POSTGRES_ASSUME_ROLE=$KIT_DB_OWNER_ROLE"
  grep -Eq '^POSTGRES_PASSWORD=.+' "$f" || echo "juristid-migrate.env has no POSTGRES_PASSWORD line"
  if grep -Eq '^(JURISTID_PROCESS_ROLE|JURISTID_DB_BOOTSTRAP_PASSWORD)=' "$f"; then
    echo "juristid-migrate.env names JURISTID_PROCESS_ROLE or JURISTID_DB_BOOTSTRAP_PASSWORD, which belong to compose.yml / juristid-db-init.env"
  fi
  return 0
}

# kit_db_role_stage_check — the declared KIT_DB_ROLE_STAGE agrees with the catalogue and the migrator env file. Prints PASS or
# FAIL lines; returns 1 on any disagreement (nothing has been run).
kit_db_role_stage_check() {
  local owner env_problems bad=0
  case "${KIT_DB_ROLE_STAGE:-}" in
    superuser | split) ;;
    *) echo "FAIL db roles: KIT_DB_ROLE_STAGE [${KIT_DB_ROLE_STAGE:-}] is not declared superuser or split (expected-state)"; return 1;;
  esac
  owner="$(kit_db_owner_now)" || owner=""
  env_problems="$(kit_migrate_env_problems)"
  if [ "$KIT_DB_ROLE_STAGE" = superuser ]; then
    [ "$owner" = "$KIT_DB_BOOTSTRAP_ROLE" ] || { echo "FAIL db roles: declared superuser, but the database is owned by [${owner:-unreadable}], not $KIT_DB_BOOTSTRAP_ROLE — the cutover has begun; the release must declare split"; bad=1; }
    [ ! -e "$KIT_CONFIG_DIR/juristid-migrate.env" ] || { echo "FAIL db roles: declared superuser, but $KIT_CONFIG_DIR/juristid-migrate.env exists — a stale file from a rolled-back cutover, or a cutover in progress; Kaur decides"; bad=1; }
  else
    [ "$owner" = "$KIT_DB_OWNER_ROLE" ] || { echo "FAIL db roles: declared split, but the database is owned by [${owner:-unreadable}], not $KIT_DB_OWNER_ROLE"; bad=1; }
    [ -z "$env_problems" ] || { echo "FAIL db roles: declared split, but $(tr '\n' ';' <<<"$env_problems")"; bad=1; }
  fi
  [ "$bad" = 0 ] && echo "PASS db roles: declared $KIT_DB_ROLE_STAGE; the database owner [$owner] and the migrator env file agree"
  return "$bad"
}
