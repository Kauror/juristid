#!/usr/bin/env bash
# Disaster-recovery rehearsal, end to end, on SYNTHETIC data with a DISPOSABLE
# restic repository (technical quality review r108, workstream D2).
#
# RUN BY HAND, and tied to one release: the archive, its tree and what the smoke test
# expects are r108's (c4beea3a). No workflow runs it, so a green result says nothing
# about later releases; for one, give it that release's archive, tree and revision
# (DR_SOURCE_ARCHIVE, DR_EXPECTED_TREE, DR_EXPECTED_REVISION) and read app-smoke.py first.
#
# Runs inside a throwaway remote compute job (Linux, PostgreSQL 18 service, no
# Docker, no root). Never on the production host, never with production data:
# the database is migrations + seed_e2e_data, the evidence is what that seed
# writes, the page XML is three invented files, and every credential is made up
# here and dies with the job.
#
# The PRODUCTION scripts are what is rehearsed, taken from the release source
# archive (r108, c4beea3a) unmodified:
#   scripts/deploy/juristid-backup.sh, juristid-verify-backup.sh,
#   juristid-restore.sh, deploy/unraid-main/offhost-backup.sh
# Docker is stood in for by docker-shim.sh (read its header for what that does
# and does not reproduce). restic and rest-server are the official release
# binaries (fetch-tools.sh, checksum-verified).
#
# PHASES (each timed; timings.tsv)
#   0  tools, and the "production" checkout built from the release archive
#   1  a valid backup set: three sets A, B (a Teema deleted), C (new page XML),
#      the release fingerprint beside C
#   2  verify C (levels 1 and 2)
#   3  custodian initialises the repository; offhost-backup.sh pushes A, B, C
#      with the host's push-only credential (append-only endpoint)
#   4  loss: the host's appdata, backups, config, checkout, database and roles
#   5  recovery from escrow only: choose the snapshot, fetch the set and pools
#      (OFFHOST-BACKUP.md §7 steps 2-4), verify, compare with the identity record
#   6  rebuild the application environment from the release archive; prove its
#      tree is exactly c4beea3a
#   7  restore (juristid-restore.sh): roles refused first, then created bare
#   8  configuration from escrow (synthetic juristid.env)
#   9  derived state: derivatives, search projection
#   10 deployment_readiness, recovery_fingerprint --compare, check_evidence_integrity,
#      pages and an evidence download through the test client
#   N  negative tests: each must fail, and loudly
#
# Usage: run.sh   (environment: DR_SOURCE_ARCHIVE, DR_EXPECTED_TREE; see below)

set -euo pipefail

WORK="${DR_WORK:-/work/dr-run}"
OUT="${DR_OUT:-/work/dr-out}"
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ARCHIVE="${DR_SOURCE_ARCHIVE:-/work/dr-input/source-c4beea3a.tar.gz}"
EXPECTED_TREE="${DR_EXPECTED_TREE:-69b078e02b79bff3e5409ba74a51bdeeb5f214eb}"
EXPECTED_REVISION="${DR_EXPECTED_REVISION:-c4beea3a3c2327714eed06e41a4fcb13ee3c1a27}"
PROJECT=juristid-recovery-rehearsal
COMPOSE_REL=deploy/recovery-rehearsal/compose.yml
DB_HOST="${POSTGRES_HOST:-postgres}"

rm -rf "$WORK" "$OUT"
mkdir -p "$WORK" "$OUT"
TIMINGS="$OUT/timings.tsv"
NEGATIVES="$OUT/negatives.tsv"
INPUTS="$OUT/recovery-inputs.txt"
printf 'phase\tseconds\tnote\n' >"$TIMINGS"
printf 'test\texpected\texit\tverdict\tfirst_error_line\n' >"$NEGATIVES"
exec > >(tee -a "$OUT/run.log") 2>&1

PHASE=""
PHASE_START=0
phase() {
  [ -z "$PHASE" ] || end_phase
  PHASE="$1"
  PHASE_START="$(date +%s.%N)"
  echo ""
  echo "==================== phase $PHASE ($(date -u +%H:%M:%S)) ===================="
}
end_phase() {
  local now
  now="$(date +%s.%N)"
  printf '%s\t%s\t%s\n' "$PHASE" "$(python3 -c "print(round($now - $PHASE_START, 1))")" "${1:-}" >>"$TIMINGS"
  PHASE=""
}
sql() { PGPASSWORD=juristid psql -h "$DB_HOST" -U juristid -d "${2:-postgres}" -v ON_ERROR_STOP=1 -Atqc "$1"; }
flip_byte() { python3 - "$1" <<'PY'
import os, sys
p = sys.argv[1]; n = os.path.getsize(p); off = n // 2
with open(p, "r+b") as f:
    f.seek(off); b = f.read(1); f.seek(off); f.write(bytes([b[0] ^ 0x01]))
print(f"flipped one bit at byte {off} of {n} in {os.path.basename(p)}")
PY
}
tree_digest() { (cd "$1" && find . -type f ! -path './offhost-manifests/*' -print0 | sort -z | xargs -0 -r sha256sum | sha256sum | cut -d' ' -f1); }

# expect_fail NAME COMMAND...: the command must exit non-zero. Its output is
# kept; the first line that reads like a refusal is recorded.
expect_fail() {
  local name="$1" rc=0 line
  shift
  "$@" >"$OUT/neg-$name.log" 2>&1 || rc=$?
  line="$(grep -m1 -iE 'refus|error|fatal|wrong|denied|not |no |fail|mismatch|unable|cannot' "$OUT/neg-$name.log" | cut -c1-220 | tr '\t' ' ' || true)"
  if [ "$rc" -ne 0 ]; then
    printf '%s\tfail\t%s\tPASS (failed loudly)\t%s\n' "$name" "$rc" "$line" >>"$NEGATIVES"
  else
    printf '%s\tfail\t0\tDEFECT: succeeded\t%s\n' "$name" "$line" >>"$NEGATIVES"
  fi
  echo "negative $name: exit $rc"
}
# observe NAME COMMAND...: record the exit status without asserting it (a
# behaviour the report discusses rather than a pass/fail).
observe() {
  local name="$1" rc=0 line
  shift
  "$@" >"$OUT/neg-$name.log" 2>&1 || rc=$?
  line="$(head -c 400 "$OUT/neg-$name.log" | tr '\n\t' '  ' | cut -c1-220)"
  printf '%s\tobserve\t%s\tobserved\t%s\n' "$name" "$rc" "$line" >>"$NEGATIVES"
  echo "observe $name: exit $rc"
}

