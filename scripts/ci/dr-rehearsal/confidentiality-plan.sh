#!/usr/bin/env bash
# Rehearse the owner's backup-confidentiality tightening (deploy/unraid-main/
# RECOVERY.md «Backup confidentiality», «Tightening what already exists») on a
# SYNTHETIC tree shaped like production's, then prove what still works.
#
# SYNTHETIC REHEARSAL TOOLING (technical quality review r108, D2). Runs in a
# throwaway KOCORP Compute job: no root, one uid, no Docker. So:
#   * the chmod commands of steps 1, 3, 4 and the rollback run VERBATIM on a
#     real filesystem, and the kernel's answers are the job uid's;
#   * who-can-read-what for root, the application (uid/gid 10001, on the host
#     and inside the Lovable container that bind-mounts one set at
#     /backup-set), an operator account and «other» is computed by
#     posix-access.py from the resulting real modes and the ownership
#     production has (root for sets, 10001 for pool objects) — a model of
#     POSIX DAC, not the kernel, because the job cannot chown;
#   * the backup, verify (level 2) and restore that must keep working after
#     the change run for real (production scripts, docker-shim.sh), with
#     JURISTID_BACKUP_REQUIRE_PRIVATE=1.
#
# Usage: confidentiality-plan.sh   (expects run.sh's tools in $DR_WORK/tools,
#        or fetches them)

set -euo pipefail

HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
WORK="${DR_WORK:-/work/dr-conf}"
OUT="${DR_OUT:-/work/dr-out}/confidentiality"
ARCHIVE="${DR_SOURCE_ARCHIVE:-/work/dr-input/source-c4beea3a.tar.gz}"
PROJECT=juristid-recovery-rehearsal
COMPOSE_REL=deploy/recovery-rehearsal/compose.yml
DB_HOST="${POSTGRES_HOST:-postgres}"
rm -rf "$WORK" "$OUT"
mkdir -p "$WORK" "$OUT"
exec > >(tee -a "$OUT/run.log") 2>&1

if [ -x "${DR_TOOLS:-}/bin/restic" ]; then TOOLS="$DR_TOOLS"; else TOOLS="$WORK/tools"; fi
eval "$(bash "$HERE/fetch-tools.sh" "$TOOLS" 2>/dev/null)"
mkdir -p "$WORK/shim"
install -m 755 "$HERE/docker-shim.sh" "$WORK/shim/docker"
export PATH="$WORK/shim:$PATH" DR_SHIM_LOG="$OUT/docker-shim-calls.tsv"
export DR_DB_HOST="$DB_HOST" DR_DB_USER=juristid DR_DB_PASSWORD=juristid DR_RESTIC_IMAGE=unused
sql() { PGPASSWORD=juristid psql -h "$DB_HOST" -U juristid -d "${2:-postgres}" -v ON_ERROR_STOP=1 -Atqc "$1"; }

REPO="$WORK/repo"
mkdir -p "$REPO"
tar -xzf "$ARCHIVE" -C "$REPO"
(cd "$REPO" && uv sync --frozen --quiet)
echo c4beea3a3c2327714eed06e41a4fcb13ee3c1a27 >"$REPO/GIT_SHA"
export DR_APP_ROOT="$REPO"

DATA="$WORK/appdata"
B="$WORK/backups/juristid-main"
L="$WORK/backup-logs"
mkdir -p "$DATA"/{evidence,legacy-source,derivatives} "$B" "$L"
cat >"$WORK/app.env" <<ENV
DJANGO_SECRET_KEY=conf-rehearsal-synthetic
DJANGO_ALLOWED_HOSTS=localhost
DJANGO_SECURE_SSL_REDIRECT=0
REAL_DATA_ALLOWED=0
POSTGRES_DB=conf_src
POSTGRES_USER=juristid
POSTGRES_PASSWORD=juristid
POSTGRES_HOST=$DB_HOST
POSTGRES_SSLMODE=disable
ENV
app() { (set -a; . "$WORK/app.env"; set +a; export EVIDENCE_ROOT="$DATA/evidence" LEGACY_SOURCE_ROOT="$DATA/legacy-source" DERIVATIVE_ROOT="$DATA/derivatives"; cd "$REPO" && uv run --frozen python manage.py "$@"); }
backup() { (cd "$REPO" && umask "${1:-022}" && scripts/deploy/juristid-backup.sh --project "$PROJECT" --compose-file "$COMPOSE_REL" --db-name conf_src --data-root "$DATA" --backup-root "$B" --minimum-free-mib 64) >"$OUT/backup-$2.log" 2>&1; }

