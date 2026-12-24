#!/usr/bin/env bash
# W059 prototype: the least-privilege role split, end to end, on a throwaway
# PostgreSQL 18 (remote compute job; synthetic data only, never production).
#
#   kcompute run --task roles-prototype --queue --detach
#
# The job's `postgres` service is the "production" cluster: its bootstrap
# superuser is named `juristid`, exactly as on the host. A second, *fresh*
# cluster (initdb from the PGDG PostgreSQL 18 packages) is the disaster-recovery
# target. Every step writes its output under artifacts/roles/ and a line to
# artifacts/roles/steps.tsv: <step> <PASS|FAIL|INFO> <detail>.
#
# Steps (DATABASE-ROLE-HARDENING-PLAN.md, "Prototype"):
#   A  production as today: migrate + seed as the superuser, MCP roles via
#      their own --apply, then roll matters back to 0054 (a release pending)
#   B  the cutover: bootstrap SQL as superuser, MCP --print-sql re-run with
#      --owner juristid_owner, runtime grants as the migrator
#   C  forward migration as the migrator (matters 0055 re-applied), grants again
#   D  runtime: checks, every worker/monitor command once, negative controls
#      over a real login (psql), the MCP roles' own E047/E050 problem lists
#   E  backup as juristid_backup (pg_read_all_data), restore into a fresh
#      cluster per RECOVERY.md, catalogue compared, runtime smoke on it
#   F  the whole pytest suite AS juristid_app (tests/role_harness.py), then
#      every failure re-run as the superuser to separate privilege from noise.
#      The harness's teardown flushes go through a login of its own
#      (juristid_test_flush, the migrator's shape with its own connection
#      allowance), so the migrator keeps production's CONNECTION LIMIT 4
#   R  rollback rehearsals (deploy/unraid-main/DATABASE-ROLE-CUTOVER.md,
#      "Rollback"), each on its own copy: R1 before the runtime switch, R2 after
#      it, R3 after the superuser password rotation (the previous juristid.env
#      no longer logs in), R4 after a forward migration (the code rollback's
#      reverse migration included), R5 after recovery onto a newly initialised
#      cluster
#   V  the kit's verifier role (ops/kit README) created in the cutover window
#      with --owner juristid_owner, checked as itself, re-asserted on rollback
set -uo pipefail

cd /work || exit 1
OUT=/work/artifacts/roles
mkdir -p "$OUT"
STEPS="$OUT/steps.tsv"
: >"$STEPS"
note() { printf '%s\t%s\t%s\n' "$1" "$2" "$3" | tee -a "$STEPS"; }
log() { echo "[$(date -u +%H:%M:%S)] $*" | tee -a "$OUT/run.log"; }

export PGHOST=postgres PGPORT=5432
SUPER=juristid SUPERPW=juristid
DB=juristid_prod
APP_PW="app-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
MIG_PW="mig-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
BAK_PW="bak-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
MCP_PW="mcp-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
MCPW_PW="mcw-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
VER_PW="ver-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
ROT_PW="rot-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
FLUSH_PW="flu-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
export MCP_PW MCPW_PW

# psql as a role: su_sql [db] <sql   /  as ROLE PW DB <sql
su_psql() { PGPASSWORD=$SUPERPW psql -X -v ON_ERROR_STOP=1 -U $SUPER -d "${1:-$DB}" "${@:2}"; }
as_psql() { local r=$1 p=$2 d=$3; shift 3; PGPASSWORD=$p psql -X -U "$r" -d "$d" "$@"; }

# Django as a role: dj ROLE PW [ASSUME] -- manage.py args
dj() {
  local user=$1 pw=$2 assume=$3; shift 3
  env JURISTID_INSTANCE_ROLE=live POSTGRES_HOST=postgres POSTGRES_DB="${DJ_DB:-$DB}" POSTGRES_USER="$user" POSTGRES_PASSWORD="$pw" \
    POSTGRES_ASSUME_ROLE="$assume" JURISTID_PROCESS_ROLE="${assume:+migrate}" DJANGO_SETTINGS_MODULE=config.settings \
    uv run --frozen python manage.py "$@"
}

log "uv sync"
uv sync --frozen >"$OUT/uv-sync.log" 2>&1 || { note setup FAIL "uv sync"; exit 1; }