# ---------------------------------------------------------------------------
phase "0-tools"
# ---------------------------------------------------------------------------
eval "$(bash "$HERE/fetch-tools.sh" "$WORK/tools")"
mkdir -p "$WORK/shim"
install -m 755 "$HERE/docker-shim.sh" "$WORK/shim/docker"
export PATH="$WORK/shim:$PATH"
export DR_SHIM_LOG="$OUT/docker-shim-calls.tsv" DR_DB_HOST="$DB_HOST" DR_DB_USER=juristid DR_DB_PASSWORD=juristid
RESTIC_SHA="$(sha256sum "$WORK/tools/bin/restic" | cut -d' ' -f1)"
# The digest-pinned image name the wrapper insists on. Here it names the
# checksum-verified binary the shim runs.
export DR_RESTIC_IMAGE="restic/restic@sha256:$RESTIC_SHA"
export RESTIC_CACHE_DIR="$WORK/restic-cache"
pg_dump --version
restic version
end_phase "restic $(restic version | awk '{print $2}'), $(pg_dump --version)"

# The simulated host. Everything under $HOST is lost in phase 4.
HOST="$WORK/host"
SRC_REPO="$HOST/appdata/repo"
SRC_DATA="$HOST/appdata"
SRC_BACKUP="$HOST/backups/juristid-main"
SRC_CONFIG="$SRC_DATA/config"
# What survives the host: the destination, the escrow (custodians' password
# manager), and the release source (GitHub). Nothing else.
OFFSITE="$WORK/offsite"
ESCROW="$WORK/escrow"
mkdir -p "$SRC_DATA"/{evidence,legacy-source,derivatives} "$SRC_BACKUP" "$OFFSITE" "$ESCROW"
install -d -m 700 "$SRC_CONFIG" "$ESCROW"

phase "0-production-checkout"
mkdir -p "$SRC_REPO"
tar -xzf "$ARCHIVE" -C "$SRC_REPO"
(cd "$SRC_REPO" && uv sync --frozen --quiet)
printf '%s\n' "$EXPECTED_REVISION" >"$SRC_REPO/GIT_SHA"
end_phase "release archive extracted and uv sync --frozen (wheel cache may be warm)"

# The application's configuration. Synthetic values; the escrow copy is what a
# custodian keeps in the Chamber's password manager (OFFHOST-BACKUP.md §3.4).
cat >"$SRC_CONFIG/juristid.env" <<ENV
DJANGO_SECRET_KEY=dr-rehearsal-synthetic-secret-$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n')
DJANGO_DEBUG=0
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
DJANGO_SECURE_SSL_REDIRECT=0
DJANGO_STATIC_MANIFEST=0
DEV_LOGIN_ENABLED=0
REAL_DATA_ALLOWED=0
APPLICATION_ENVIRONMENT=recovery-rehearsal
POSTGRES_DB=dr_src
POSTGRES_USER=juristid
POSTGRES_PASSWORD=juristid
POSTGRES_HOST=$DB_HOST
POSTGRES_PORT=5432
POSTGRES_SSLMODE=disable
ENV
chmod 600 "$SRC_CONFIG/juristid.env"
cp -p "$SRC_CONFIG/juristid.env" "$ESCROW/juristid.env"

on_app() {
  # on_app REPO CONFIG DATA_ROOT -- manage.py arguments
  local repo="$1" config="$2" data="$3"
  shift 3
  (
    set -a
    # shellcheck disable=SC1090
    . "$config"
    set +a
    export EVIDENCE_ROOT="$data/evidence" LEGACY_SOURCE_ROOT="$data/legacy-source" DERIVATIVE_ROOT="$data/derivatives"
    cd "$repo"
    uv run --frozen python manage.py "$@"
  )
}
src_app() { on_app "$SRC_REPO" "$SRC_CONFIG/juristid.env" "$SRC_DATA" "$@"; }
backup() {
  (cd "$SRC_REPO" && scripts/deploy/juristid-backup.sh --project "$PROJECT" --compose-file "$COMPOSE_REL" \
    --db-name dr_src --data-root "$SRC_DATA" --backup-root "$SRC_BACKUP" --minimum-free-mib 64) >&2
  find "$SRC_BACKUP/sets" -mindepth 1 -maxdepth 1 -type d -not -name '*.partial' | sort | tail -n 1
}

# ---------------------------------------------------------------------------
phase "1-produce-backup-sets"
# ---------------------------------------------------------------------------
export DR_APP_ROOT="$SRC_REPO"   # /app/GIT_SHA for the backup's best-effort revision
sql "DROP DATABASE IF EXISTS dr_src" >/dev/null
sql "CREATE DATABASE dr_src OWNER juristid" >/dev/null
# The cluster-level roles production has (docs/adr/0185, 0189), so the dump
# grants to them exactly as production's does.
sql "DO \$\$BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='juristid_mcp') THEN CREATE ROLE juristid_mcp LOGIN; END IF; IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='juristid_mcp_writer') THEN CREATE ROLE juristid_mcp_writer LOGIN; END IF; END\$\$" >/dev/null
src_app migrate --noinput >/dev/null
src_app seed_e2e_data >/dev/null
# seed_e2e_data stores one evidence object; the Teema deleted below takes it.
# Three more synthetic documents on three other Teemad, through the product's
# own door (add_evidence_version), so the restored set carries live evidence
# the download check and the evidence bit flip can use.
src_app shell -c "
from app.documents.services import add_evidence_version, create_document
from app.matters.models import Matter
done = 0
for m in Matter.objects.filter(deleted_at__isnull=True, documents__isnull=True).order_by('-pk')[:3]:
    d = create_document(matter=m, title=f'Sünteetiline dokument {done + 1}.txt')
    add_evidence_version(document=d, content=f'DR rehearsal synthetic evidence {done + 1}\n'.encode() * 40,
                         original_filename=f'synthetic-{done + 1}.txt', mime_type='text/plain')
    done += 1