sql "DROP DATABASE IF EXISTS conf_src" >/dev/null
sql "CREATE DATABASE conf_src OWNER juristid" >/dev/null
sql "DO \$\$BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='juristid_mcp') THEN CREATE ROLE juristid_mcp LOGIN; END IF; IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='juristid_mcp_writer') THEN CREATE ROLE juristid_mcp_writer LOGIN; END IF; END\$\$" >/dev/null
app migrate --noinput >/dev/null
app seed_e2e_data >/dev/null
mkdir -p "$DATA/legacy-source/nb/sec"; echo '<page id="c"/>' >"$DATA/legacy-source/nb/sec/page.onenote.xml"

# -- production's mode mix, recreated (read on the host 4.12.2026): sets taken
# by the r95 script (0755/0644), sets by r96+ (0700/0600), Lovable sets
# (0750/0640 group app), pool 0644 files in 0755 dirs, a share of 0777 pool
# directories, fingerprints 0644, operator-reports 0700.
backup 022 old1; sleep 1; backup 022 old2; sleep 1
for s in "$B"/sets/*/; do chmod 0755 "$s"; chmod 0644 "$s"*; done
find "$B/evidence" "$B/legacy-source" -type d -exec chmod 0755 {} +
find "$B/evidence" "$B/legacy-source" -type f -exec chmod 0644 {} +
find "$B/evidence" -mindepth 2 -type d | head -n 5 | xargs -r chmod 0777
chmod 0755 "$B" "$B/sets" "$B/evidence" "$B/legacy-source"
backup 022 new1   # r96+ script: private whatever the umask
NEWEST="$(find "$B/sets" -mindepth 1 -maxdepth 1 -type d | sort | tail -n 1)"
. "$REPO/scripts/deploy/lib.sh"
share_set_proof "$NEWEST" "$(id -g)" || echo "share_set_proof: chgrp to the job's own group only (no 10001 here)"
install -d -m 0755 "$B/fingerprints"; echo '{}' >"$B/fingerprints/fp-before-release-x.json"; chmod 0644 "$B/fingerprints/fp-before-release-x.json"
install -d -m 0700 "$B/operator-reports"
grep -h 'CONFIDENTIALITY WARNING' "$OUT/backup-new1.log" | sed 's/^/before: /' || true

# -- the owner's plan, steps 1, 3, 4, verbatim except the paths ------------
T=$(date -u +%Y%m%dT%H%M%SZ); umask 077
find "$B" -printf '%m\t%p\0' >"$L/confidentiality-modes-$T.nul"
count_open() {
  for c in "$B/sets -mindepth 1 -maxdepth 1 -type d" "$B/sets -mindepth 2 -maxdepth 2 -type f" \
           "$B/evidence $B/legacy-source -type d" "$B/evidence $B/legacy-source -type f"; do
    # shellcheck disable=SC2086
    echo "$c: $(find $c -perm /077 | wc -l) open, $(find $c -perm /007 | wc -l) world"; done
}
count_open | sed "s|$B|B|g" | tee "$OUT/before-counts.txt"
python3 "$HERE/posix-access.py" "$B" "$NEWEST" >"$OUT/access-before.txt"
t0=$(date +%s.%N)
chmod 0700 "$B" "$B/sets" "$B/evidence" "$B/legacy-source"
step() { label=$1 mode=$2; shift 2
  find "$@" -perm /077 -print0 | nice -n 19 xargs -0 -r -n 2000 \
    sh -c 'chmod "$0" -- "$@" && echo "$(date -u +%T) '"$label"' +$#"' "$mode" | tee -a "$L/confidentiality-run-$T.log"; }
step setdirs  0700 "$B/sets" -mindepth 1 -maxdepth 1 -type d
step setfiles 0600 "$B/sets" -mindepth 2 -maxdepth 2 -type f
step pooldirs 0700 "$B/evidence" "$B/legacy-source" -type d
step pooldirs 0700 "$B/evidence" "$B/legacy-source" -type d   # idempotent: must print nothing new
step poolfiles 0600 "$B/evidence" "$B/legacy-source" -type f
step fpdirs   0700 "$B/fingerprints" -type d
step fpfiles  0600 "$B/fingerprints" -type f
t1=$(date +%s.%N)
echo "tightening took $(python3 -c "print(round($t1-$t0,2))") s for $(find "$B" | wc -l) entries"
count_open | sed "s|$B|B|g" | tee "$OUT/after-counts.txt"
remaining="$(find "$B" -perm /077 | wc -l)"
echo "find \$B -perm /077: $remaining"
[ "$remaining" = 0 ] || { echo "DEFECT: entries still open after the plan"; find "$B" -perm /077 | sed "s|$B|B|" | head; exit 1; }
python3 "$HERE/posix-access.py" "$B" "$NEWEST" >"$OUT/access-after-tightening.txt"
cat "$OUT/access-after-tightening.txt"

# -- what must still work ---------------------------------------------------
# 1. the nightly backup, with the refusal armed
export JURISTID_BACKUP_REQUIRE_PRIVATE=1
sleep 1
backup 022 after-tightening
! grep -q 'CONFIDENTIALITY WARNING' "$OUT/backup-after-tightening.log" || { echo "DEFECT: warning after tightening"; exit 1; }
AFTER="$(find "$B/sets" -mindepth 1 -maxdepth 1 -type d | sort | tail -n 1)"
echo "backup with JURISTID_BACKUP_REQUIRE_PRIVATE=1: $(basename "$AFTER"), set dir $(stat -c %a "$AFTER"), files $(stat -c %a "$AFTER"/* | sort -u | tr '\n' ' ')"
new_open="$(find "$B" -perm /077 | wc -l)"
echo "entries open after the next backup: $new_open"
# 2. the Lovable proof share on the new set
share_set_proof "$AFTER" "$(id -g)" && echo "share_set_proof on the new set: ok ($(stat -c %a "$AFTER") $(stat -c %a "$AFTER/VERIFIED-L2" "$AFTER/SHA256SUMS" "$AFTER/database.dump" | tr '\n' ' '))"
python3 "$HERE/posix-access.py" "$B" "$AFTER" >"$OUT/access-after-next-backup-and-proof.txt"
cat "$OUT/access-after-next-backup-and-proof.txt"
# 3. level 2 on the newest and on an old, tightened set
OLDEST="$(find "$B/sets" -mindepth 1 -maxdepth 1 -type d | sort | head -n 1)"
for s in "$AFTER" "$OLDEST"; do
  (cd "$REPO" && scripts/deploy/juristid-verify-backup.sh --project "$PROJECT" --compose-file "$COMPOSE_REL" --set "$s" --backup-root "$B" --level 2) >"$OUT/verify-$(basename "$s").log" 2>&1
  echo "level 2 on $(basename "$s"): ok"
done
# 4. a restore of the old tightened set into a scratch root
sql "CREATE DATABASE conf_restored OWNER juristid" >/dev/null
mkdir -p "$WORK/scratch/evidence" "$WORK/scratch/legacy-source"
(cd "$REPO" && scripts/deploy/juristid-restore.sh --project "$PROJECT" --compose-file "$COMPOSE_REL" --db-name conf_restored --set "$OLDEST" --backup-root "$B" --data-root "$WORK/scratch") >"$OUT/restore-old.log" 2>&1
echo "restore of $(basename "$OLDEST") after tightening: ok; restored object modes: $(find "$WORK/scratch" -type f -printf '%m\n' | sort | uniq -c | tr '\n' ' ')"

# -- rollback, verbatim -----------------------------------------------------
while IFS=$'\t' read -r -d '' mode path; do chmod "$mode" -- "$path"; done <"$L/confidentiality-modes-$T.nul"
mismatch=0
while IFS=$'\t' read -r -d '' mode path; do
  [ "$(stat -c %a -- "$path")" = "$mode" ] || { mismatch=$((mismatch + 1)); }
done <"$L/confidentiality-modes-$T.nul"
echo "rollback: $mismatch entries differ from the recorded modes (expected 0)"
[ "$mismatch" = 0 ] || exit 1
echo "RESULT: plan applied, every open entry closed, backup (REQUIRE_PRIVATE=1) + level 2 + restore + proof share work, rollback exact"
