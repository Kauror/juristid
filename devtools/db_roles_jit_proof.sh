#!/usr/bin/env bash
# C1 of the database-role cutover: why a RESTORED database failed deployment
# readiness in the role prototype (proof runs 2 and 3, the one FAIL), tested
# directly. remote compute job; a throwaway PostgreSQL 18, synthetic data only.
#
#   kcompute run --task jit-proof
#
# The claim (DATABASE-ROLE-HARDENING-PLAN.md, proof-run3.md): `core/0002` sets
# `jit = off` with ALTER DATABASE, `pg_dump` does not carry ALTER DATABASE
# settings, so a database restored into an EXISTING database (what
# juristid-restore.sh does) answers `SHOW jit` with the server's default. The
# job's server, like a bare `postgres:18`, defaults to `jit = on`; production's
# compose.yml starts the server with `-c jit=off`. So:
#
#   1  source: migrate, readiness PASSES (the database-level setting)
#   2  restore into an existing database on a server with jit=on: readiness
#      FAILS, and the ONLY failing subcheck is the JIT line (captured verbatim)
#   3  the same restored database once the server default is jit=off
#      (ALTER SYSTEM + reload: the same server-wide default `-c jit=off` sets,
#      and below a database-level setting in precedence like it): readiness PASSES
#   4  the complete role-split restore procedure (fresh role state, bootstrap
#      roles, pg_restore as the superuser, MCP re-assert, runtime grants) on that
#      server: readiness as juristid_app PASSES; and compose.yml's `db` command
#      is the one that supplies jit=off
#
# Every step writes artifacts/jit/<n>-*.txt and a line to artifacts/jit/steps.tsv.
set -uo pipefail

cd /work || exit 1
OUT=/work/artifacts/jit
mkdir -p "$OUT"
STEPS="$OUT/steps.tsv"
: >"$STEPS"
note() { printf '%s\t%s\t%s\n' "$1" "$2" "$3" | tee -a "$STEPS"; }
log() { echo "[$(date -u +%H:%M:%S)] $*" | tee -a "$OUT/run.log"; }

export PGHOST=postgres PGPORT=5432
SUPER=juristid SUPERPW=juristid
APP_PW="app-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
MIG_PW="mig-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
BAK_PW="bak-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')"
su_psql() { PGPASSWORD=$SUPERPW psql -X -v ON_ERROR_STOP=1 -U $SUPER -d "${1:-postgres}" "${@:2}"; }
mkdir -p /tmp/ev /tmp/der /tmp/leg /tmp/pend
export EVIDENCE_ROOT=/tmp/ev DERIVATIVE_ROOT=/tmp/der LEGACY_SOURCE_ROOT=/tmp/leg PENDING_UPLOAD_ROOT=/tmp/pend
dj() { # dj DB USER PW ASSUME -- manage.py args
  local db=$1 user=$2 pw=$3 assume=$4; shift 4
  env POSTGRES_HOST=postgres POSTGRES_DB="$db" POSTGRES_USER="$user" POSTGRES_PASSWORD="$pw" \
    POSTGRES_ASSUME_ROLE="$assume" DJANGO_SETTINGS_MODULE=config.settings \
    uv run --frozen python manage.py "$@"
}
# readiness N DB USER PW: deployment_readiness's verdict and every problem line, verbatim
readiness() {
  local n=$1 db=$2 user=$3 pw=$4 rc
  dj "$db" "$user" "$pw" "" deployment_readiness >"$OUT/$n.txt" 2>&1
  rc=$?
  echo "rc=$rc" >>"$OUT/$n.txt"
  echo "SHOW jit (new session, $user): $(PGPASSWORD=$pw psql -X -U "$user" -d "$db" -Atc 'SHOW jit' 2>&1)" >>"$OUT/$n.txt"
  return $rc
}

log "uv sync"
uv sync --frozen >"$OUT/uv-sync.log" 2>&1 || { note setup FAIL "uv sync"; exit 1; }