print(f'{done} synthetic document(s) added')
" >&2
DR_MCP_PASSWORD=synthetic-mcp-role-password src_app mcp_db_role --apply --password-env DR_MCP_PASSWORD ||
  echo "NOTE: mcp_db_role --apply did not run; the role refusal in phase 7 then rests on role ownership only"
# Synthetic page XML in the production layout (<notebook>/<section>/page.onenote.xml).
for n in 1 2 3; do
  d="$SRC_DATA/legacy-source/nb-$n/section-$(printf '%08x' $((n * 7919)))"
  mkdir -p "$d"
  printf '<page id="synthetic-%s">rehearsal page %s</page>\n' "$n" "$n" >"$d/page.onenote.xml"
done
SET_A="$(backup)"
# The release kit's fingerprint for THIS revision is taken before the release,
# i.e. before every set the revision ever has. Stood in for here by one taken
# after set A, before the deletion: the file the c4beea3a wrapper picks
# (fp-before-release-<the set's revision>), which does not describe set C.
install -d -m 700 "$SRC_BACKUP/fingerprints"
FP_NAME="fp-before-release-${EXPECTED_REVISION:0:12}.json"
src_app recovery_fingerprint --out "$SRC_BACKUP/fingerprints/$FP_NAME" >/dev/null
sleep 1
# History in the pool: delete a Teema, so its objects stay in the pool and
# leave the active tree (the shape every production pool has).
src_app shell -c "
from app.documents.models import DocumentVersion
from app.matters.deletion import delete_matter, plan_matter_deletion
for v in DocumentVersion.objects.select_related('document__matter').order_by('pk'):
    m = v.document.matter
    if not plan_matter_deletion(m).refusals:
        delete_matter(matter=m); print('deleted one synthetic Teema'); break
"
SET_B="$(backup)"
sleep 1
mkdir -p "$SRC_DATA/legacy-source/nb-4/section-0000ffff"
printf '<page id="synthetic-4">added after B</page>\n' >"$SRC_DATA/legacy-source/nb-4/section-0000ffff/page.onenote.xml"
SET_C="$(backup)"
# The fingerprint taken AT set C, nothing written between (the kit's
# fp-at-set-<stamp>-release-<next>.json form, used in October 2026).
FP_AT_SET="fp-at-set-$(basename "$SET_C")-release-000000000000.json"
src_app recovery_fingerprint --out "$SRC_BACKUP/fingerprints/$FP_AT_SET" >/dev/null
for s in "$SET_A" "$SET_B" "$SET_C"; do
  echo "$(basename "$s"): $(tr -dc '\000' <"$s/evidence.files0" | wc -c) evidence member(s), $(tr -dc '\000' <"$s/legacy-source.files0" | wc -c) page XML; dump $(stat -c %s "$s/database.dump") bytes"
done
echo "pool: $(find "$SRC_BACKUP/evidence" -type f | wc -l) evidence object(s), $(find "$SRC_BACKUP/legacy-source" -type f | wc -l) page XML"
SRC_COUNTS="$(src_app shell -c "
from app.matters.models import Matter; from app.documents.models import Document, DocumentVersion
print(Matter.objects.count(), Document.objects.count(), DocumentVersion.objects.count())" | tail -n 1)"
echo "source counts (matters documents versions): $SRC_COUNTS"
end_phase "3 sets; set C $(du -sb "$SET_C" | cut -f1) bytes; backup root $(du -sb "$SRC_BACKUP" | cut -f1) bytes"

# ---------------------------------------------------------------------------
phase "2-verify-set"
# ---------------------------------------------------------------------------
(cd "$SRC_REPO" && scripts/deploy/juristid-verify-backup.sh --project "$PROJECT" --compose-file "$COMPOSE_REL" \
  --set "$SET_C" --backup-root "$SRC_BACKUP" --level 2)
end_phase "levels 1 and 2 on set C"

# ---------------------------------------------------------------------------
phase "3-offhost-push"
# ---------------------------------------------------------------------------
# The disposable destination: one repository directory behind two endpoints.
#   :8001  rest-server --append-only, users push (the host) and reader (restore)
#   :8002  rest-server, user admin (forget/prune; never on the host)
# Over plain HTTP on the job's loopback; production would be HTTPS to another site.
mkdir -p "$OFFSITE/data"
htpasswd_line() { python3 -c "import base64,hashlib,sys; print(sys.argv[1]+':{SHA}'+base64.b64encode(hashlib.sha1(sys.argv[2].encode()).digest()).decode())" "$1" "$2"; }
PUSH_PW="push-$(head -c 9 /dev/urandom | od -An -tx1 | tr -d ' \n')"
READ_PW="read-$(head -c 9 /dev/urandom | od -An -tx1 | tr -d ' \n')"
ADMIN_PW="admin-$(head -c 9 /dev/urandom | od -An -tx1 | tr -d ' \n')"
{ htpasswd_line push "$PUSH_PW"; htpasswd_line reader "$READ_PW"; } >"$OFFSITE/htpasswd-append"
htpasswd_line admin "$ADMIN_PW" >"$OFFSITE/htpasswd-admin"
mkdir -p "$OFFSITE/a" "$OFFSITE/b"
cp "$OFFSITE/htpasswd-append" "$OFFSITE/a/.htpasswd"
cp "$OFFSITE/htpasswd-admin" "$OFFSITE/b/.htpasswd"
rest-server --path "$OFFSITE/data" --listen 127.0.0.1:8001 --append-only --htpasswd-file "$OFFSITE/a/.htpasswd" >"$OUT/rest-server-append.log" 2>&1 &
REST_A=$!
rest-server --path "$OFFSITE/data" --listen 127.0.0.1:8002 --htpasswd-file "$OFFSITE/b/.htpasswd" >"$OUT/rest-server-admin.log" 2>&1 &
REST_B=$!
trap 'kill $REST_A $REST_B 2>/dev/null || true' EXIT
for _ in $(seq 1 50); do curl -s -o /dev/null http://127.0.0.1:8001/ && curl -s -o /dev/null http://127.0.0.1:8002/ && break; sleep 0.2; done