# -- PostgreSQL 18 client + server from PGDG (the image ships a 16 client) --------
TOOLS=/tmp/pg18
fetch_pg18() {
  mkdir -p $TOOLS/dl $TOOLS/pg && cd $TOOLS/dl || return 1
  local pgdg=https://apt.postgresql.org/pub/repos/apt
  curl -fsSL --retry 3 -o Packages.gz "$pgdg/dists/noble-pgdg/main/binary-amd64/Packages.gz" || return 1
  python3 -c "import gzip,sys; open('Packages','wb').write(gzip.open(sys.argv[1]).read())" Packages.gz
  for package in postgresql-client-18 libpq5 postgresql-18; do
    read -r filename sha < <(awk -v want="$package" '
      /^Package: / { p = $2 } /^Version: / { v = $2 } /^Filename: / { f = $2 } /^SHA256: / { s = $2 }
      /^$/ { if (p == want) print v "\t" f "\t" s; p = v = f = s = "" }' Packages | sort -V | tail -n 1 | cut -f2,3)
    [ -n "${filename:-}" ] || return 1
    local deb; deb="$(basename "$filename")"
    curl -fsSL --retry 3 -o "$deb" "$pgdg/$filename" || return 1
    printf '%s  %s\n' "$sha" "$deb" | sha256sum -c --quiet - || return 1
    echo "$deb sha256 $sha (noble-pgdg index)" >>"$OUT/pg18-packages.txt"
    if command -v dpkg-deb >/dev/null; then dpkg-deb -x "$deb" $TOOLS/pg
    else mkdir -p "x-$package" && (cd "x-$package" && ar x "../$deb" && tar -xf data.tar.* -C $TOOLS/pg); fi
  done
  cd /work || exit 1
}
if fetch_pg18; then
  export PATH="$TOOLS/pg/usr/lib/postgresql/18/bin:$PATH"
  export LD_LIBRARY_PATH="$TOOLS/pg/usr/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  pg_dump --version | tee -a "$OUT/run.log"
  note setup PASS "PGDG 18 client+server unpacked ($(pg_dump --version))"
else
  cd /work || exit 1
  note setup FAIL "could not fetch the PostgreSQL 18 packages: E falls back to dropping roles"
fi

su_psql postgres -Atc "SELECT version(), rolsuper FROM pg_roles WHERE rolname = current_user" | tee "$OUT/server.txt"

# -- catalogue snapshot (owners, grants, default ACLs, triggers, memberships) ---------
snapshot() { # snapshot FILE [db] [psql-function]
  local f=$1 d=${2:-$DB} run=${3:-su_psql}
  $run "$d" -At <<'SQL' >"$f"
SELECT 'owner', c.relkind, c.relname, pg_get_userbyid(c.relowner) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN ('r','v','S','m') ORDER BY 3;
SELECT 'acl', c.relname, array_to_string(ARRAY(SELECT x::text FROM unnest(c.relacl) x ORDER BY 1), ' ') FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN ('r','v','S') ORDER BY 2;
SELECT 'colacl', count(*) FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND a.attacl IS NOT NULL;
SELECT 'defacl', pg_get_userbyid(defaclrole), defaclobjtype, array_to_string(ARRAY(SELECT x::text FROM unnest(defaclacl) x ORDER BY 1), ' ') FROM pg_default_acl ORDER BY 2,3;
SELECT 'trigger', c.relname, t.tgname, t.tgenabled FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid WHERE NOT t.tgisinternal ORDER BY 2,3;
SELECT 'func', p.proname, pg_get_userbyid(p.proowner) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' ORDER BY 2;
SELECT 'db', datname, pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database();
SELECT 'schema', nspname, pg_get_userbyid(nspowner), nspacl::text FROM pg_namespace WHERE nspname='public';
SELECT 'role', rolname, rolsuper, rolcreaterole, rolcreatedb, rolcanlogin, rolreplication, rolbypassrls, rolinherit FROM pg_roles WHERE rolname LIKE 'juristid%' ORDER BY 2;
SELECT 'member', r.rolname, m.rolname, a.inherit_option, a.set_option, a.admin_option FROM pg_auth_members a JOIN pg_roles r ON r.oid=a.roleid JOIN pg_roles m ON m.oid=a.member WHERE m.rolname LIKE 'juristid%' ORDER BY 2,3;
SELECT 'rolesetting', r.rolname, s.setconfig::text FROM pg_db_role_setting s JOIN pg_roles r ON r.oid=s.setrole ORDER BY 2;
SQL
}
counts() { su_psql "$DB" -At -c "SELECT 'matters', count(*) FROM matters_matter UNION ALL SELECT 'entries', count(*) FROM matters_entry UNION ALL SELECT 'revisions', count(*) FROM matters_entryrevision UNION ALL SELECT 'changeevents', count(*) FROM audit_changeevent UNION ALL SELECT 'users', count(*) FROM accounts_user UNION ALL SELECT 'documents', count(*) FROM documents_document"; }

# =============================================================================
# A  production as it is today
# =============================================================================
log "A: create $DB as the superuser and migrate as the superuser"
su_psql postgres -c "DROP DATABASE IF EXISTS $DB" -c "CREATE DATABASE $DB"
if dj $SUPER $SUPERPW "" migrate --noinput >"$OUT/A-migrate.log" 2>&1; then note A PASS "migrate as superuser"; else note A FAIL "migrate as superuser"; fi
DJANGO_DEBUG=1 dj $SUPER $SUPERPW "" seed_dev_data >"$OUT/A-seed.log" 2>&1 && note A PASS "seed_dev_data" || note A FAIL "seed_dev_data (see A-seed.log)"
dj $SUPER $SUPERPW "" mcp_db_role --apply --password-env MCP_PW >"$OUT/A-mcp.log" 2>&1 && note A PASS "mcp_db_role --apply (as today, from web)" || note A FAIL "mcp_db_role --apply"
dj $SUPER $SUPERPW "" mcp_writer_db_role --apply --password-env MCPW_PW >>"$OUT/A-mcp.log" 2>&1 && note A PASS "mcp_writer_db_role --apply" || note A FAIL "mcp_writer_db_role --apply"
dj $SUPER $SUPERPW "" migrate matters 0054 --noinput >"$OUT/A-rollback-0055.log" 2>&1 && note A PASS "matters back to 0054 (a release pending)" || note A FAIL "migrate matters 0054"
counts >"$OUT/A-counts.txt"; snapshot "$OUT/A-catalog.txt"
log "A: W059 as today"
DJ_DB=$DB env REAL_DATA_ALLOWED=1 POSTGRES_HOST=postgres POSTGRES_DB=$DB POSTGRES_USER=$SUPER POSTGRES_PASSWORD=$SUPERPW DJANGO_SETTINGS_MODULE=config.settings \
  uv run --frozen python -c "import django;django.setup();from django.test.utils import override_settings
from app.core.checks import check_application_database_role as c
with override_settings(REAL_DATA_ALLOWED=True):
    [print(w.id, w.msg) for w in c(databases=['default'])]" >"$OUT/A-W059.txt" 2>&1
grep -q "juristid.W059" "$OUT/A-W059.txt" && note A PASS "W059 warns for the superuser (as in production)" || note A FAIL "W059 did not warn"

# =============================================================================
# B  the cutover
# =============================================================================
log "B: bootstrap SQL"
printf '%s %s\n%s %s\n%s %s\n' juristid_app "$APP_PW" juristid_migrator "$MIG_PW" juristid_backup "$BAK_PW" |
  dj $SUPER x "" database_roles --print-bootstrap-sql --previous-owner $SUPER --passwords-stdin >"$OUT/B-bootstrap.sql" 2>"$OUT/B-bootstrap.err"
sed -E "s/SCRAM-SHA-256\\\$[^']*/SCRAM-SHA-256\$<verifier>/" "$OUT/B-bootstrap.sql" >"$OUT/B-bootstrap.redacted.sql"
grep -q "$APP_PW" "$OUT/B-bootstrap.sql" && note B FAIL "a password reached the bootstrap SQL" || note B PASS "bootstrap SQL holds verifiers only"
if su_psql "$DB" -1 -f "$OUT/B-bootstrap.sql" >"$OUT/B-bootstrap.out" 2>&1; then note B PASS "bootstrap SQL applied as superuser (one transaction)"; else note B FAIL "bootstrap SQL (B-bootstrap.out)"; fi
rm -f "$OUT/B-bootstrap.sql"
out=$(su_psql "$DB" -c "BEGIN; REASSIGN OWNED BY $SUPER TO juristid_owner; ROLLBACK" 2>&1)
note B INFO "REASSIGN OWNED BY the bootstrap superuser (why the per-object transfer): $(echo "$out" | grep -m1 ERROR | cut -c1-140)"
log "B: MCP roles re-asserted for the new owner"
{ dj juristid_app "$APP_PW" "" mcp_db_role --print-sql --owner juristid_owner
  dj juristid_app "$APP_PW" "" mcp_writer_db_role --print-sql --owner juristid_owner; } >"$OUT/B-mcp.sql" 2>"$OUT/B-mcp.err"
su_psql "$DB" -1 -f "$OUT/B-mcp.sql" >"$OUT/B-mcp.out" 2>&1 && note B PASS "MCP --print-sql --owner juristid_owner applied" || note B FAIL "MCP re-assert (B-mcp.out)"
dj juristid_migrator "$MIG_PW" juristid_owner database_roles --apply-runtime-grants >"$OUT/B-grants.log" 2>&1 && note B PASS "runtime grants as migrator (SET ROLE owner)" || note B FAIL "runtime grants (B-grants.log)"
log "V: the kit's verifier role, created in the cutover window (reader shape, --owner juristid_owner)"
dj juristid_app "$APP_PW" "" mcp_db_role --print-sql --role juristid_verify --owner juristid_owner >"$OUT/V-verify.sql" 2>"$OUT/V-verify.err"
su_psql "$DB" -1 -f "$OUT/V-verify.sql" >"$OUT/V-verify.out" 2>&1 && note V PASS "juristid_verify created by --print-sql --owner juristid_owner | psql (superuser)" || note V FAIL "verifier role (V-verify.out)"
# in production the password is set with psql's \password (computed client-side, never echoed)
su_psql "$DB" -c "ALTER ROLE juristid_verify PASSWORD '$VER_PW'" >/dev/null 2>&1
counts >"$OUT/B-counts.txt"; snapshot "$OUT/B-catalog.txt"
diff -q "$OUT/A-counts.txt" "$OUT/B-counts.txt" >/dev/null && note B PASS "row counts unchanged by the cutover" || note B FAIL "row counts changed"
left=$(su_psql "$DB" -At -c "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND pg_get_userbyid(c.relowner)='$SUPER'")
note B "$([ "$left" = 0 ] && echo PASS || echo FAIL)" "relations still owned by the superuser in public: $left"
fleft=$(su_psql "$DB" -At -c "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace LEFT JOIN pg_depend d ON d.objid=p.oid AND d.deptype='e' WHERE n.nspname='public' AND pg_get_userbyid(p.proowner)='$SUPER' AND d.objid IS NULL")
note B "$([ "$fleft" = 0 ] && echo PASS || echo FAIL)" "non-extension functions still owned by the superuser: $fleft"

# =============================================================================
# C  a release's forward migration, as the migrator
# =============================================================================
log "C: migrate as migrator"
dj juristid_app "$APP_PW" "" migrate --noinput >"$OUT/C-migrate-as-runtime.log" 2>&1 && note C FAIL "the RUNTIME role could migrate" || note C PASS "the runtime role cannot migrate ($(grep -o 'permission denied[^"]*\|must be owner[^"]*' "$OUT/C-migrate-as-runtime.log" | head -1))"
dj juristid_migrator "$MIG_PW" juristid_owner migrate --noinput >"$OUT/C-migrate.log" 2>&1 && note C PASS "migrate as migrator: matters 0055 re-applied on an append-only table it does not log in as" || note C FAIL "migrate as migrator (C-migrate.log)"
dj juristid_migrator "$MIG_PW" juristid_owner database_roles --apply-runtime-grants >>"$OUT/C-migrate.log" 2>&1 && note C PASS "grants re-asserted after migrate" || note C FAIL "grants after migrate"
if dj juristid_migrator "$MIG_PW" "" migrate --noinput >"$OUT/C-migrate-no-assume.log" 2>&1; then note C FAIL "the migrator WITHOUT SET ROLE could run migrate"
elif grep -q "permission denied" "$OUT/C-migrate-no-assume.log"; then note C PASS "the migrator WITHOUT SET ROLE holds nothing: $(grep -o 'permission denied for table [a-z_]*' "$OUT/C-migrate-no-assume.log" | head -1)"
else note C FAIL "migrator without SET ROLE failed for another reason (C-migrate-no-assume.log)"; fi
su_psql "$DB" -At -c "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname='matters_entryrevision'" | sed 's/^/entryrevision owner after migrate: /' >>"$OUT/run.log"

# =============================================================================
# D  the runtime
# =============================================================================
log "D: runtime self-check and system checks"
dj juristid_app "$APP_PW" "" database_roles --check >"$OUT/D-check.txt" 2>&1 && note D PASS "database_roles --check as juristid_app: $(tail -1 "$OUT/D-check.txt")" || note D FAIL "database_roles --check ($(tail -1 "$OUT/D-check.txt"))"
dj juristid_app "$APP_PW" "" check --database default >"$OUT/D-system-check.txt" 2>&1 && note D PASS "manage.py check --database default as runtime" || note D FAIL "manage.py check (D-system-check.txt)"
env REAL_DATA_ALLOWED=1 POSTGRES_HOST=postgres POSTGRES_DB=$DB POSTGRES_USER=juristid_app POSTGRES_PASSWORD=$APP_PW DJANGO_SETTINGS_MODULE=config.settings \
  uv run --frozen python -c "import django;django.setup();from django.test.utils import override_settings
from app.core.checks import check_application_database_role as c
with override_settings(REAL_DATA_ALLOWED=True):
    print(c(databases=['default']))" >"$OUT/D-W059.txt" 2>&1
grep -q "^\[\]$" "$OUT/D-W059.txt" && note D PASS "W059 silent for juristid_app" || note D FAIL "W059 as runtime: $(tail -1 "$OUT/D-W059.txt")"
dj juristid_app "$APP_PW" "" migration_plan >"$OUT/D-migration-plan.txt" 2>&1; note D INFO "migration_plan as runtime rc=$?"
log "D: the startup privilege check (serve-after-checks.sh: check --deploy --database default), report and enforce"
for who in "juristid_app:$APP_PW" "$SUPER:$SUPERPW"; do
  IFS=: read -r role pw <<<"$who"
  REAL_DATA_ALLOWED=1 JURISTID_DB_ROLE_ENFORCE=0 dj "$role" "$pw" "" check --database default >"$OUT/D-startup-$role-report.txt" 2>&1
  REAL_DATA_ALLOWED=1 JURISTID_DB_ROLE_ENFORCE=1 dj "$role" "$pw" "" check --database default >"$OUT/D-startup-$role-enforce.txt" 2>&1
done
! grep -q "juristid\.[EW]059" "$OUT/D-startup-juristid_app-report.txt" "$OUT/D-startup-juristid_app-enforce.txt" && note D PASS "startup check: juristid_app passes, reported and enforced" || note D FAIL "startup check names juristid_app"
grep -q "juristid.W059" "$OUT/D-startup-$SUPER-report.txt" && grep -q "juristid.E059" "$OUT/D-startup-$SUPER-enforce.txt" && note D PASS "startup check: the superuser is W059 reported, E059 enforced" || note D FAIL "startup check for the superuser (D-startup-$SUPER-*.txt)"
REAL_DATA_ALLOWED=1 JURISTID_DB_ROLE_ENFORCE=1 dj juristid_migrator "$MIG_PW" juristid_owner check --database default >"$OUT/D-startup-migrator-enforce.txt" 2>&1
! grep -q "juristid\.[EW]059" "$OUT/D-startup-migrator-enforce.txt" && note D PASS "startup check, enforced, never refuses the authorised migration process (migrator SET ROLE owner)" || note D FAIL "enforced check refused the migrator (D-startup-migrator-enforce.txt)"
log "D: administrative commands written for a superuser web, after the split"
if dj juristid_app "$APP_PW" "" mcp_db_role --apply --owner juristid_owner >"$OUT/D-old-mcp-apply.txt" 2>&1; then note D FAIL "mcp_db_role --apply ran as juristid_app"
elif grep -q "not a superuser" "$OUT/D-old-mcp-apply.txt"; then note D PASS "mcp_db_role --apply as juristid_app refuses by name, nothing changed"
else note D FAIL "mcp_db_role --apply failed otherwise (D-old-mcp-apply.txt)"; fi
if dj juristid_app "$APP_PW" "" mcp_writer_db_role --print-sql >"$OUT/D-old-writer-print.txt" 2>&1; then note D FAIL "mcp_writer_db_role --print-sql took juristid_app as the owner"
elif grep -q "Pass --owner juristid_owner" "$OUT/D-old-writer-print.txt"; then note D PASS "mcp_writer_db_role --print-sql without --owner refuses the runtime as grantor"
else note D FAIL "mcp_writer_db_role --print-sql failed otherwise (D-old-writer-print.txt)"; fi
log "V: the verifier as itself"
env POSTGRES_HOST=postgres POSTGRES_DB=$DB POSTGRES_USER=juristid_verify POSTGRES_PASSWORD=$VER_PW DJANGO_SETTINGS_MODULE=config.settings \
  uv run --frozen python -c "import django;django.setup()
from django.db import connection
from app.mcp_server import db_role as m
with connection.cursor() as c:
    print(m.privilege_problems(c))" >"$OUT/V-verify-problems.txt" 2>&1
grep -q "^\[\]$" "$OUT/V-verify-problems.txt" && note V PASS "juristid_verify: the reader's shape, no privilege problems" || note V FAIL "juristid_verify: $(tail -1 "$OUT/V-verify-problems.txt" | cut -c1-200)"

log "D: every worker and monitor command once, as the runtime"
run_cmd() { local name=$1; shift
  if dj juristid_app "$APP_PW" "" "$@" >"$OUT/D-cmd-$name.log" 2>&1; then rc=0; else rc=$?; fi
  if grep -qi "permission denied\|must be owner\|InsufficientPrivilege" "$OUT/D-cmd-$name.log"; then note D FAIL "$name: privilege refusal (rc=$rc)"
  else note D "$([ $rc = 0 ] && echo PASS || echo INFO)" "$name rc=$rc, no privilege refusal"; fi; }
mkdir -p /tmp/ev /tmp/der /tmp/leg /tmp/pend
export EVIDENCE_ROOT=/tmp/ev DERIVATIVE_ROOT=/tmp/der LEGACY_SOURCE_ROOT=/tmp/leg PENDING_UPLOAD_ROOT=/tmp/pend
run_cmd intake-reader run_intake_reader --once
run_cmd searchindex run_search_refresh_worker --once
run_cmd search-freshness check_search_freshness
run_cmd intake-sweeper prune_intake_staging
run_cmd intake-staging-check check_intake_staging
run_cmd notifications generate_commencement_reminders
run_cmd notifications-check generate_commencement_reminders --check
run_cmd production-status production_status
run_cmd audit-failures audit_failures --since 24h --format monitor
run_cmd evidence-integrity check_evidence_integrity
run_cmd domain-invariants check_domain_invariants
run_cmd lovable-prune lovable_sync prune-observations
run_cmd data-sync-poll data_sync_requests poll --kind lovable
run_cmd deployment-readiness deployment_readiness
run_cmd search-rebuild rebuild_search_index
run_cmd ai-usage-retention ai_usage_retention

log "D: the runtime writes an entry and corrects it (an EntryRevision row for the trigger cases)"
if dj juristid_app "$APP_PW" "" shell -c "from tests.factories import EntryFactory
from app.matters.entry_services import edit_entry
from app.matters.models import EntryRevision
e = EntryFactory()
edit_entry(entry=e, body='<p>Parandatud.</p>')
print('revisions', EntryRevision.objects.count())" >"$OUT/D-revision.log" 2>&1; then note D PASS "runtime created an entry and a correction ($(tail -1 "$OUT/D-revision.log"))"
else note D FAIL "runtime could not create a correction (D-revision.log)"; fi
log "D: negative controls over a real login"
pos() { local out; out=$(as_psql "$1" "$2" "$DB" -v ON_ERROR_STOP=1 -Atc "$3" 2>&1) && note D PASS "$1 may: $3" || note D FAIL "$1 refused: $3 -> $(echo "$out"|head -1)"; }
neg() { # neg ROLE PW SQL EXPECT-REGEX
  local out; out=$(as_psql "$1" "$2" "$DB" -v ON_ERROR_STOP=1 -Atc "$3" 2>&1); local rc=$?
  if { [ $rc -ne 0 ] && grep -Eqi "$4" <<<"$out"; } || grep -q "no privileges were granted" <<<"$out"; then note D PASS "$1 refused: $3 -> $(echo "$out" | grep -Ei "error|warning" | head -1 | cut -c1-110)"
  else note D FAIL "$1 NOT refused as expected: $3 -> rc=$rc $(echo "$out" | head -1 | cut -c1-110)"; fi; }
for s in \
  "CREATE ROLE tq_evil LOGIN|permission denied" \
  "ALTER ROLE juristid_app SUPERUSER|permission denied" \
  "ALTER ROLE juristid_app CREATEROLE|permission denied" \
  "GRANT juristid_owner TO juristid_app|permission denied" \
  "SET ROLE juristid_owner|permission denied" \
  "SET ROLE juristid|permission denied" \
  "GRANT SELECT ON accounts_user TO PUBLIC|permission denied|no privileges were granted" \
  "GRANT TRUNCATE ON audit_changeevent TO juristid_app|permission denied|no privileges were granted" \
  "ALTER TABLE matters_entryrevision DISABLE TRIGGER ALL|must be owner" \
  "ALTER TABLE matters_entryrevision DISABLE TRIGGER matters_entryrevision_append_only|must be owner" \
  "ALTER TABLE matters_matter ADD COLUMN tq int|must be owner" \
  "DROP TABLE audit_changeevent|must be owner" \
  "CREATE TABLE tq_probe(i int)|permission denied" \
  "CREATE FUNCTION tq_f() RETURNS int LANGUAGE sql AS 'select 1'|permission denied" \
  "CREATE EXTENSION hstore|permission denied" \
  "SET session_replication_role = replica|permission denied" \
  "UPDATE matters_entryrevision SET id = id|Append-only table" \
  "DELETE FROM matters_entryrevision|Append-only table" \
  "TRUNCATE matters_matter|permission denied" \
  "TRUNCATE audit_changeevent|permission denied" \
  "COPY (SELECT 1) TO PROGRAM 'id'|permission denied|must be superuser" \
  "COPY (SELECT 1) TO '/tmp/x'|permission denied|must be superuser" \
  "COPY matters_matter FROM '/etc/passwd'|permission denied|must be superuser" \
  "SELECT pg_read_file('/etc/passwd')|permission denied" \
  "SELECT lo_import('/etc/passwd')|permission denied" \
  "SELECT rolpassword FROM pg_authid|permission denied" \
  "ALTER SYSTEM SET log_statement='none'|permission denied" \
  "ALTER DATABASE juristid_prod SET jit = on|must be owner" \
  "ALTER DEFAULT PRIVILEGES FOR ROLE juristid_owner GRANT ALL ON TABLES TO juristid_app|permission denied" \
\
  "REINDEX TABLE matters_matter|must be owner|permission denied" \
\
  "INSERT INTO django_migrations (app, name, applied) VALUES ('x', 'y', now())|permission denied" \
  "DELETE FROM django_migrations WHERE app = 'matters'|permission denied" \
  ; do neg juristid_app "$APP_PW" "${s%%|*}" "${s#*|}"; done
pos juristid_app "$APP_PW" "SELECT count(*) FROM django_migrations"
# A SET inside a one-command psql -c runs in a transaction that already began
# read-only, so the read-only switch-off goes in at connection start instead:
# what must refuse the write is the missing privilege, not read-only mode.
for s in \
  "UPDATE core_nightlysteprecord SET rc = rc WHERE false|permission denied" \
  "INSERT INTO core_cache (cache_key, value, expires) VALUES ('k','v',now())|permission denied" \
  ; do PGOPTIONS='-c default_transaction_read_only=off' neg juristid_verify "$VER_PW" "${s%%|*}" "${s#*|}"; done
neg juristid_verify "$VER_PW" "SELECT count(*) FROM accounts_user" "permission denied"
# the migrator, logged in without SET ROLE, holds nothing; with it, still no superuser power
for s in \
  "SELECT count(*) FROM matters_matter|permission denied" \
  "COPY (SELECT 1) TO PROGRAM 'id'|permission denied|must be superuser" \
  "CREATE ROLE tq_evil2|permission denied" \
  "SET ROLE juristid_owner; SET session_replication_role = replica|permission denied" \
  "SET ROLE juristid_owner; ALTER ROLE juristid_owner SUPERUSER|permission denied" \
  "SET ROLE juristid_owner; SELECT pg_read_file('/etc/passwd')|permission denied" \
  ; do neg juristid_migrator "$MIG_PW" "${s%%|*}" "${s#*|}"; done
for s in \
  "INSERT INTO core_cache SELECT * FROM core_cache WHERE false|permission denied" \
  "DELETE FROM matters_matter|permission denied" \
  "COPY (SELECT 1) TO PROGRAM 'id'|permission denied|must be superuser" \
  ; do neg juristid_backup "$BAK_PW" "${s%%|*}" "${s#*|}"; done
# positive: what the runtime must still do
pos juristid_app "$APP_PW" "BEGIN; INSERT INTO core_cache VALUES ('tq','v', now()); UPDATE core_cache SET value='w' WHERE cache_key='tq'; DELETE FROM core_cache WHERE cache_key='tq'; ROLLBACK"
pos juristid_app "$APP_PW" "SELECT count(*) FROM audit_changeevent"
pos juristid_app "$APP_PW" "SELECT pg_advisory_lock(7,7), pg_advisory_unlock(7,7)"
pos juristid_app "$APP_PW" "BEGIN; CREATE TEMP TABLE tq_t(i int); ROLLBACK"
pos juristid_backup "$BAK_PW" "SELECT count(*) FROM accounts_user"

log "D: MCP roles' own checks (E047/E050) under the new owner"
for pair in "juristid_mcp:$MCP_PW:app.mcp_server.db_role:privilege_problems(c)" "juristid_mcp_writer:$MCPW_PW:app.mcp_writes.db_role:privilege_problems_writer(c, expected_role='juristid_mcp_writer')"; do
  IFS=: read -r role pw mod call <<<"$pair"
  env POSTGRES_HOST=postgres POSTGRES_DB=$DB POSTGRES_USER=$role POSTGRES_PASSWORD=$pw DJANGO_SETTINGS_MODULE=config.settings \
    uv run --frozen python -c "import django;django.setup()
from django.db import connection
import $mod as m
with connection.cursor() as c:
    print(m.$call)" >"$OUT/D-$role.txt" 2>&1
  grep -q "^\[\]$" "$OUT/D-$role.txt" && note D PASS "$role: no privilege problems" || note D FAIL "$role: $(tail -1 "$OUT/D-$role.txt" | cut -c1-200)"
done

# =============================================================================
# E  backup and restore
# =============================================================================
log "E: backup as juristid_backup"
PGPASSWORD=$BAK_PW pg_dump -h postgres -U juristid_backup -d $DB --format=custom -f /tmp/backup.dump 2>"$OUT/E-dump.err" \
  && note E PASS "pg_dump --format=custom as juristid_backup ($(stat -c %s /tmp/backup.dump) bytes)" || note E FAIL "pg_dump as backup role: $(head -2 "$OUT/E-dump.err")"
pg_restore --list /tmp/backup.dump >"$OUT/E-toc.txt" 2>&1 && note E PASS "pg_restore --list: $(grep -c '^[0-9]' "$OUT/E-toc.txt") entries" || note E FAIL "pg_restore --list"
pg_restore --file=/dev/null /tmp/backup.dump 2>"$OUT/E-read.err" && note E PASS "pg_restore reads the data to the end (verify level 2)" || note E FAIL "pg_restore full read"
PGPASSWORD=$SUPERPW pg_dump -h postgres -U $SUPER -d $DB --format=custom -f /tmp/backup-su.dump 2>/dev/null
# the header (";" lines) carries the archive time, which always differs
pg_restore --list /tmp/backup.dump | grep -v '^;' | sed 's/^[0-9]*; [0-9]* [0-9]* //' | sort >/tmp/toc-b; pg_restore --list /tmp/backup-su.dump | grep -v '^;' | sed 's/^[0-9]*; [0-9]* [0-9]* //' | sort >/tmp/toc-s
diff /tmp/toc-s /tmp/toc-b >"$OUT/E-toc-diff.txt" && note E PASS "backup-role dump has the superuser dump's table of contents" || note E FAIL "TOC differs from the superuser dump (E-toc-diff.txt)"
pg_restore --schema-only --file=- /tmp/backup.dump >/tmp/schema.sql 2>/dev/null
bash -c '. scripts/deploy/lib.sh && dump_roles' </tmp/schema.sql >"$OUT/E-dump-roles.txt" 2>&1; note E INFO "roles the dump needs: $(tr '\n' ' ' <"$OUT/E-dump-roles.txt")"

# =============================================================================
# G  rollback of the split (stage 1), on a copy of the cut-over database
# =============================================================================
log "G: rollback on a copy"
su_psql postgres -c "DROP DATABASE IF EXISTS juristid_rb" -c "CREATE DATABASE juristid_rb TEMPLATE $DB" >/dev/null 2>&1
DJ_DB=juristid_rb dj $SUPER x "" database_roles --print-rollback-sql --previous-owner $SUPER >"$OUT/G-rollback.sql" 2>"$OUT/G-rollback.err"
{ DJ_DB=juristid_rb dj $SUPER x "" mcp_db_role --print-sql --owner $SUPER; DJ_DB=juristid_rb dj $SUPER x "" mcp_writer_db_role --print-sql --owner $SUPER
  DJ_DB=juristid_rb dj $SUPER x "" mcp_db_role --print-sql --role juristid_verify --owner $SUPER; } >>"$OUT/G-rollback.sql" 2>>"$OUT/G-rollback.err"
su_psql juristid_rb -1 -f "$OUT/G-rollback.sql" >"$OUT/G-rollback.out" 2>&1 && note G PASS "rollback SQL + MCP re-assert (--owner $SUPER) applied" || note G FAIL "rollback SQL (G-rollback.out)"
lo=$(su_psql juristid_rb -At -c "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND pg_get_userbyid(c.relowner)<>'$SUPER'")
note G "$([ "$lo" = 0 ] && echo PASS || echo FAIL)" "relations not owned by $SUPER after rollback: $lo; db owner $(su_psql juristid_rb -At -c "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname='juristid_rb'")"
DJ_DB=juristid_rb dj $SUPER $SUPERPW "" check --database default >"$OUT/G-check.log" 2>&1 && note G PASS "app as the superuser again: manage.py check" || note G FAIL "check after rollback"
DJ_DB=juristid_rb dj $SUPER $SUPERPW "" run_search_refresh_worker --once >>"$OUT/G-check.log" 2>&1 && note G PASS "app as the superuser again: search worker once" || note G FAIL "worker after rollback"
out=$(as_psql juristid_app "$APP_PW" juristid_rb -Atc "SELECT count(*) FROM matters_matter" 2>&1) && note G FAIL "runtime still reads after rollback" || note G PASS "runtime role holds nothing after rollback: $(echo "$out" | head -1 | cut -c1-80)"
for pair in "juristid_mcp:$MCP_PW:app.mcp_server.db_role:privilege_problems(c)" "juristid_mcp_writer:$MCPW_PW:app.mcp_writes.db_role:privilege_problems_writer(c, expected_role='juristid_mcp_writer')"; do
  IFS=: read -r role pw mod call <<<"$pair"
  env POSTGRES_HOST=postgres POSTGRES_DB=juristid_rb POSTGRES_USER=$role POSTGRES_PASSWORD=$pw DJANGO_SETTINGS_MODULE=config.settings     uv run --frozen python -c "import django;django.setup()
from django.db import connection
import $mod as m
with connection.cursor() as c:
    print(m.$call)" >"$OUT/G-$role.txt" 2>&1
  grep -q "^\[\]$" "$OUT/G-$role.txt" && note G PASS "after rollback $role: no privilege problems" || note G FAIL "after rollback $role: $(tail -1 "$OUT/G-$role.txt" | cut -c1-200)"
done

# =============================================================================
# R  rollback rehearsals, each on its own copy of the cut-over, migrated database
# =============================================================================
# The rollback is the same SQL at every stage (database_roles --print-rollback-sql
# plus the MCP roles and the verifier re-asserted with --owner juristid); what
# changes from stage to stage is WHO can still run it and what the application's
# environment file must say afterwards. G above is the SQL itself; R1..R5 are the
# stages. rb_apply DB SUPERUSER-PASSWORD: the operator's rollback, as the superuser.
rb_apply() {
  local d=$1 pw=$2 tag=$3
  { DJ_DB=$d dj $SUPER x "" database_roles --print-rollback-sql --previous-owner $SUPER
    DJ_DB=$d dj $SUPER x "" mcp_db_role --print-sql --owner $SUPER
    DJ_DB=$d dj $SUPER x "" mcp_writer_db_role --print-sql --owner $SUPER
    DJ_DB=$d dj $SUPER x "" mcp_db_role --print-sql --role juristid_verify --owner $SUPER; } >"$OUT/$tag-rollback.sql" 2>"$OUT/$tag-rollback.err"
  PGPASSWORD=$pw psql -X -v ON_ERROR_STOP=1 -U $SUPER -d "$d" -1 -f "$OUT/$tag-rollback.sql" >"$OUT/$tag-rollback.out" 2>&1 || return 1
  local lo; lo=$(PGPASSWORD=$pw psql -X -U $SUPER -d "$d" -At -c "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND pg_get_userbyid(c.relowner)<>'$SUPER'")
  [ "$lo" = 0 ]
}
copy_of() { su_psql postgres -c "DROP DATABASE IF EXISTS $1 WITH (FORCE)" -c "CREATE DATABASE $1 TEMPLATE $2" >/dev/null 2>&1; }
app_works() { # app_works DB USER PW TAG: the application's own start-up and one worker pass
  DJ_DB=$1 dj "$2" "$3" "" check --database default >"$OUT/$4-app.log" 2>&1 &&
  DJ_DB=$1 dj "$2" "$3" "" run_search_refresh_worker --once >>"$OUT/$4-app.log" 2>&1
}

log "R1: rollback BEFORE the runtime switch (stage 1 done, juristid.env still names the superuser)"
copy_of juristid_r1 $DB
app_works juristid_r1 $SUPER $SUPERPW R1-before && note R PASS "R1: after stage 1 alone the app, still the superuser, runs unchanged" || note R FAIL "R1: stage 1 broke the superuser app (R1-before-app.log)"
rb_apply juristid_r1 $SUPERPW R1 && note R PASS "R1: rollback SQL as the superuser; every relation owned by $SUPER again" || note R FAIL "R1: rollback (R1-rollback.out)"
app_works juristid_r1 $SUPER $SUPERPW R1-after && note R PASS "R1: app as the superuser after rollback" || note R FAIL "R1: app after rollback (R1-after-app.log)"

log "R2: rollback AFTER the runtime switch (stage 2: juristid.env names juristid_app)"
copy_of juristid_r2 $DB
app_works juristid_r2 juristid_app "$APP_PW" R2-runtime && note R PASS "R2: the app runs as juristid_app (stage 2)" || note R FAIL "R2: app as runtime (R2-runtime-app.log)"
# the operator's first move: the previous juristid.env back (the superuser's password is still the old one)
app_works juristid_r2 $SUPER $SUPERPW R2-envback && note R PASS "R2: the previous juristid.env alone restores service (superuser password unchanged), before any SQL" || note R FAIL "R2: previous env (R2-envback-app.log)"
rb_apply juristid_r2 $SUPERPW R2 && note R PASS "R2: rollback SQL; owners back to $SUPER" || note R FAIL "R2: rollback (R2-rollback.out)"
out=$(as_psql juristid_app "$APP_PW" juristid_r2 -Atc "SELECT count(*) FROM matters_matter" 2>&1) && note R FAIL "R2: runtime still reads after rollback" || note R PASS "R2: runtime holds nothing after rollback"

log "R3: rollback AFTER the superuser password rotation (stage 3)"
copy_of juristid_r3 $DB
su_psql postgres -c "ALTER ROLE $SUPER PASSWORD '$ROT_PW'" >/dev/null 2>&1 && note R INFO "R3: superuser password rotated (cluster-wide)"
if PGPASSWORD=$SUPERPW psql -X -U $SUPER -d juristid_r3 -Atc "SELECT 1" >/dev/null 2>&1; then note R FAIL "R3: the OLD superuser password still logs in"
else note R PASS "R3: the previous juristid.env's password no longer logs in: the old env file is NOT a rollback"; fi
app_works juristid_r3 $SUPER $SUPERPW R3-oldenv && note R FAIL "R3: app started with the previous juristid.env" || note R PASS "R3: app with the previous juristid.env refuses to start (authentication failed)"
app_works juristid_r3 juristid_app "$APP_PW" R3-runtime && note R PASS "R3: service continues as juristid_app meanwhile: no outage from the rotation" || note R FAIL "R3: runtime after rotation (R3-runtime-app.log)"
# the safe path: the rotated password (password manager / juristid-db-init.env; in production psql over
# the db container's local socket, no password at all), rollback SQL, then juristid.env with the ROTATED password
rb_apply juristid_r3 "$ROT_PW" R3 && note R PASS "R3: rollback SQL run as the superuser with the rotated credential" || note R FAIL "R3: rollback (R3-rollback.out)"
app_works juristid_r3 $SUPER "$ROT_PW" R3-after && note R PASS "R3: app as the superuser with the ROTATED password after rollback" || note R FAIL "R3: app after rollback (R3-after-app.log)"
su_psql_rot() { PGPASSWORD=$ROT_PW psql -X -v ON_ERROR_STOP=1 -U $SUPER -d postgres "$@"; }
su_psql_rot -c "ALTER ROLE $SUPER PASSWORD '$SUPERPW'" >/dev/null 2>&1 && note R INFO "R3: superuser password restored for the rest of this job" || note R FAIL "R3: could not restore the job's superuser password"

log "R4: rollback AFTER a forward migration made by the migrator (C), with the code rollback's reverse migration"
copy_of juristid_r4 $DB
note R INFO "R4: matters_entryrevision owner before rollback: $(su_psql juristid_r4 -At -c "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname='matters_entryrevision'")"
rb_apply juristid_r4 $SUPERPW R4 && note R PASS "R4: rollback SQL covers the tables the migrator's forward migration touched" || note R FAIL "R4: rollback (R4-rollback.out)"
DJ_DB=juristid_r4 dj $SUPER $SUPERPW "" migrate matters 0054 --noinput >"$OUT/R4-reverse.log" 2>&1 && note R PASS "R4: the previous release's reverse migration (matters 0054) as the superuser" || note R FAIL "R4: reverse migration (R4-reverse.log)"
DJ_DB=juristid_r4 dj $SUPER $SUPERPW "" migrate --noinput >>"$OUT/R4-reverse.log" 2>&1 && note R PASS "R4: and forward again as the superuser" || note R FAIL "R4: forward again (R4-reverse.log)"
app_works juristid_r4 $SUPER $SUPERPW R4-after && note R PASS "R4: app as the superuser after rollback + reverse migration" || note R FAIL "R4: app (R4-after-app.log)"
for d in juristid_r1 juristid_r2 juristid_r3 juristid_r4; do su_psql postgres -c "DROP DATABASE IF EXISTS $d WITH (FORCE)" >/dev/null 2>&1; done

# =============================================================================
# E2 restore on a cluster in its first-boot role state (after G)
# =============================================================================
# A second cluster (initdb from PGDG debs) needs libnuma and friends the job
# image lacks (first run: «libnuma.so.1: cannot open shared object file»). The
# job's own cluster is reset instead to exactly what the image's first boot
# leaves: the bootstrap superuser `juristid` and no other juristid role, no
# application database. Roles are cluster-wide and a dump carries none, which
# is the part of a fresh restore that can go wrong.
log "E: reset the cluster to its first-boot role state, then restore per RECOVERY.md"
snapshot "$OUT/E-source-catalog.txt" $DB
for d in $(su_psql postgres -At -c "SELECT datname FROM pg_database WHERE datname NOT IN ('postgres','template0','template1','juristid')"); do
  su_psql postgres -c "DROP DATABASE \"$d\" WITH (FORCE)" >/dev/null 2>&1
done
su_psql postgres -c "DROP DATABASE IF EXISTS juristid WITH (FORCE)" >/dev/null 2>&1
for r in juristid_verify juristid_mcp_writer juristid_mcp juristid_app juristid_backup juristid_migrator juristid_owner; do
  su_psql postgres -c "DROP ROLE IF EXISTS $r" >>"$OUT/E-reset.log" 2>&1
done
left=$(su_psql postgres -At -c "SELECT string_agg(rolname, ' ') FROM pg_roles WHERE rolname LIKE 'juristid%'")
note E "$([ "$left" = juristid ] && echo PASS || echo FAIL)" "cluster reset: juristid roles left = '$left' (first-boot state)"
F() { su_psql "$@"; }
frun() { local d=$1; shift; PGPASSWORD=$SUPERPW psql -X -U $SUPER -d "$d" "$@"; }
F postgres -c "CREATE DATABASE juristid" >>"$OUT/E-restore.log" 2>&1   # what the image's initdb does (POSTGRES_DB)
# RECOVERY step: the roles first (cluster-wide; a dump does not carry them).
printf '%s %s\n%s %s\n%s %s\n' juristid_app "$APP_PW" juristid_migrator "$MIG_PW" juristid_backup "$BAK_PW" |
  DJ_DB=juristid dj $SUPER $SUPERPW "" database_roles --print-bootstrap-sql --passwords-stdin >/tmp/fresh-bootstrap.sql 2>>"$OUT/E-restore.log"
F juristid -1 -f /tmp/fresh-bootstrap.sql >>"$OUT/E-restore.log" 2>&1 && note E PASS "fresh: bootstrap roles (no previous owner)" || note E FAIL "fresh bootstrap (E-restore.log)"
rm -f /tmp/fresh-bootstrap.sql
F juristid -c "CREATE ROLE juristid_mcp LOGIN" -c "CREATE ROLE juristid_mcp_writer LOGIN" -c "CREATE ROLE juristid_verify LOGIN" >>"$OUT/E-restore.log" 2>&1
missing=$(F juristid -At -c "SELECT rolname FROM pg_roles" | sort | comm -13 - <(sort -u "$OUT/E-dump-roles.txt") | tr '\n' ' ')
note E "$([ -z "$missing" ] && echo PASS || echo FAIL)" "roles the dump needs that the fresh cluster lacks: '${missing}'"
# what juristid-restore.sh runs: the superuser, one transaction, stop at the first error
PGPASSWORD=$SUPERPW pg_restore -U $SUPER -d juristid --exit-on-error --single-transaction /tmp/backup.dump >>"$OUT/E-restore.log" 2>&1 \
  && note E PASS "pg_restore --single-transaction --exit-on-error as superuser" || note E FAIL "pg_restore (E-restore.log)"
# cluster-level role state is not in a dump: re-assert the MCP roles (RECOVERY)
{ DJ_DB=juristid dj juristid_app "$APP_PW" "" mcp_db_role --print-sql --owner juristid_owner; DJ_DB=juristid dj juristid_app "$APP_PW" "" mcp_writer_db_role --print-sql --owner juristid_owner
  DJ_DB=juristid dj juristid_app "$APP_PW" "" mcp_db_role --print-sql --role juristid_verify --owner juristid_owner; } >/tmp/mcp-fresh.sql 2>>"$OUT/E-restore.log"
F juristid -1 -f /tmp/mcp-fresh.sql >>"$OUT/E-restore.log" 2>&1 && note E PASS "fresh: MCP roles re-asserted" || note E FAIL "fresh: MCP re-assert"
snapshot "$OUT/E-fresh-catalog.txt" juristid frun
diff <(grep -v '^db|' "$OUT/E-source-catalog.txt") <(grep -v '^db|' "$OUT/E-fresh-catalog.txt") >"$OUT/E-catalog-diff.txt" \
  && note E PASS "restore: owners, ACLs, default ACLs, triggers, roles, memberships identical to the source" \
  || note E FAIL "catalogue differs after restore (E-catalog-diff.txt, $(wc -l <"$OUT/E-catalog-diff.txt") lines)"
note E INFO "restored db owner: $(frun juristid -At -c "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname='juristid'")"
# C1: production's `db` runs `postgres -c jit=off` (compose.yml); the job's server defaults to jit=on,
# and pg_restore into an existing database does not carry core/0002's ALTER DATABASE … SET jit = off
# (devtools/db_roles_jit_proof.sh proves it directly). The same server-wide default, as production has it:
su_psql postgres -c "ALTER SYSTEM SET jit = off" -c "SELECT pg_reload_conf()" >/dev/null 2>&1
note E INFO "server default jit as production's -c jit=off: $(su_psql postgres -Atc 'SHOW jit')"
for c in "database_roles --check" "check --database default" "run_search_refresh_worker --once" "production_status" "deployment_readiness"; do
  if DJ_DB=juristid dj juristid_app "$APP_PW" "" $c >"$OUT/E-fresh-$(echo $c | cut -d' ' -f1).log" 2>&1; then note E PASS "restored, as runtime: $c"
  else note E FAIL "restored, as runtime: $c ($(tail -1 "$OUT/E-fresh-$(echo $c | cut -d' ' -f1).log" | cut -c1-150))"; fi
done
DJ_DB=juristid dj juristid_migrator "$MIG_PW" juristid_owner migrate matters 0054 --noinput >"$OUT/E-fresh-migrate.log" 2>&1 &&
DJ_DB=juristid dj juristid_migrator "$MIG_PW" juristid_owner migrate --noinput >>"$OUT/E-fresh-migrate.log" 2>&1 \
  && note E PASS "restored: the migrator can reverse and re-apply a migration" || note E FAIL "restored: migrate as migrator (E-fresh-migrate.log)"
# and from zero: a brand-new install migrated only by the migrator
F postgres -c "CREATE DATABASE juristid_zero OWNER juristid_owner" >>"$OUT/E-restore.log" 2>&1
DJ_DB=juristid_zero dj juristid_migrator "$MIG_PW" juristid_owner migrate --noinput >"$OUT/E-zero-migrate.log" 2>&1 \
  && note E PASS "from zero: every migration (RunSQL triggers, ALTER DATABASE jit, cache table) as migrator" || note E FAIL "from zero as migrator (E-zero-migrate.log: $(grep -m1 -i 'error' "$OUT/E-zero-migrate.log" | cut -c1-150))"
note E INFO "extensions in juristid_zero: $(frun juristid_zero -At -c "SELECT string_agg(extname||'/'||pg_get_userbyid(extowner), ' ') FROM pg_extension")"
note E INFO "SHOW jit as runtime on juristid_zero: $(PGPASSWORD=$APP_PW psql -X -U juristid_app -d juristid_zero -Atc 'SHOW jit' 2>&1)"
log "R5: rollback AFTER recovery onto a newly initialised cluster (the restored juristid, on a copy)"
copy_of juristid_r5 juristid
app_works juristid_r5 juristid_app "$APP_PW" R5-runtime && note R PASS "R5: the recovered database serves as juristid_app" || note R FAIL "R5: runtime on the recovered copy (R5-runtime-app.log)"
rb_apply juristid_r5 $SUPERPW R5 && note R PASS "R5: rollback SQL on the recovered cluster" || note R FAIL "R5: rollback (R5-rollback.out)"
app_works juristid_r5 $SUPER $SUPERPW R5-after && note R PASS "R5: app as the superuser after rollback on the recovered cluster" || note R FAIL "R5: app (R5-after-app.log)"
su_psql postgres -c "DROP DATABASE IF EXISTS juristid_r5 WITH (FORCE)" >/dev/null 2>&1
DB=juristid   # F (the suite) runs on the restored cluster's roles from here

# =============================================================================
# F  the whole suite as the runtime role
# =============================================================================
if [ "${ROLES_SKIP_SUITE:-0}" != 1 ]; then
  # No pytest-xdist in this repository: the CI partition (--shard-count/--shard-index,
  # whole files) run as N processes, each on its own test database.
  # 7 shards at once was OOM-killed at 8 GB (shard 2, 4.12): about 1.1 GB per
  # shard, so as many at a time as the job's memory limit holds with 2.5 GB spare.
  N=${ROLES_SHARDS:-7}
  memmax=$(cat /sys/fs/cgroup/memory.max 2>/dev/null || echo max)
  if [ "$memmax" = max ]; then P=${ROLES_PARALLEL:-3}; else P=$(( (memmax / 1048576 - 2560) / 1300 )); fi
  [ "$P" -lt 1 ] && P=1; [ "$P" -gt "$N" ] && P=$N
  note F INFO "memory limit ${memmax}, shards at a time: $P"
  log "F: $N test databases cloned from one migrated by the migrator"
  su_psql postgres -c "DROP DATABASE IF EXISTS test_juristid_tmpl" -c "CREATE DATABASE test_juristid_tmpl OWNER juristid_owner" >/dev/null
  DJ_DB=test_juristid_tmpl dj juristid_migrator "$MIG_PW" juristid_owner migrate --noinput >"$OUT/F-migrate.log" 2>&1 && note F PASS "test template migrated by the migrator" || note F FAIL "test db migrate"
  DJ_DB=test_juristid_tmpl dj juristid_migrator "$MIG_PW" juristid_owner database_roles --apply-runtime-grants >>"$OUT/F-migrate.log" 2>&1 || note F FAIL "test db grants"
  # CREATE DATABASE … TEMPLATE copies no per-database settings: core.0002's jit=off again
  for i in $(seq 1 $N); do su_psql postgres -c "DROP DATABASE IF EXISTS test_juristid_s$i" -c "CREATE DATABASE test_juristid_s$i TEMPLATE test_juristid_tmpl OWNER juristid_owner" -c "ALTER DATABASE test_juristid_s$i SET jit = off" >/dev/null; done
  # The harness's own allowance (run 3: four teardown errors «too many connections for role
  # juristid_migrator» from 7 shards flushing through the migrator). Not the migrator's limit raised:
  # a test-only login in the migrator's shape (membership of the owner WITH INHERIT FALSE, SET TRUE)
  # with room for every shard, dropped afterwards. Production's migrator keeps CONNECTION LIMIT 4.
  FLUSH_LIMIT=$(( 2 * N + 2 ))
  su_psql postgres -c "DROP ROLE IF EXISTS juristid_test_flush" \
    -c "CREATE ROLE juristid_test_flush LOGIN NOINHERIT CONNECTION LIMIT $FLUSH_LIMIT PASSWORD '$FLUSH_PW'" \
    -c "GRANT juristid_owner TO juristid_test_flush WITH INHERIT FALSE, SET TRUE" >/dev/null 2>&1 \
    && note F PASS "harness flush login juristid_test_flush, CONNECTION LIMIT $FLUSH_LIMIT (test only)" || note F FAIL "harness flush login"
  note F INFO "juristid_migrator CONNECTION LIMIT stays $(su_psql postgres -Atc "SELECT rolconnlimit FROM pg_roles WHERE rolname='juristid_migrator'")"
  log "F: pytest as juristid_app, $N shards, $P at a time"
  for i in $(seq 1 $N); do
    while [ "$(jobs -rp | wc -l)" -ge "$P" ]; do sleep 5; done
    env POSTGRES_HOST=postgres POSTGRES_DB=juristid_s$i POSTGRES_USER=juristid_app POSTGRES_PASSWORD="$APP_PW" \
        JURISTID_ROLE_HARNESS_FLUSH_USER=juristid_test_flush JURISTID_ROLE_HARNESS_FLUSH_PASSWORD="$FLUSH_PW" JURISTID_ROLE_HARNESS_FLUSH_ROLE=juristid_owner \
        uv run --frozen pytest tests -q -p no:cacheprovider --reuse-db --shard-count $N --shard-index $i \
        --junitxml="$OUT/F-junit-runtime-$i.xml" -o junit_family=xunit1 >"$OUT/F-pytest-runtime-$i.log" 2>&1 &
  done
  wait
  for i in $(seq 1 $N); do note F INFO "shard $i as juristid_app: $(tail -1 "$OUT/F-pytest-runtime-$i.log")"; done
  toomany=$(cat "$OUT"/F-pytest-runtime-*.log | grep -c "too many connections for role")
  note F "$([ "$toomany" = 0 ] && echo PASS || echo FAIL)" "«too many connections for role» lines in the suite: $toomany"
  su_psql postgres -c "DROP OWNED BY juristid_test_flush" -c "DROP ROLE juristid_test_flush" >/dev/null 2>&1
  python3 - "$OUT" >"$OUT/F-failed.txt" <<'PY'
import glob, sys, xml.etree.ElementTree as ET
for path in sorted(glob.glob(sys.argv[1] + "/F-junit-runtime-*.xml")):
    for case in ET.parse(path).getroot().iter("testcase"):
        if case.find("failure") is not None or case.find("error") is not None:
            f = case.get("file") or case.get("classname").replace(".", "/") + ".py"
            print(f"{f}::{case.get('name')}")
PY
  nfail=$(wc -l <"$OUT/F-failed.txt")
  note F INFO "failed or errored as runtime: $nfail"
  cat "$OUT"/F-pytest-runtime-*.log | grep -E "permission denied|must be owner|InsufficientPrivilege" | sed -E 's/[0-9a-f]{8,}//g' | sort | uniq -c | sort -rn | head -80 >"$OUT/F-privilege-lines.txt"
  if [ "$nfail" -gt 0 ] && [ "$nfail" -lt 800 ]; then
    files=$(sed 's/::.*//' "$OUT/F-failed.txt" | sort -u)
    log "F: the files with failures again as the superuser ($(echo $files | wc -w) files)"
    env POSTGRES_HOST=postgres POSTGRES_DB=juristid_su POSTGRES_USER=$SUPER POSTGRES_PASSWORD=$SUPERPW \
      uv run --frozen pytest -q -p no:cacheprovider --create-db $files \
      --junitxml="$OUT/F-junit-superuser.xml" -o junit_family=xunit1 >"$OUT/F-pytest-superuser.log" 2>&1
    note F INFO "same files as superuser: $(tail -1 "$OUT/F-pytest-superuser.log")"
    python3 - "$OUT/F-junit-superuser.xml" "$OUT/F-failed.txt" >"$OUT/F-privilege-only.txt" <<'PY'
import sys, xml.etree.ElementTree as ET
bad = set()
for case in ET.parse(sys.argv[1]).getroot().iter("testcase"):
    if case.find("failure") is not None or case.find("error") is not None:
        f = case.get("file") or case.get("classname").replace(".", "/") + ".py"
        bad.add(f"{f}::{case.get('name')}")
for line in open(sys.argv[2]):
    t = line.strip()
    print(("BOTH " if t in bad else "ROLE-ONLY ") + t)
PY
    note F INFO "role-only failures: $(grep -c '^ROLE-ONLY' "$OUT/F-privilege-only.txt"); failing either way: $(grep -c '^BOTH' "$OUT/F-privilege-only.txt")"
  fi
fi
log "done"
cat "$STEPS" | awk -F'\t' '{c[$2]++} END {for (k in c) print k, c[k]}' | tee "$OUT/summary.txt"
exit 0