# PostgreSQL 18 client tools from PGDG (the job image ships a 16 client), as db_roles_prototype.sh
TOOLS=/tmp/pg18
fetch_pg18() {
  mkdir -p $TOOLS/dl $TOOLS/pg && cd $TOOLS/dl || return 1
  local pgdg=https://apt.postgresql.org/pub/repos/apt
  curl -fsSL --retry 3 -o Packages.gz "$pgdg/dists/noble-pgdg/main/binary-amd64/Packages.gz" || return 1
  python3 -c "import gzip,sys; open('Packages','wb').write(gzip.open(sys.argv[1]).read())" Packages.gz
  for package in postgresql-client-18 libpq5; do
    read -r filename sha < <(awk -v want="$package" '
      /^Package: / { p = $2 } /^Version: / { v = $2 } /^Filename: / { f = $2 } /^SHA256: / { s = $2 }
      /^$/ { if (p == want) print v "\t" f "\t" s; p = v = f = s = "" }' Packages | sort -V | tail -n 1 | cut -f2,3)
    [ -n "${filename:-}" ] || return 1
    local deb; deb="$(basename "$filename")"
    curl -fsSL --retry 3 -o "$deb" "$pgdg/$filename" || return 1
    printf '%s  %s\n' "$sha" "$deb" | sha256sum -c --quiet - || return 1
    if command -v dpkg-deb >/dev/null; then dpkg-deb -x "$deb" $TOOLS/pg
    else mkdir -p "x-$package" && (cd "x-$package" && ar x "../$deb" && tar -xf data.tar.* -C $TOOLS/pg); fi
  done
  cd /work || exit 1
}
if fetch_pg18; then
  export PATH="$TOOLS/pg/usr/lib/postgresql/18/bin:$PATH"
  export LD_LIBRARY_PATH="$TOOLS/pg/usr/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  note setup PASS "PGDG 18 client ($(pg_dump --version))"
else
  cd /work || exit 1; note setup FAIL "could not fetch the PostgreSQL 18 client"; exit 1
fi
su_psql postgres -c "ALTER SYSTEM RESET jit" -c "SELECT pg_reload_conf()" >/dev/null
note setup INFO "server: $(su_psql postgres -Atc 'SELECT version()' | cut -c1-40); server default jit: $(su_psql postgres -Atc 'SHOW jit')"

# -- 1  the source ------------------------------------------------------------------
log "1: source database, migrated"
su_psql postgres -c "DROP DATABASE IF EXISTS jit_src WITH (FORCE)" -c "CREATE DATABASE jit_src" >/dev/null
dj jit_src $SUPER $SUPERPW "" migrate --noinput >"$OUT/1-migrate.log" 2>&1 || note 1 FAIL "migrate (1-migrate.log)"
note 1 INFO "pg_db_role_setting for jit_src: $(su_psql postgres -Atc "SELECT setconfig::text FROM pg_db_role_setting s JOIN pg_database d ON d.oid=s.setdatabase WHERE d.datname='jit_src' AND s.setrole=0")"
readiness 1-readiness-source jit_src $SUPER $SUPERPW &&
  note 1 PASS "source: readiness passes ($(grep '^SHOW jit' "$OUT/1-readiness-source.txt"))" ||
  note 1 FAIL "source: readiness fails ($(grep -m1 -i 'jit\|problem' "$OUT/1-readiness-source.txt"))"

# -- 2  restore into an existing database, server default jit=on ---------------------
log "2: pg_dump, pg_restore into an existing database (as juristid-restore.sh)"
PGPASSWORD=$SUPERPW pg_dump -U $SUPER -d jit_src --format=custom -f /tmp/jit.dump || note 2 FAIL "pg_dump"
pg_restore --list /tmp/jit.dump | grep -i "DATABASE PROPERTIES\|jit" >"$OUT/2-toc-jit.txt" || true
note 2 INFO "jit or DATABASE PROPERTIES entries in the dump's TOC: $(wc -l <"$OUT/2-toc-jit.txt")"
su_psql postgres -c "DROP DATABASE IF EXISTS jit_dst WITH (FORCE)" -c "CREATE DATABASE jit_dst" >/dev/null
PGPASSWORD=$SUPERPW pg_restore -U $SUPER -d jit_dst --exit-on-error --single-transaction /tmp/jit.dump >"$OUT/2-restore.log" 2>&1 &&
  note 2 PASS "pg_restore --single-transaction --exit-on-error" || note 2 FAIL "pg_restore (2-restore.log)"
note 2 INFO "pg_db_role_setting for jit_dst: '$(su_psql postgres -Atc "SELECT setconfig::text FROM pg_db_role_setting s JOIN pg_database d ON d.oid=s.setdatabase WHERE d.datname='jit_dst' AND s.setrole=0")'"
if readiness 2-readiness-restored-jit-on jit_dst $SUPER $SUPERPW; then
  note 2 FAIL "restored onto a jit=on server: readiness PASSED, so jit is not the cause"
else
  grep -vE '^(rc=|SHOW jit)' "$OUT/2-readiness-restored-jit-on.txt" | grep -E '^\s*(-|\*|•|PROBLEM|FAIL|[0-9]+\.)|jit|JIT' >"$OUT/2-failing-subchecks.txt" || true
  others=$(grep -vi 'jit' "$OUT/2-failing-subchecks.txt" | grep -vE '^\s*$' | wc -l)
  note 2 PASS "restored onto a jit=on server: readiness FAILS: $(grep -m1 'JIT' "$OUT/2-readiness-restored-jit-on.txt" | sed 's/^[ *-]*//' | cut -c1-160)"
  note 2 "$([ "$others" = 0 ] && echo PASS || echo FAIL)" "failing subchecks other than JIT: $others (2-failing-subchecks.txt)"
fi

# -- 3  the same database, server default jit=off (what -c jit=off gives) -------------
log "3: server default jit=off (ALTER SYSTEM + reload), the same restored database"
su_psql postgres -c "ALTER SYSTEM SET jit = off" -c "SELECT pg_reload_conf()" >/dev/null
sleep 1
note 3 INFO "server default jit now: $(su_psql postgres -Atc 'SHOW jit') (source: $(su_psql postgres -Atc "SELECT source FROM pg_settings WHERE name='jit'"))"
readiness 3-readiness-restored-jit-off jit_dst $SUPER $SUPERPW &&
  note 3 PASS "restored database, server jit=off: readiness passes (nothing else changed)" ||
  note 3 FAIL "restored database, server jit=off: readiness still fails ($(grep -m1 -i 'problem\|jit' "$OUT/3-readiness-restored-jit-off.txt"))"

# -- 4  the complete role-split restore procedure on the jit=off server ---------------
log "4: role-split restore procedure (DATABASE-ROLE-CUTOVER.md, recovery onto a new cluster)"
# a source in the post-cutover shape: roles split, so the dump grants to them
printf '%s %s\n%s %s\n%s %s\n' juristid_app "$APP_PW" juristid_migrator "$MIG_PW" juristid_backup "$BAK_PW" |
  dj jit_src $SUPER x "" database_roles --print-bootstrap-sql --previous-owner $SUPER --passwords-stdin >/tmp/b.sql 2>"$OUT/4-bootstrap.err"
su_psql jit_src -1 -f /tmp/b.sql >"$OUT/4-bootstrap.out" 2>&1 && note 4 PASS "source cut over (bootstrap SQL)" || note 4 FAIL "bootstrap (4-bootstrap.out)"
dj jit_src juristid_migrator "$MIG_PW" juristid_owner database_roles --apply-runtime-grants >"$OUT/4-grants.log" 2>&1 || note 4 FAIL "grants (4-grants.log)"
PGPASSWORD=$BAK_PW pg_dump -U juristid_backup -d jit_src --format=custom -f /tmp/split.dump 2>"$OUT/4-dump.err" &&
  note 4 PASS "pg_dump as juristid_backup" || note 4 FAIL "pg_dump as backup role"
# a cluster in its first-boot role state: drop every database and role but the superuser
for d in $(su_psql postgres -At -c "SELECT datname FROM pg_database WHERE datname NOT IN ('postgres','template0','template1')"); do
  su_psql postgres -c "DROP DATABASE \"$d\" WITH (FORCE)" >/dev/null 2>&1
done
for r in juristid_app juristid_backup juristid_migrator juristid_owner; do su_psql postgres -c "DROP ROLE IF EXISTS $r" >>"$OUT/4-reset.log" 2>&1; done
note 4 INFO "first-boot state: roles '$(su_psql postgres -Atc "SELECT string_agg(rolname,' ') FROM pg_roles WHERE rolname LIKE 'juristid%'")'"
su_psql postgres -c "CREATE DATABASE juristid" >/dev/null
printf '%s %s\n%s %s\n%s %s\n' juristid_app "$APP_PW" juristid_migrator "$MIG_PW" juristid_backup "$BAK_PW" |
  dj juristid $SUPER $SUPERPW "" database_roles --print-bootstrap-sql --passwords-stdin >/tmp/f.sql 2>>"$OUT/4-restore.log"
su_psql juristid -1 -f /tmp/f.sql >>"$OUT/4-restore.log" 2>&1 && note 4 PASS "fresh: roles bootstrapped before the restore" || note 4 FAIL "fresh bootstrap (4-restore.log)"
rm -f /tmp/b.sql /tmp/f.sql
PGPASSWORD=$SUPERPW pg_restore -U $SUPER -d juristid --exit-on-error --single-transaction /tmp/split.dump >>"$OUT/4-restore.log" 2>&1 &&
  note 4 PASS "pg_restore as the superuser, one transaction" || note 4 FAIL "pg_restore (4-restore.log)"
dj juristid juristid_migrator "$MIG_PW" juristid_owner database_roles --apply-runtime-grants >>"$OUT/4-restore.log" 2>&1 &&
  note 4 PASS "runtime grants re-asserted as the migrator" || note 4 FAIL "grants after restore"
note 4 INFO "pg_db_role_setting for the restored juristid: '$(su_psql postgres -Atc "SELECT setconfig::text FROM pg_db_role_setting s JOIN pg_database d ON d.oid=s.setdatabase WHERE d.datname='juristid' AND s.setrole=0")'"
readiness 4-readiness-procedure juristid juristid_app "$APP_PW" &&
  note 4 PASS "restored by the procedure, as juristid_app, server jit=off: readiness passes" ||
  note 4 FAIL "procedure: readiness fails ($(grep -m1 -i 'problem\|jit' "$OUT/4-readiness-procedure.txt"))"
dj juristid juristid_app "$APP_PW" "" database_roles --check >"$OUT/4-check.txt" 2>&1 &&
  note 4 PASS "restored: database_roles --check as juristid_app" || note 4 FAIL "restored: database_roles --check"
cmd=$(python3 -c "import yaml;print(yaml.safe_load(open('deploy/unraid-main/compose.yml'))['services']['db']['command'])" 2>/dev/null ||
  uv run --frozen python -c "import yaml;print(yaml.safe_load(open('deploy/unraid-main/compose.yml'))['services']['db']['command'])")
note 4 "$([ "$cmd" = "['postgres', '-c', 'jit=off']" ] && echo PASS || echo FAIL)" "production compose.yml db command: $cmd"

su_psql postgres -c "ALTER SYSTEM RESET jit" -c "SELECT pg_reload_conf()" >/dev/null
log "done"
awk -F'\t' '{c[$2]++} END {for (k in c) print k, c[k]}' "$STEPS" | tee "$OUT/summary.txt"
exit 0