REPO_ADMIN="rest:http://admin:$ADMIN_PW@127.0.0.1:8002/juristid/"
REPO_PUSH="rest:http://push:$PUSH_PW@127.0.0.1:8001/juristid/"
REPO_READ="rest:http://reader:$READ_PW@127.0.0.1:8001/juristid/"
# §3.3: a custodian initialises with their own key, adds the second custodian's
# and the host's. Three independent repository keys.
for k in custodian1 custodian2 host; do head -c 24 /dev/urandom | base64 >"$WORK/$k.key"; chmod 600 "$WORK/$k.key"; done
RESTIC_PASSWORD_FILE="$WORK/custodian1.key" restic -r "$REPO_ADMIN" init
RESTIC_PASSWORD_FILE="$WORK/custodian1.key" restic -r "$REPO_ADMIN" key add --new-password-file "$WORK/custodian2.key" --host custodian2
RESTIC_PASSWORD_FILE="$WORK/custodian1.key" restic -r "$REPO_ADMIN" key add --new-password-file "$WORK/host.key" --host prodhost
# Escrow: each custodian's key, the read credential, the admin credential, the
# repository location, the application configuration. Not on the host.
cp -p "$WORK/custodian1.key" "$WORK/custodian2.key" "$ESCROW/"
printf 'RESTIC_REPOSITORY=%s\n' "$REPO_READ" >"$ESCROW/read.env"
printf 'RESTIC_REPOSITORY=%s\n' "$REPO_ADMIN" >"$ESCROW/admin.env"
chmod 600 "$ESCROW"/*
# The host's two secret files (§2), mode 600, in config/offhost.
install -d -m 700 "$SRC_CONFIG/offhost"
printf 'RESTIC_REPOSITORY=%s\n' "$REPO_PUSH" >"$SRC_CONFIG/offhost/restic.env"
cp "$WORK/host.key" "$SRC_CONFIG/offhost/restic-password"
chmod 600 "$SRC_CONFIG/offhost/restic.env" "$SRC_CONFIG/offhost/restic-password"
rm -f "$WORK/custodian1.key" "$WORK/custodian2.key" "$WORK/host.key"

export JURISTID_OFFHOST_ENV_FILE="$SRC_CONFIG/offhost/restic.env"
export JURISTID_OFFHOST_PASSWORD_FILE="$SRC_CONFIG/offhost/restic-password"
export JURISTID_OFFHOST_RESTIC_IMAGE="$DR_RESTIC_IMAGE"
printf 'push\tseconds\trepo_bytes\n' >"$OUT/push-sizes.tsv"
for s in "$SET_A" "$SET_B" "$SET_C"; do
  before="$(tree_digest "$SRC_BACKUP")"
  t0="$(date +%s.%N)"
  (cd "$SRC_REPO" && deploy/unraid-main/offhost-backup.sh --set "$s" --project "$PROJECT" --compose-file "$COMPOSE_REL" --backup-root "$SRC_BACKUP")
  t1="$(date +%s.%N)"
  after="$(tree_digest "$SRC_BACKUP")"
  [ "$before" = "$after" ] || { echo "the uploader changed the backup root (other than offhost-manifests/)"; exit 1; }
  printf '%s\t%s\t%s\n' "$(basename "$s")" "$(python3 -c "print(round($t1-$t0,1))")" "$(du -sb "$OFFSITE/data" | cut -f1)" >>"$OUT/push-sizes.tsv"
done
echo "the backup root is unchanged by three pushes (apart from the identity records)"
cat "$OUT/push-sizes.tsv"
env -i PATH="$PATH" RESTIC_CACHE_DIR="$RESTIC_CACHE_DIR" RESTIC_PASSWORD_FILE="$ESCROW/custodian1.key" RESTIC_REPOSITORY="$REPO_ADMIN" restic snapshots
end_phase "3 pushes through offhost-backup.sh; repository $(du -sb "$OFFSITE/data" | cut -f1) bytes"

# ---------------------------------------------------------------------------
phase "4-loss"
# ---------------------------------------------------------------------------
SRC_BACKUP_PATH="$SRC_BACKUP"   # a string the snapshots carry, nothing more
SET_C_ID="$(basename "$SET_C")"
rm -rf "$HOST"
sql "DROP DATABASE dr_src" >/dev/null
sql "DROP ROLE juristid_mcp" >/dev/null
sql "DROP ROLE juristid_mcp_writer" >/dev/null
rm -rf "$RESTIC_CACHE_DIR" /tmp/juristid-host-lock
test ! -e "$HOST" && echo "host tree gone; database dr_src and both AI roles dropped"
end_phase "appdata, backups, config, checkout, database, roles removed"

# ---------------------------------------------------------------------------
phase "5-fetch-from-offhost"
# ---------------------------------------------------------------------------
NEW="$WORK/replacement-host"
STAGING="$NEW/restore-staging"
mkdir -p "$STAGING"
{
  echo "Inputs used to recover (and nothing else survived phase 4):"
  echo "  escrow/custodian1.key       one custodian's restic repository key"
  echo "  escrow/read.env             RESTIC_REPOSITORY with the read credential"
  echo "  escrow/juristid.env         the application configuration (synthetic)"
  echo "  the release source archive  $(basename "$ARCHIVE"), tree $EXPECTED_TREE (stands in for GitHub)"
  echo "  the restic binary           sha256 $RESTIC_SHA (stands in for the pinned image)"
  echo "  OFFHOST-BACKUP.md §7, RECOVERY.md «Restoring» (in the release source)"
  echo "  knowledge: the host tag juristid-main; that AI roles juristid_mcp and juristid_mcp_writer exist"
  echo "Not used: escrow/custodian2.key (second custodian), escrow/admin.env (never needed to restore)"
} >"$INPUTS"
cat "$INPUTS"
read_restic() { env -i PATH="$PATH" RESTIC_CACHE_DIR="$NEW/restic-cache" RESTIC_PASSWORD_FILE="$ESCROW/custodian1.key" "RESTIC_REPOSITORY=$REPO_READ" restic "$@"; }
# §7 step 2: choose the newest snapshot for the host.
read_restic snapshots --host juristid-main
SNAP="$(read_restic snapshots --host juristid-main --json | python3 -c "
import json,sys; s=sorted(json.load(sys.stdin), key=lambda x: x['time'])[-1]
print(s['short_id'], [t[4:] for t in s['tags'] if t.startswith('set:')][0])")"
SNAP_ID="${SNAP% *}"
SET_ID="${SNAP#* }"
echo "newest snapshot $SNAP_ID, set $SET_ID"
[ "$SET_ID" = "$SET_C_ID" ] || { echo "the newest snapshot is not set C"; exit 1; }
# §7 step 3, exactly its flags, through the same `docker run` shape. The one
# difference: the snapshot path is the host path the shim recorded, where
# production's container would have recorded /data.
docker run --rm --env-file "$ESCROW/read.env" -e RESTIC_PASSWORD_FILE=/run/restic-password \
  -v "$ESCROW/custodian1.key:/run/restic-password:ro" -v "$STAGING:/restore" "$DR_RESTIC_IMAGE" \
  restore "$SNAP_ID:$SRC_BACKUP_PATH" --target /restore \
  --include "/sets/$SET_ID" --include /evidence --include /legacy-source --include /fingerprints --include /offhost-manifests
echo "staged: $(find "$STAGING" -maxdepth 2 | sed "s|$STAGING|.|" | sort | head -20 | tr '\n' ' ')"
test -f "$STAGING/sets/$SET_ID/database.dump" || { echo "§7 step 3 did not stage the set"; exit 1; }
STAGED_SETS="$(find "$STAGING/sets" -mindepth 1 -maxdepth 1 -type d | wc -l)"
echo "sets staged: $STAGED_SETS (expected 1: the include names one set)"
end_phase "snapshot chosen and set C + pools + fingerprints + identity record staged"


# ---------------------------------------------------------------------------
phase "6-rebuild-application-from-source"
# ---------------------------------------------------------------------------
# RECOVERY.md «Order» step 1: a checkout at a known commit. Which commit: the
# identity record's application_revision, checked against the set's manifest.
RECORD="$STAGING/offhost-manifests/$SET_ID.json"
RECORD_REV="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['application_revision'])" "$RECORD")"
SET_REV="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['application_revision'])" "$STAGING/sets/$SET_ID/manifest.json")"
echo "identity record revision $RECORD_REV; set manifest revision $SET_REV"
[ "$RECORD_REV" = "$SET_REV" ] && [ "$SET_REV" = "$EXPECTED_REVISION" ] || { echo "the revisions disagree"; exit 1; }
NEW_REPO="$NEW/appdata/repo"
mkdir -p "$NEW_REPO"
tar -xzf "$ARCHIVE" -C "$NEW_REPO"
# Prove the checkout is exactly that commit's tree.
TREE="$(cd "$NEW_REPO" && git init -q && git add -A && git write-tree)"
rm -rf "$NEW_REPO/.git"
echo "rebuilt checkout tree $TREE (expected $EXPECTED_TREE)"
[ "$TREE" = "$EXPECTED_TREE" ] || { echo "the checkout is not c4beea3a's tree"; exit 1; }
(cd "$NEW_REPO" && uv sync --frozen --quiet)
printf '%s\n' "$SET_REV" >"$NEW_REPO/GIT_SHA"
export DR_APP_ROOT="$NEW_REPO"
end_phase "tree $TREE = c4beea3a; uv sync --frozen (the production image build is not exercised)"

phase "6b-verify-staged-copy"
# §7 step 4, first exactly as written (no --project/--compose-file).
rc=0
(cd "$NEW_REPO" && scripts/deploy/juristid-verify-backup.sh --set "$STAGING/sets/$SET_ID" --level 1) >"$OUT/step4-as-documented.log" 2>&1 || rc=$?
echo "§7 step 4 as documented: exit $rc ($(tail -n 1 "$OUT/step4-as-documented.log" | cut -c1-200))"
printf 'offhost-7.4-as-documented\tsucceed\t%s\t%s\t%s\n' "$rc" "$([ "$rc" = 0 ] && echo PASS || echo 'DOC DEFECT: refused')" "$(grep -m1 -iE 'required|error|die' "$OUT/step4-as-documented.log" | cut -c1-200 || true)" >>"$NEGATIVES"
# Then the form that the script accepts, at level 2 against the staged pools.
(cd "$NEW_REPO" && scripts/deploy/juristid-verify-backup.sh --project "$PROJECT" --compose-file "$COMPOSE_REL" \
  --set "$STAGING/sets/$SET_ID" --backup-root "$STAGING" --level 2)
SUMS="$(sha256sum "$STAGING/sets/$SET_ID/SHA256SUMS" | cut -d' ' -f1)"
RECORDED="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['set_sha256sums_sha256'])" "$RECORD")"
echo "SHA256SUMS $SUMS; identity record $RECORDED"
[ "$SUMS" = "$RECORDED" ] || { echo "the staged set is not the set the identity record names"; exit 1; }
end_phase "levels 1+2 on the staged copy; SHA256SUMS matches the identity record"

# ---------------------------------------------------------------------------
phase "7-restore"
# ---------------------------------------------------------------------------
NEW_DATA="$NEW/appdata"
install -d -m 700 "$NEW_DATA/config"
mkdir -p "$NEW_DATA/evidence" "$NEW_DATA/legacy-source" "$NEW_DATA/derivatives"
sql "CREATE DATABASE dr_new OWNER juristid" >/dev/null
# Production's db service starts with `-c jit=off` (compose.yml); the job's
# shared cluster cannot be restarted, so the same answer is given per database.
# (core 0002's ALTER DATABASE is not in a pg_dump archive: a restored database
# relies on the compose command line, exactly as production does.)
sql "ALTER DATABASE dr_new SET jit = off" >/dev/null
restore() {
  (cd "$NEW_REPO" && scripts/deploy/juristid-restore.sh --project "$PROJECT" --compose-file "$COMPOSE_REL" --db-name "$1" \
    --set "$STAGING/sets/$SET_ID" --backup-root "$STAGING" --data-root "$2")
}
# A fresh cluster lacks the AI roles: the restore must refuse before writing.
expect_fail restore-without-cluster-roles restore dr_new "$NEW_DATA"
test "$(find "$NEW_DATA/evidence" -type f | wc -l)" = 0 || { echo "the refused restore wrote evidence"; exit 1; }
# RECOVERY.md «The steps»: create them bare.
sql "CREATE ROLE juristid_mcp LOGIN" >/dev/null
sql "CREATE ROLE juristid_mcp_writer LOGIN" >/dev/null
restore dr_new "$NEW_DATA"
end_phase "roles refused first (nothing written), created bare, then evidence + page XML + database in one transaction"

# ---------------------------------------------------------------------------
phase "8-configuration"
# ---------------------------------------------------------------------------
cp "$ESCROW/juristid.env" "$NEW_DATA/config/juristid.env"
chmod 600 "$NEW_DATA/config/juristid.env"
sed -i 's/^POSTGRES_DB=.*/POSTGRES_DB=dr_new/' "$NEW_DATA/config/juristid.env"
new_app() { on_app "$NEW_REPO" "$NEW_DATA/config/juristid.env" "$NEW_DATA" "$@"; }
end_phase "juristid.env from escrow, mode 600 (only POSTGRES_DB differs: the job has one cluster)"

# ---------------------------------------------------------------------------
phase "9-derived-state"
# ---------------------------------------------------------------------------
new_app rebuild_document_derivatives --all
new_app rebuild_search_index
end_phase "rebuild_document_derivatives --all; rebuild_search_index"

# ---------------------------------------------------------------------------
phase "10-verify-recovery"
# ---------------------------------------------------------------------------
rc=0
new_app deployment_readiness >"$OUT/deployment-readiness.log" 2>&1 || rc=$?
cat "$OUT/deployment-readiness.log"
echo "deployment_readiness exit $rc (outside a container build; see the log)"
# The fingerprint the identity record names (c4beea3a wrapper: by revision).
RECORD_FP="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['fingerprint_file'])" "$RECORD")"
echo "identity record names fingerprint: ${RECORD_FP:-none}"
if [ -n "$RECORD_FP" ] && [ "$RECORD_FP" != "$FP_AT_SET" ]; then
  observe identity-record-fingerprint-compare new_app recovery_fingerprint --compare "$STAGING/fingerprints/$RECORD_FP"
fi
# The fixed selection (this branch's lib.sh) on the staged fingerprints.
FIXED_FP="$(bash -c '. "$1"; set_fingerprint_name "$2" "$3"' _ "$HERE/../../deploy/lib.sh" "$STAGING" "$SET_ID" || true)"
echo "set_fingerprint_name (fixed) picks: ${FIXED_FP:-none}"
printf 'fixed-selection-picks-fp-at-set\tthat file\t-\t%s\t%s\n' "$([ "$FIXED_FP" = "$FP_AT_SET" ] && echo PASS || echo DEFECT)" "$FIXED_FP" >>"$NEGATIVES"
new_app recovery_fingerprint --compare "$STAGING/fingerprints/$FP_AT_SET" | tee "$OUT/fingerprint-compare.log"
new_app check_evidence_integrity | tee "$OUT/evidence-integrity.log"
NEW_COUNTS="$(new_app shell -c "
from app.matters.models import Matter; from app.documents.models import Document, DocumentVersion
print(Matter.objects.count(), Document.objects.count(), DocumentVersion.objects.count())" | tail -n 1)"
echo "counts before $SRC_COUNTS; after $NEW_COUNTS"
[ "$SRC_COUNTS" = "$NEW_COUNTS" ] || { echo "counts differ"; exit 1; }
# The smoke verdict is held until the end so the negative tests still run.
SMOKE_RC=0
(set -a; . "$NEW_DATA/config/juristid.env"; set +a
 export EVIDENCE_ROOT="$NEW_DATA/evidence" LEGACY_SOURCE_ROOT="$NEW_DATA/legacy-source" DERIVATIVE_ROOT="$NEW_DATA/derivatives"
 cd "$NEW_REPO" && uv run --frozen python "$HERE/app-smoke.py" "$OUT/app-smoke.json") || SMOKE_RC=$?
end_phase "readiness exit $rc; fingerprint matches; integrity clean; counts equal; app smoke exit $SMOKE_RC (pages as expected, download bytes = row digest)"

# ---------------------------------------------------------------------------
phase "N-negative-tests"
# ---------------------------------------------------------------------------
NEG="$WORK/negative"
mkdir -p "$NEG"
admin_restic() { env -i PATH="$PATH" RESTIC_CACHE_DIR="$NEG/cache-admin" RESTIC_PASSWORD_FILE="$ESCROW/custodian1.key" "RESTIC_REPOSITORY=$REPO_ADMIN" restic "$@"; }
push_restic() { env -i PATH="$PATH" RESTIC_CACHE_DIR="$NEG/cache-push" RESTIC_PASSWORD_FILE="$ESCROW/custodian1.key" "RESTIC_REPOSITORY=$REPO_PUSH" restic "$@"; }
SNAPSHOTS_BEFORE="$(admin_restic snapshots --json | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')"

# -- missing credentials
expect_fail offhost-no-destination env -u JURISTID_OFFHOST_ENV_FILE -u JURISTID_OFFHOST_PASSWORD_FILE -u JURISTID_OFFHOST_RESTIC_IMAGE \
  bash "$NEW_REPO/deploy/unraid-main/offhost-backup.sh" --set "$STAGING/sets/$SET_ID" --project "$PROJECT" --compose-file "$NEW_REPO/$COMPOSE_REL"
cp "$ESCROW/read.env" "$NEG/loose.env"; chmod 644 "$NEG/loose.env"; cp "$ESCROW/custodian1.key" "$NEG/k"; chmod 600 "$NEG/k"
expect_fail offhost-secret-mode-644 env JURISTID_OFFHOST_ENV_FILE="$NEG/loose.env" JURISTID_OFFHOST_PASSWORD_FILE="$NEG/k" JURISTID_OFFHOST_RESTIC_IMAGE="$DR_RESTIC_IMAGE" \
  bash "$NEW_REPO/deploy/unraid-main/offhost-backup.sh" --set "$STAGING/sets/$SET_ID" --project "$PROJECT" --compose-file "$NEW_REPO/$COMPOSE_REL"
printf 'RESTIC_REPOSITORY=%s\n' "$NEG/local-repo" >"$NEG/local.env"; chmod 600 "$NEG/local.env"
expect_fail offhost-local-repository env JURISTID_OFFHOST_ENV_FILE="$NEG/local.env" JURISTID_OFFHOST_PASSWORD_FILE="$NEG/k" JURISTID_OFFHOST_RESTIC_IMAGE="$DR_RESTIC_IMAGE" \
  bash "$NEW_REPO/deploy/unraid-main/offhost-backup.sh" --set "$STAGING/sets/$SET_ID" --project "$PROJECT" --compose-file "$NEW_REPO/$COMPOSE_REL"
expect_fail restic-no-repository-key env -i PATH="$PATH" RESTIC_CACHE_DIR="$NEG/c1" "RESTIC_REPOSITORY=$REPO_READ" restic snapshots </dev/null
expect_fail restic-no-http-credential env -i PATH="$PATH" RESTIC_CACHE_DIR="$NEG/c2" RESTIC_PASSWORD_FILE="$ESCROW/custodian1.key" \
  RESTIC_REPOSITORY="rest:http://127.0.0.1:8001/juristid/" restic snapshots

# -- wrong recovery identity
head -c 24 /dev/urandom | base64 >"$NEG/wrong.key"
expect_fail restic-wrong-repository-key env -i PATH="$PATH" RESTIC_CACHE_DIR="$NEG/c3" RESTIC_PASSWORD_FILE="$NEG/wrong.key" "RESTIC_REPOSITORY=$REPO_READ" restic snapshots
expect_fail restic-wrong-http-password env -i PATH="$PATH" RESTIC_CACHE_DIR="$NEG/c4" RESTIC_PASSWORD_FILE="$ESCROW/custodian1.key" \
  RESTIC_REPOSITORY="rest:http://reader:not-the-password@127.0.0.1:8001/juristid/" restic snapshots
expect_fail restic-wrong-repository-path env -i PATH="$PATH" RESTIC_CACHE_DIR="$NEG/c5" RESTIC_PASSWORD_FILE="$ESCROW/custodian1.key" \
  RESTIC_REPOSITORY="rest:http://reader:$READ_PW@127.0.0.1:8001/juristid-other/" restic snapshots
observe restic-snapshots-unknown-set-tag read_restic snapshots --tag set:20991231T000000Z
expect_fail restic-restore-unknown-set-tag read_restic restore latest --tag set:20991231T000000Z --target "$NEG/x"
expect_fail restore-unknown-set-dir bash -c "cd '$NEW_REPO' && scripts/deploy/juristid-restore.sh --project $PROJECT --compose-file $COMPOSE_REL --db-name dr_new --set '$STAGING/sets/20991231T000000Z' --backup-root '$STAGING' --data-root '$NEG/nowhere'"
# A set fetched for the wrong identity record: set B's SHA256SUMS against C's record.
mkdir -p "$NEG/stage-b"
read_restic restore "$(read_restic snapshots --tag "set:$(basename "$SET_B")" --json | python3 -c 'import json,sys; print(json.load(sys.stdin)[-1]["short_id"])'):$SRC_BACKUP_PATH" \
  --target "$NEG/stage-b" --include "/sets/$(basename "$SET_B")" >/dev/null
expect_fail identity-record-wrong-set bash -c "test \"\$(sha256sum '$NEG/stage-b/sets/$(basename "$SET_B")/SHA256SUMS' | cut -d' ' -f1)\" = '$RECORDED' || { echo 'mismatch: the staged set is not the set the identity record names'; exit 1; }"

# -- the push credential cannot destroy
SNAP_A="$(admin_restic snapshots --json | python3 -c 'import json,sys; print(sorted(json.load(sys.stdin), key=lambda s: s["time"])[0]["id"])')"
expect_fail push-cannot-forget push_restic forget "$SNAP_A"
expect_fail push-cannot-prune push_restic forget --keep-last 1 --prune
expect_fail push-cannot-remove-a-key push_restic key remove "$(push_restic key list --json | python3 -c 'import json,sys; print([k["id"] for k in json.load(sys.stdin) if not k["current"]][0])')"
SNAPSHOTS_AFTER="$(admin_restic snapshots --json | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))')"
printf 'push-credential-left-snapshots\tsame\t%s->%s\t%s\t\n' "$SNAPSHOTS_BEFORE" "$SNAPSHOTS_AFTER" "$([ "$SNAPSHOTS_BEFORE" = "$SNAPSHOTS_AFTER" ] && echo PASS || echo DEFECT)" >>"$NEGATIVES"
observe admin-can-list admin_restic snapshots --compact

# -- corrupted backup data: dump
cp -a "$STAGING" "$NEG/staging-dump"
flip_byte "$NEG/staging-dump/sets/$SET_ID/database.dump"
sql "CREATE DATABASE dr_neg_dump OWNER juristid" >/dev/null
mkdir -p "$NEG/data-dump/evidence" "$NEG/data-dump/legacy-source"
expect_fail bitflip-dump-level1 bash -c "cd '$NEW_REPO' && scripts/deploy/juristid-verify-backup.sh --project $PROJECT --compose-file $COMPOSE_REL --set '$NEG/staging-dump/sets/$SET_ID' --backup-root '$NEG/staging-dump' --level 1"
expect_fail bitflip-dump-restore bash -c "cd '$NEW_REPO' && scripts/deploy/juristid-restore.sh --project $PROJECT --compose-file $COMPOSE_REL --db-name dr_neg_dump --set '$NEG/staging-dump/sets/$SET_ID' --backup-root '$NEG/staging-dump' --data-root '$NEG/data-dump'"
printf 'bitflip-dump-restore-wrote-nothing\tnothing\t%s files, %s tables\t%s\t\n' "$(find "$NEG/data-dump" -type f | wc -l)" "$(sql "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'" dr_neg_dump)" \
  "$([ "$(find "$NEG/data-dump" -type f | wc -l)" = 0 ] && echo PASS || echo DEFECT)" >>"$NEGATIVES"

# -- corrupted backup data: one evidence object, same size
cp -a "$STAGING" "$NEG/staging-ev"
VICTIM="$(tr '\0' '\n' <"$STAGING/sets/$SET_ID/evidence.files0" | head -n 1)"
flip_byte "$NEG/staging-ev/evidence/$VICTIM"
observe bitflip-evidence-level2 bash -c "cd '$NEW_REPO' && scripts/deploy/juristid-verify-backup.sh --project $PROJECT --compose-file $COMPOSE_REL --set '$NEG/staging-ev/sets/$SET_ID' --backup-root '$NEG/staging-ev' --level 2"
sql "CREATE DATABASE dr_neg_ev OWNER juristid" >/dev/null
mkdir -p "$NEG/data-ev/evidence" "$NEG/data-ev/legacy-source" "$NEG/data-ev/derivatives"
observe bitflip-evidence-restore bash -c "cd '$NEW_REPO' && scripts/deploy/juristid-restore.sh --project $PROJECT --compose-file $COMPOSE_REL --db-name dr_neg_ev --set '$NEG/staging-ev/sets/$SET_ID' --backup-root '$NEG/staging-ev' --data-root '$NEG/data-ev'"
sed 's/^POSTGRES_DB=.*/POSTGRES_DB=dr_neg_ev/' "$NEW_DATA/config/juristid.env" >"$NEG/neg-ev.env"
expect_fail bitflip-evidence-fingerprint on_app "$NEW_REPO" "$NEG/neg-ev.env" "$NEG/data-ev" recovery_fingerprint --compare "$STAGING/fingerprints/$FP_AT_SET"
observe bitflip-evidence-integrity-structural on_app "$NEW_REPO" "$NEG/neg-ev.env" "$NEG/data-ev" check_evidence_integrity
expect_fail bitflip-evidence-integrity-verify-sha on_app "$NEW_REPO" "$NEG/neg-ev.env" "$NEG/data-ev" check_evidence_integrity --verify-sha

# -- corrupted backup data: a restic pack, and a missing pack (on a copy)
cp -a "$OFFSITE/data/juristid" "$NEG/repo-copy"
PACK="$(find "$NEG/repo-copy/data" -type f -printf '%s %p\n' | sort -n | tail -n 1 | cut -d' ' -f2)"
flip_byte "$PACK"
local_restic() { env -i PATH="$PATH" RESTIC_CACHE_DIR="$NEG/c6" RESTIC_PASSWORD_FILE="$ESCROW/custodian1.key" RESTIC_REPOSITORY="$NEG/repo-copy" restic "$@"; }
observe restic-pack-bitflip-check-structure local_restic check
expect_fail restic-pack-bitflip-check-read-data local_restic check --read-data
expect_fail restic-pack-bitflip-restore local_restic restore latest --target "$NEG/restore-flip"
cp -a "$OFFSITE/data/juristid" "$NEG/repo-copy2"
rm -f "$(find "$NEG/repo-copy2/data" -type f -printf '%s %p\n' | sort -n | tail -n 1 | cut -d' ' -f2)"
local_restic2() { env -i PATH="$PATH" RESTIC_CACHE_DIR="$NEG/c7" RESTIC_PASSWORD_FILE="$ESCROW/custodian1.key" RESTIC_REPOSITORY="$NEG/repo-copy2" restic "$@"; }
expect_fail restic-pack-missing-check local_restic2 check
expect_fail restic-pack-missing-restore local_restic2 restore latest --target "$NEG/restore-missing"
end_phase "see negatives.tsv"

echo ""
echo "==================== summary ===================="
cat "$TIMINGS"
echo ""
cut -f1-4 "$NEGATIVES"
echo ""
echo "docker operations the production scripts asked for (stood in by the shim):"
cut -f2 "$DR_SHIM_LOG" | awk '{print $1, $2, $3}' | sort | uniq -c
if [ "$SMOKE_RC" != 0 ]; then echo "RESULT: the restored application failed its smoke check (app-smoke.json)"; exit 4; fi
if grep -q 'DEFECT' "$NEGATIVES"; then echo "RESULT: at least one negative test did not fail as it must"; exit 3; fi
echo "RESULT: recovery rehearsed end to end; every negative test failed loudly"
