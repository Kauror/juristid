#!/usr/bin/env bash
# devtools/update_e2e.sh — the updater end to end (docs/adr/0273, 0274): the real Docker, the real compose file, a real
# PostgreSQL, real signed releases, the host files installed as deploy/linux-server/UPDATES.md says.
#
#   sudo DISPOSABLE_HOST=1 bash devtools/update_e2e.sh OUT_DIR good|failures|power|new-docker
#
#   good      one update with a migration and a data step through the real systemd service, its return, a refused one
#   failures  each step fails once: what is running afterwards, and which data
#   new-docker  the image store a fresh Docker 29 has, which names images differently
#   power     the power goes in each phase: Docker, every container and the updater are killed at once
#
# For a machine that is thrown away afterwards (.github/workflows/update-e2e.yml) and never a server: it writes to
# /opt/juristid, /srv/juristid and /etc/juristid and kills Docker. Made-up data only (seed_dev_data); the signing key and
# every password are made here and never printed. Writes OUT_DIR/steps.tsv and the logs; exit 1 if any step is a FAIL.
set -uo pipefail
[ "${DISPOSABLE_HOST:-}" = 1 ] && [ "$(id -u)" = 0 ] || { echo "only as root on a machine that is thrown away" >&2; exit 64; }
[ -z "$(docker ps -aq --filter label=com.docker.compose.project=juristid-main)" ] || { echo "there is a Juristid here" >&2; exit 64; }
OUT="$(mkdir -p "${1:?OUT_DIR}" && cd "$1" && pwd)"
GROUP="${2:?good, failures, power or new-docker}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
W=/var/tmp/juristid-update-e2e
DATA=/srv/juristid BACKUPS=/srv/juristid-backup HOST=/opt/juristid ETC=/etc/juristid
CFG=$DATA/config STATE=$DATA/update
umask 077
rm -rf "$W"; mkdir -p "$W/keys" "$W/images" "$W/releases"
STEPS="$OUT/steps.tsv"; : >"$STEPS"

note() { printf '%s\t%s\t%s\n' "$1" "$2" "$3" | tee -a "$STEPS"; }
die() { note setup FAIL "$1"; exit 1; }
SCENARIO=setup
check() { # check TEXT COMMAND… — PASS when it succeeds
  local text="$1"; shift
  if "$@" >>"$OUT/checks.log" 2>&1; then note "$SCENARIO" PASS "$text"; return; fi
  note "$SCENARIO" FAIL "$text"
  { echo "=== $text"; docker ps -a; for c in $(docker ps -aq); do docker inspect -f '=== {{.Name}} {{json .State}}' "$c"; docker logs --timestamps --tail 60 "$c"; done
  } >>"$OUT/failed-$SCENARIO.log" 2>&1
}

# -- the host, installed as the guide says ------------------------------------------------------------------------------

umask 022
mkdir -p "$HOST" "$ETC" "$BACKUPS" "$DATA"
cp -r scripts deploy "$HOST/"
chown -R root:root "$HOST"; chmod -R go-w "$HOST"; chmod 700 "$BACKUPS" "$ETC"
install -d -o 10001 -g 10001 -m 750 "$DATA/evidence" "$DATA/derivatives" "$DATA/legacy-source"
install -d -m 755 "$DATA/postgres"; install -d -m 700 "$CFG"
umask 077
pw() { openssl rand -base64 33 | tr -d '/+=\n' | cut -c1-40; }
SUPER_PW="$(pw)" APP_PW="$(pw)" MIG_PW="$(pw)" BAK_PW="$(pw)"
sed -e '/^#/d' -e '/^$/d' deploy/unraid-main/.env.example | sed \
  -e "s|^JURISTID_SHARED_GATE_PASSWORD=.*|JURISTID_SHARED_GATE_PASSWORD=$(pw)$(pw)|" \
  -e "s|^LOCAL_AUTH_MFA_ENCRYPTION_KEY=.*|LOCAL_AUTH_MFA_ENCRYPTION_KEY=$(openssl rand -base64 48 | tr -d '\n')|" \
  -e "s|^DJANGO_SECRET_KEY=.*|DJANGO_SECRET_KEY=$(pw)$(pw)|" \
  -e "s|replace-me.example.com|juristid.example.test|g" \
  -e "s|^APPLICATION_ENVIRONMENT=.*|APPLICATION_ENVIRONMENT=update-e2e|" \
  -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$SUPER_PW|" >"$CFG/juristid.env"
printf 'JURISTID_DB_BOOTSTRAP_PASSWORD=%s\n' "$SUPER_PW" >"$CFG/juristid-db-init.env"
printf '%s\n' POSTGRES_USER=juristid_migrator "POSTGRES_PASSWORD=$MIG_PW" POSTGRES_ASSUME_ROLE=juristid_owner >"$CFG/juristid-migrate.env"
for f in juristid-mcp juristid-mcp-tunnel juristid-mcp-writer; do echo UNUSED=1 >"$CFG/$f.env"; done
printf '%s\n' "JURISTID_SOURCE_ROOT=$W/source" "JURISTID_EXPORT_ROOT=$W/eksport" "JURISTID_MCP_ENV_FILE=$CFG/juristid-mcp.env" \
  "JURISTID_MCP_TUNNEL_ENV_FILE=$CFG/juristid-mcp-tunnel.env" "JURISTID_MCP_WRITER_ENV_FILE=$CFG/juristid-mcp-writer.env" >"$CFG/compose.env"
mkdir -p "$W/source" "$W/eksport"

for k in release publish; do
  ssh-keygen -q -t ed25519 -N '' -C rehearsal -f "$W/keys/$k"
  printf 'juristid-%s-live namespaces="juristid-%s-live" %s\n' "$k" "$k" "$(cat "$W/keys/$k.pub")" >>"$ETC/release-signers"
done
printf '#!/bin/sh\necho "$*" >>%s/messages\n' "$W" >"$W/notify"; chmod 755 "$W/notify"
sed -e "s|^UPDATE_REPOSITORY=.*|UPDATE_REPOSITORY=example/rehearsal|" -e "s|^UPDATE_NIGHT_FROM=.*|UPDATE_NIGHT_FROM=00:00|" \
  -e "s|^UPDATE_NIGHT_UNTIL=.*|UPDATE_NIGHT_UNTIL=23:59|" -e "s|^UPDATE_NOTIFY=.*|UPDATE_NOTIFY=$W/notify|" \
  -e "s|^UPDATE_MINIMUM_FREE_GIB=.*|UPDATE_MINIMUM_FREE_GIB=1|" -e "s|^UPDATE_COMPOSE_ENV_FILE=.*|UPDATE_COMPOSE_ENV_FILE=$CFG/compose.env|" \
  deploy/linux-server/juristid-update.env.example >"$ETC/update.env"

export JURISTID_DATA_ROOT="$DATA" JURISTID_ENV_FILE="$CFG/juristid.env" JURISTID_MIGRATE_ENV_FILE="$CFG/juristid-migrate.env"
export COMPOSE_ENV_FILES="$CFG/compose.env"
COMPOSE_FILE=$HOST/deploy/unraid-main/compose.yml
C() { docker compose -p juristid-main -f "$COMPOSE_FILE" "$@"; }
SQ() { docker exec -i juristid-main-db psql -X -At -v ON_ERROR_STOP=1 -U juristid -d "${2:-juristid}" -c "$1" </dev/null; }
SERVICES="web worker intake-reader intake-parser"

# -- the versions ----------------------------------------------------------------------------------------------------------

echo "--- images"
rev() { printf 'update rehearsal %s' "$1" | sha1sum | cut -d' ' -f1; }
tag() { rev "$1" | cut -c1-12; }
if ! docker image inspect juristid-e2e-base >/dev/null 2>&1; then
  docker build -q -t juristid-e2e-base --build-arg GIT_SHA="$(rev old)" . >"$OUT/build.log" 2>&1 || die "docker build (build.log)"
fi
LEAF="$(find app/core/migrations -maxdepth 1 -name '[0-9][0-9][0-9][0-9]_*.py' -printf '%f\n' | sort | tail -n 1 | sed 's/\.py$//')"
migration() { # migration FILE AFTER OPERATIONS
  printf 'from django.db import migrations, models\n\n\nclass Migration(migrations.Migration):\n    dependencies = [("core", "%s")]\n    operations = [%s]\n' "$2" "$3" >"$1"
}
version() { # version NAME: an image from the files in images/NAME, laid over /app
  mkdir -p "$W/images/$1/app"
  rev "$1" | tr -d '\n' >"$W/images/$1/app/GIT_SHA"
  chmod -R go+rX "$W/images"
  printf 'FROM juristid-e2e-base\nCOPY app/ /app/\n' >"$W/images/$1/Dockerfile"
  docker build -q -t "juristid-main-web:$(tag "$1")" "$W/images/$1" >>"$OUT/build.log" 2>&1 || die "image $1"
}
A_TABLE='migrations.CreateModel(name="E2eProbe", fields=[("id", models.BigAutoField(primary_key=True, serialize=False))])'
new_files() { mkdir -p "$W/images/$1/app/app/core/migrations" "$W/images/$1/app/app/core/management/commands" "$W/images/$1/app/scripts"; }
add_table() { migration "$W/images/$1/app/app/core/migrations/9998_e2e_table.py" "$LEAF" "$A_TABLE"; }
command() { # command VERSION NAME BODY
  printf 'from pathlib import Path\n\nfrom django.conf import settings\nfrom django.core.management.base import BaseCommand\n\n\nclass Command(BaseCommand):\n    def handle(self, *args, **options):\n        root = Path(settings.EVIDENCE_ROOT)\n        %s\n' \
    "$3" >"$W/images/$1/app/app/core/management/commands/$2.py"
}
broken_start() { printf 'echo "this version does not come up" >&2\nexit 1\n' >"$W/images/$1/app/scripts/serve-after-checks.sh"; }

version old
new_files plain; version plain
new_files table; add_table table; command table data_step_e2e_add_file '(root / "e2e-added.txt").write_text("added")'; version table
new_files badmigration; add_table badmigration
migration "$W/images/badmigration/app/app/core/migrations/9999_e2e_fails.py" 9998_e2e_table 'migrations.RunSQL("SELECT 1/0")'; version badmigration
new_files slow; add_table slow
migration "$W/images/slow/app/app/core/migrations/9999_e2e_slow.py" 9998_e2e_table 'migrations.RunSQL("SELECT pg_sleep(20)")'; version slow
new_files badtrial; add_table badtrial; mkdir -p "$W/images/badtrial/app/config"
printf 'raise RuntimeError("this version has no server")\n' >"$W/images/badtrial/app/config/wsgi.py"; version badtrial
new_files badstart; add_table badstart; broken_start badstart; version badstart
new_files badfiles; command badfiles data_step_e2e_delete_file 'next(p for p in sorted(root.rglob("*")) if p.is_file()).unlink()'; version badfiles
note setup PASS "the images"

SEQUENCE=0
declare -A RELEASE=()
# release NAME IMAGE [KEY=VALUE…] : a signed release that follows `old`, through the real builder.
release() {
  local name="$1" image="$2" id dir archive short steps="" previous="" rebuild=NO migrations="" follows=old pair
  shift 2
  for pair in "$@"; do local "${pair%%=*}=${pair#*=}"; done
  SEQUENCE=$((SEQUENCE + 1)); dir="$W/releases/$name"; short="$(tag "$image")"; archive="juristid-main-web-$short.tar.gz"
  mkdir -p "$dir"
  id="$(docker image inspect -f '{{.Id}}' "juristid-main-web:$short")"
  [ -f "$W/images/$archive" ] || docker save "juristid-main-web:$short" | gzip -1 >"$W/images/$archive"
  ln "$W/images/$archive" "$dir/$archive"
  printf '%s\n' "revision: $(rev "$image")" "image_id: $id" "scanned_image_id: $id" "runtime_checked_image_id: $id" "archive_image_id: $id" \
    "image_tag: juristid-main-web:$short" "archive: $archive" "archive_sha256: $(sha256sum <"$dir/$archive" | cut -d' ' -f1)" \
    "archive_bytes: $(stat -c %s "$dir/$archive")" "runtime_check: PASS" "image_scan: PASS" "image_scan_fixable_high_critical: 0" \
    "search_rebuild_required: $rebuild" >"$dir/manifest.txt"
  tr ' ' '\n' <<<"$migrations" >"$dir/migrations"
  printf 'version = "r%s"\n[data_steps]\nr%s = %s\n' "$SEQUENCE" "$SEQUENCE" "${steps:-[]}" >"$dir/release.toml"
  python3 scripts/ci/release_json.py build --manifest "$dir/manifest.txt" --out "$dir/release.json" --key-class live \
    --notes docs/release-notes/uuendused.toml --notes-before docs/release-notes/uuendused.toml \
    --sequence "$SEQUENCE" --said "$dir/release.toml" --follows "$(rev "$follows")" --migrations "$dir/migrations" \
    --host-version "$(cat scripts/deploy/HOST_VERSION)" ${previous:+--previous-works-on-schema} || die "release $name"
  sign "$dir"
  RELEASE[$name]=$SEQUENCE
}
sign() { # sign DIR: as GitHub signs a release, and as the test server publishes it
  rm -f "$1"/*.sig
  ssh-keygen -q -Y sign -f "$W/keys/release" -n juristid-release-live "$1/release.json" 2>/dev/null || die "sign $1"
  jq -n --sort-keys --indent 2 --arg sha "$(sha256sum <"$1/release.json" | cut -d' ' -f1)" --argjson sequence "$(jq .sequence "$1/release.json")" \
    --arg at "$(date -u +%FT%TZ)" '{format: 1, key_class: "live", published_at: $at, release_sha256: $sha, sequence: $sequence, urgent: false}' >"$1/publication.json"
  ssh-keygen -q -Y sign -f "$W/keys/publish" -n juristid-publish-live "$1/publication.json" 2>/dev/null || die "publish $1"
}
TABLE=core.9998_e2e_table

# -- the old version, with data, and a copy of all of it ----------------------------------------------------------------------

healthy() { # healthy CONTAINER SECONDS
  local i
  for ((i = 0; i < $2; i++)); do
    [ "$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$1" 2>/dev/null)" != healthy ] || return 0
    sleep 1
  done
  return 1
}
echo "--- the old version"
JURISTID_IMAGE_TAG="$(tag old)"; export JURISTID_IMAGE_TAG
COMPOSE_ENV_FILES="$CFG/compose.env,$CFG/juristid-db-init.env" C up -d db >"$OUT/start.log" 2>&1
healthy juristid-main-db 120 || die "db did not start (start.log)"
C up -d --no-build db >>"$OUT/start.log" 2>&1; healthy juristid-main-db 120
run() { C run --rm --no-deps -T "$@" </dev/null; }
run web python manage.py migrate --no-input >"$OUT/migrate.log" 2>&1 || die "migrate (migrate.log)"
run -e REAL_DATA_ALLOWED=0 -e DJANGO_DEBUG=1 web python manage.py seed_dev_data >"$OUT/seed.log" 2>&1 || die "seed (seed.log)"
digest="$(run web python manage.py reference_data plan --json 2>>"$OUT/seed.log" | jq -r .plan_sha256)"
run web python manage.py reference_data apply --expect-plan-sha256 "$digest" >>"$OUT/seed.log" 2>&1 || die "reference data (seed.log)"
echo "a page" >"$DATA/legacy-source/page.xml"; chown 10001:10001 "$DATA/legacy-source/page.xml"
[ -n "$(find "$DATA/evidence" -type f)" ] || die "the made-up data has no stored file"
# The split roles, as production has them (deploy/unraid-main/DATABASE-ROLE-CUTOVER.md).
ROLESQL=$HOST/scripts/deploy/juristid-role-sql.sh
printf '%s\n' "juristid_app $APP_PW" "juristid_migrator $MIG_PW" "juristid_backup $BAK_PW" >"$W/roles"
"$ROLESQL" generate "$W/bootstrap.sql" -- docker compose -p juristid-main -f "$COMPOSE_FILE" run --rm --no-deps -T web python manage.py \
  database_roles --print-bootstrap-sql --previous-owner juristid --passwords-stdin <"$W/roles" >"$OUT/roles.log" 2>&1 &&
  "$ROLESQL" apply "$W/bootstrap.sql" >>"$OUT/roles.log" 2>&1 &&
  run migrate python manage.py database_roles --apply-runtime-grants >>"$OUT/roles.log" 2>&1 || die "the roles (roles.log)"
sed -i -e "s|^POSTGRES_USER=.*|POSTGRES_USER=juristid_app|" -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$APP_PW|" "$CFG/juristid.env"
echo JURISTID_DB_ROLE_ENFORCE=1 >>"$CFG/juristid.env"
# shellcheck disable=SC2086
start_old() { C up -d --no-build --no-deps $SERVICES >>"$OUT/start.log" 2>&1 && healthy juristid-main-web 300; }
start_old || { docker logs juristid-main-web >"$OUT/web.log" 2>&1; die "the old version did not start (web.log)"; }
run web python manage.py rebuild_search_index >>"$OUT/start.log" 2>&1
run web python manage.py deployment_readiness --quiet >"$OUT/readiness.log" 2>&1 || die "the old version is not ready itself (readiness.log)"
install -d -m 700 "$STATE"
printf 'SEQUENCE=0\nREVISION=%s\n' "$(docker exec juristid-main-web cat /app/GIT_SHA)" >"$STATE/installed"
C down >/dev/null 2>&1
cp -a "$DATA" "$W/data-as-it-was"
note setup PASS "the old version has served its data, with split roles"

rows() { echo "(SELECT count(*) || ':' || coalesce(md5(string_agg(md5(t::text), ',' ORDER BY t.id)), '-') FROM $1 t)"; }
data_now() { # every column of every Teema, document, stored version, entry and entry text
  SQ "SELECT $(rows matters_matter) || '|' || $(rows documents_document) || '|' || $(rows documents_documentversion) || '|' ||
    $(rows matters_entry) || '|' || $(rows matters_entryrevision)"
}
migrated() { SQ "SELECT count(*) FROM django_migrations WHERE app = 'core' AND name LIKE '999%'"; }
begin() { # begin SCENARIO: the old version and its data again, no update has ever run
  SCENARIO="$1"
  echo "--- $1 ($(date -u +%T))"
  systemctl stop juristid-update.timer juristid-update.service >/dev/null 2>&1
  C --profile ops down --remove-orphans >/dev/null 2>&1
  rm -rf "$DATA" "$BACKUPS"; cp -a "$W/data-as-it-was" "$DATA"; install -d -m 700 "$BACKUPS"
  : >"$W/messages"
  C up -d --no-build db >>"$OUT/start.log" 2>&1
  healthy juristid-main-db 120 && start_old || note "$1" FAIL "the old version did not start before the update"
  BEFORE="$(data_now)"
  # Nobody has edited an entry yet, so there is no earlier text (the last table).
  [[ "$BEFORE" =~ ^([1-9][^|]*\|){4} ]] || note "$1" FAIL "there are made-up Teemad, documents, stored versions and entries to compare"
}
UPDATER=$HOST/scripts/deploy/juristid-update.sh
export JURISTID_UPDATE_WATCH_SECONDS=20 JURISTID_UPDATE_LOOK_SECONDS=2 JURISTID_UPDATE_START_SECONDS=120
update() { # update RELEASE EXPECTED_STATUS
  bash "$UPDATER" --config "$ETC/update.env" --release-dir "$W/releases/$1" >"$OUT/$SCENARIO.log" 2>&1
  local rc=$?
  check "the updater ends with $2 (it was $rc: $(grep -E '^(RESULT|REFUSED|WAITS)' "$OUT/$SCENARIO.log" | tail -n 1))" test "$rc" = "$2"
}
result() { jq -r .result "$STATE/status.json"; }
runs() { # runs VERSION: everything that ran before, on it, and it answers
  # A minute, because after a power cut a service that came up before its database ends and is started again by Docker.
  local service image bad waited=0
  while :; do
    bad=""
    for service in $SERVICES; do
      image="$(docker inspect -f '{{.State.Status}} {{.Config.Image}}' "juristid-main-$service")"
      [ "$image" = "running juristid-main-web:$(tag "$1")" ] || bad="$bad $service: $image;"
    done
    [ -n "$bad" ] || break
    echo "after $waited s:$bad"
    [ "$waited" -lt 60 ] || return 1
    sleep 3; waited=$((waited + 3))
  done
  docker exec juristid-main-web python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=20)"
}
closed() { [ -z "$(docker ps -q --filter label=com.docker.compose.project=juristid-main --filter name=juristid-main-web)" ]; }
nothing_left() { # no journal, no lock of ours, no one-off container
  [ ! -e "$STATE/journal" ] && [ -z "$(docker ps -aq --filter name=juristid-main-update-step)" ] &&
    ! grep -rqs "owner=update" /tmp/juristid-host-lock /tmp/juristid-host.lock 2>/dev/null
}
old_data() { [ "$(data_now)" = "$BEFORE" ] && [ "$(migrated)" = 0 ]; }
roles_right() { docker exec juristid-main-web python manage.py database_roles --check </dev/null; }
writes() { docker exec juristid-main-web python manage.py shell -c "from app.matters.models import Entry
from app.matters.entry_services import edit_entry
edit_entry(entry=Entry.objects.order_by('pk').first(), body='<p>pärast</p>')" </dev/null; }
is_back() { # the old version, its data as before, and people can work
  check "the previous version runs" runs old
  check "its data is what it was" old_data
  check "the database's roles are right and it can be written to" bash -c "$(declare -f roles_right writes); roles_right && writes"
  check "the status says it went back" test "$(result)" = went-back
  check "nothing is left behind" nothing_left
}

# -- the app's side of an update -------------------------------------------------------------------------------------------

not() { ! "$@"; }
in_app() { docker exec juristid-main-web python manage.py shell -c "from django.contrib.auth import get_user_model
from app.version_update import reports, requests
user = get_user_model().objects.first()
$1" </dev/null >>"$OUT/checks.log" 2>&1; }
# press SEQUENCE: an administrator asks for the version the page shows, now.
press() { in_app "offer = reports.latest().offer
assert requests.ask(actor=user, sequence=$1, fingerprint=offer.fingerprint, when='NOW')"; }
offers() { [ "$(SQ "SELECT content->'offer'->>'sequence' || ' ' || (content->'offer'->>'fingerprint') FROM version_update_updaterreport")" = "$1 $2" ]; }
asked_state() { SQ "SELECT state FROM version_update_updaterequest ORDER BY requested_at DESC LIMIT 1"; }
unguarded() { # as the bootstrap superuser; no process of ours can
  SQ "SET CONSTRAINTS ALL IMMEDIATE; ALTER TABLE version_update_updaterequest DISABLE TRIGGER USER; $1; ALTER TABLE version_update_updaterequest ENABLE TRIGGER USER" >>"$OUT/checks.log" 2>&1
}
its_time() { unguarded "UPDATE version_update_updaterequest SET not_before = now() - interval '1 minute' WHERE state = 'PENDING'"; }
# forge SEQUENCE: what a broken-into app might write.
forge() {
  unguarded "INSERT INTO version_update_updaterequest (id, created_at, updated_at, requested_by_id, requested_at, sequence, fingerprint,
    version, \"when\", not_before, not_after, state, reason) SELECT gen_random_uuid(), now(), now(), id, now(), $1, repeat('a', 64), 'r$1',
    'NOW', now() - interval '1 minute', now() + interval '1 hour', 'PENDING', '' FROM accounts_user LIMIT 1"
}

# -- publishing, on a test server (docs/adr/0280) ----------------------------------------------------------------------------

WORD="kuus sõna mis on ainult proovi jaoks"
published() { SQ "SELECT state || ' ' || reason || ' ' || (sealed = '') FROM version_update_publication ORDER BY requested_at DESC LIMIT 1"; }
publish_tick() { PATH="$W/publish-bin:$PATH" bash "$HOST/scripts/deploy/juristid-publish.sh" --config "$ETC/update.env" >>"$OUT/publish.log" 2>&1; }
# ask_to_publish PASSPHRASE: what the page does.
ask_to_publish() { in_app "from app.version_update import publishing
offer = publishing.latest().offer
assert publishing.publish(actor=user, sequence=offer.sequence, fingerprint=offer.fingerprint, urgent=False, passphrase='$1')"; }
publishing() { # publishing RELEASE: the same server as a test server, that installs RELEASE and publishes it
  local dir="$W/releases/$1" test="$W/releases/$1-test" n="${RELEASE[$1]}" web="$W/web" live=$W/published
  begin publishing
  cp "$ETC/update.env" "$W/update.env"; cp "$ETC/release-signers" "$W/release-signers"
  sed -i '/^JURISTID_INSTANCE_ROLE=/d' "$CFG/juristid.env"; echo JURISTID_INSTANCE_ROLE=test >>"$CFG/juristid.env"
  start_old || note "$SCENARIO" FAIL "the old version did not start as a test server"

  # Two documents of one version, as sign-release.yml makes them.
  mkdir -p "$test" "$web" "$W/publish-bin" "$live"
  ssh-keygen -q -t ed25519 -N '' -C rehearsal -f "$W/keys/test"
  ssh-keygen -q -t ed25519 -N "$WORD" -C rehearsal -f "$ETC/publish-key"
  printf '%s namespaces="%s" %s\n' juristid-release-test juristid-release-test "$(cat "$W/keys/test.pub")" \
    juristid-publish-live juristid-publish-live "$(cat "$ETC/publish-key.pub")" >>"$ETC/release-signers"
  jq --sort-keys --ascii-output --indent 2 '.key_class = "test"' "$dir/release.json" >"$test/release.json"
  ssh-keygen -q -Y sign -f "$W/keys/test" -n juristid-release-test "$test/release.json" 2>/dev/null
  ln "$dir/"*.tar.gz "$test/"
  cp "$test/release.json" "$test/release.json.sig" "$web/"
  cp "$dir/release.json" "$web/live-release.json"; cp "$dir/release.json.sig" "$web/live-release.json.sig"
  openssl genpkey -quiet -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$ETC/sealing-key.pem"
  printf 'github_pat_%s\n' "$(pw)" >"$ETC/github-token"
  sed -i -e "s|^UPDATE_KEY_CLASS=.*|UPDATE_KEY_CLASS=test|" -e "s|^UPDATE_PUBLISH_KEY_FILE=.*|UPDATE_PUBLISH_KEY_FILE=$ETC/publish-key|" \
    -e "s|^UPDATE_PUBLISH_SEALING_KEY_FILE=.*|UPDATE_PUBLISH_SEALING_KEY_FILE=$ETC/sealing-key.pem|" \
    -e "s|^UPDATE_PUBLISH_TOKEN_FILE=.*|UPDATE_PUBLISH_TOKEN_FILE=$ETC/github-token|" "$ETC/update.env"
  cat >"$W/publish-bin/curl" <<CURL
#!/usr/bin/env bash
while [ "\$#" -gt 1 ]; do case "\$1" in --output) out="\$2" ;; --data-binary) body="\${2#@}" ;; esac; shift; done
case "\$1" in
  */dispatches) cp "\$body" "$W/dispatched.json" ;;
  */releases/tags/live-$n) if [ -e "$W/is-live" ]; then cp "$W/is-live" "\$out"; printf 200; else echo '{}' >"\$out"; printf 404; fi ;;
  */releases/download/test-$n/*) cp "$web/\${1##*/}" "\$out" ;;
  */releases/download/live-$n/release.json*) cp "$web/live-\${1##*/}" "\$out" ;;
  *) exit 22 ;;
esac
CURL
  chmod 755 "$W/publish-bin/curl"

  update "$1-test" 0
  check "the new version runs" runs table
  echo '[]' >"$STATE/releases.json"; date +%s >"$STATE/last-contact"
  publish_tick
  check "the app is told that it may be published" test "$(SQ "SELECT content->'offer'->>'sequence' FROM version_update_publishingoffer")" = "$n"

  check "a request can be made" ask_to_publish "a wrong one"
  check "and its passphrase stands there sealed" test "$(published)" = "WAITING  false"
  publish_tick
  check "a wrong passphrase signs nothing and is named" test "$(published)" = "FAILED PASSPHRASE true"
  check "GitHub was not asked" test ! -e "$W/dispatched.json"

  check "it can be typed again" ask_to_publish "$WORD"
  publish_tick
  check "the server signed it and asked GitHub" test -s "$W/dispatched.json"
  check "the sealed passphrase is gone" test "$(published)" = "TAKEN  true"
  check "nothing of it is left in memory" bash -c "! ls -d /run/juristid-publish.* 2>/dev/null"
  # What publish-release.yml does with it, and then a live server.
  jq -j .inputs.publication "$W/dispatched.json" >"$live/publication.json"
  jq -j .inputs.signature "$W/dispatched.json" >"$live/publication.json.sig"
  check "a live server takes it, with both signatures" bash "$HOST/scripts/deploy/juristid-verify-release.sh" --release "$web/live-release.json" \
    --signature "$web/live-release.json.sig" --signers "$ETC/release-signers" --key-class live --installed-sequence 0 \
    --running-revision "$(rev old)" --host-version "$(cat scripts/deploy/HOST_VERSION)" --publication "$live/publication.json" \
    --publication-signature "$live/publication.json.sig" --archive "$(ls "$dir/"*.tar.gz)"
  echo "{\"draft\": false, \"published_at\": \"$(date -u +%FT%TZ)\"}" >"$W/is-live"
  publish_tick
  check "the app shows it as published" test "$(published)" = "DONE  true"

  # One service on another image than the one that was installed: nothing may be published.
  JURISTID_IMAGE_TAG="$(tag old)" C up -d --no-build --no-deps worker >>"$OUT/start.log" 2>&1
  rm -f "$STATE/publish/looked"; publish_tick
  check "with one service on another version nothing is offered" test "$(SQ "SELECT jsonb_typeof(content->'offer') FROM version_update_publishingoffer")" = null
  check "what is published can be taken back all the same" in_app "from app.version_update import publishing
item = publishing.latest().published
assert publishing.withdraw(actor=user, sequence=item.sequence, fingerprint=item.fingerprint)"
  publish_tick
  check "the server asked GitHub to take it back" test "$(jq -r '.inputs | .action + " " + .sequence' "$W/dispatched.json")" = "withdraw $n"
  rm -f "$W/is-live"; publish_tick
  check "the app hears that it is taken back" test "$(published)" = "DONE  true"
  cp "$W/update.env" "$ETC/update.env"; cp "$W/release-signers" "$ETC/release-signers"
}

# -- good -------------------------------------------------------------------------------------------------------------------

good() {
  local dir="$W/releases/table"
  release refused table migrations="$TABLE core.9999_not_there" previous=1
  release table table migrations=$TABLE previous=1 rebuild=YES
  release steps table migrations=$TABLE steps='[["data_step_e2e_add_file"]]'

  begin refused-plan
  update refused 1
  check "other migrations than the signed ones: nothing was touched" bash -c "$(declare -f runs tag rev); SERVICES='$SERVICES'; runs old"
  check "no backup was made" test ! -e "$BACKUPS/sets"
  sed -i "s|^UPDATE_MINIMUM_FREE_GIB=.*|UPDATE_MINIMUM_FREE_GIB=99999|" "$ETC/update.env"
  SCENARIO=no-space; update table 1
  sed -i "s|^UPDATE_MINIMUM_FREE_GIB=.*|UPDATE_MINIMUM_FREE_GIB=1|" "$ETC/update.env"
  check "nothing was touched" runs old

  # The real unit, as IT installs it. Only GitHub is made up: a curl that serves the release folder.
  begin service
  mkdir -p "$W/bin" /etc/systemd/system/juristid-update.service.d
  cat >"$W/bin/curl" <<CURL
#!/usr/bin/env bash
while [ "\$#" -gt 1 ]; do [ "\$1" != --output ] || out="\$2"; shift; done
case "\$1" in
  *api.github.com*) echo '[{"draft":false,"tag_name":"live-${RELEASE[table]}"},{"draft":false,"tag_name":"unrelated"}]' >"\$out" ;;
  *"/live-${RELEASE[table]}/"*) cp "$dir/\${1##*/}" "\$out" ;;
  *) exit 22 ;;
esac
CURL
  chmod 755 "$W/bin/curl"
  cp deploy/linux-server/juristid-update.service deploy/linux-server/juristid-update.timer /etc/systemd/system/
  printf '[Service]\nEnvironment=PATH=%s:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\nEnvironment=JURISTID_UPDATE_WATCH_SECONDS=20 JURISTID_UPDATE_LOOK_SECONDS=2\n' \
    "$W/bin" >/etc/systemd/system/juristid-update.service.d/rehearsal.conf
  systemctl daemon-reload
  check "the unit files are sound" systemd-analyze verify /etc/systemd/system/juristid-update.service /etc/systemd/system/juristid-update.timer
  systemctl start juristid-update.service; local rc=$?
  check "without a press nothing is installed (status $rc)" runs old
  check "the app offers it, with its changes and its fingerprint" offers "${RELEASE[table]}" "$(sha256sum <"$dir/release.json" | cut -d' ' -f1)"
  check "the app takes no request for another version" not press "$((RELEASE[table] + 1))"
  check "a request can be made" press "${RELEASE[table]}"
  check "and changed by nobody" not SQ "UPDATE version_update_updaterequest SET sequence = 99"
  check "or deleted" not SQ "DELETE FROM version_update_updaterequest"
  in_app "assert requests.cancel(requests.open_request(), actor=user)"
  check "it can be cancelled" test "$(asked_state)" = CANCELLED
  forge 99; systemctl start juristid-update.service
  check "a request the app could never have made is refused" test "$(asked_state)" = NOT_STARTED
  check "and nothing was touched" runs old
  press "${RELEASE[table]}"
  systemctl start juristid-update.service
  check "before its time it does not start" test "$(asked_state)" = PENDING
  its_time
  systemctl start juristid-update.service; rc=$?
  journalctl -u juristid-update.service --no-pager >"$OUT/service.log" 2>&1
  check "after the press the service installed it (status $rc)" test "$rc" = 0
  check "the app knows that it is installed" test "$(asked_state)" = INSTALLED
  check "the new version runs" runs table
  check "the data is there, with the new table" bash -c "[ '$(data_now)' = '$BEFORE' ] && [ '$(migrated)' = 1 ]"
  check "the database's roles are right and it can be written to" bash -c "$(declare -f roles_right writes); roles_right && writes"
  check "the status says installed" test "$(result)" = installed
  check "nothing is left behind" nothing_left
  check "two messages were sent: it can be installed, it is installed" test "$(wc -l <"$W/messages")" = 2
  check "the backup verified" grep -rqi "level" "$STATE"/attempts/*/verify.txt
  systemctl start juristid-update.service
  check "the next run finds nothing to do" test "$(wc -l <"$STATE/history.log")" = 1

  # The way back a person approved: the old image on the new database.
  SCENARIO="return"
  mkdir -p "$W/releases/old0"; cp "$dir/release.json" "$W/releases/return-of.json"
  release old0 old follows=plain
  SEQUENCE=$((SEQUENCE + 1)); mkdir -p "$W/releases/return"
  python3 scripts/ci/release_json.py return --of "$W/releases/return-of.json" --previous "$W/releases/old0/release.json" \
    --out "$W/releases/return/release.json" --sequence "$SEQUENCE" || die "the return release"
  sign "$W/releases/return"; ln "$W/releases/old0/"*.tar.gz "$W/releases/return/"
  local written; written="$(data_now)"
  update return 0
  check "the previous version runs" runs old
  check "nothing anybody wrote is lost" test "$(data_now)" = "$written"
  # The next ordinary release signs the migration that the database has kept.
  SCENARIO=after-return
  release next table migrations=$TABLE previous=1
  update next 0
  check "the next version runs" runs table
  check "nothing anybody wrote is lost" test "$(data_now)" = "$written"

  # On a live server with no test server before it, GitHub's signature is the only one (docs/adr/0287).
  begin one-signature-and-a-data-step
  rm "$W/releases/steps/"publication.json*
  update steps 1
  check "without a second signature nothing was touched" runs old
  echo UPDATE_SIGNATURES=1 >>"$ETC/update.env"
  update steps 0
  sed -i /^UPDATE_SIGNATURES=/d "$ETC/update.env"
  check "the release's own checks opened its pages" grep -q "^release checks: [1-9][0-9]* pages open" "$OUT/$SCENARIO.log"
  check "the new version runs" runs table
  check "the data step added its file" test -f "$DATA/evidence/e2e-added.txt"

  publishing table
}

# -- failures ------------------------------------------------------------------------------------------------------------------

failures() {
  release badmigration badmigration migrations="$TABLE core.9999_e2e_fails" previous=1
  release badtrial badtrial migrations=$TABLE previous=1
  release badstart badstart migrations=$TABLE previous=1 rebuild=YES
  release unproven badstart migrations=$TABLE
  release repair table migrations=$TABLE previous=1
  release badfiles badfiles steps='[["data_step_e2e_delete_file"]]'
  release table table migrations=$TABLE previous=1

  begin backup-fails
  # A folder that an earlier backup had files from and is empty now: the backup calls that a missing mount and stops.
  install -d -m 700 "$BACKUPS/legacy-source"
  cp -p "$DATA/legacy-source/page.xml" "$BACKUPS/legacy-source/page.xml"
  mv "$DATA/legacy-source/page.xml" "$W/page.xml"
  update table 4
  is_back

  begin migration-fails
  # Somebody holds the database open, the export asks to start and the monitor looks, all while the site is closed.
  docker exec -d juristid-main-db psql -U juristid -d juristid -c "SELECT pg_sleep(3000)"
  ( until [ -e "$STATE/journal" ] && closed; do sleep 0.2; done
    bash "$HOST/scripts/deploy/juristid-export.sh" --requested --compose-file "$COMPOSE_FILE" --data-root "$DATA" --backup-root "$BACKUPS" \
      >"$OUT/export-beside.log" 2>&1; echo "status $?" >>"$OUT/export-beside.log"
    docker ps -a --format '{{.Names}} {{.Status}}' >"$OUT/containers-beside.log" ) &
  update badmigration 4
  kill "$!" 2>/dev/null; wait
  is_back
  check "the changed database is kept beside it" test "$(SQ "SELECT count(*) FROM pg_database WHERE datname LIKE 'juristid_failed_%'")" = 1
  check "the status names it" test "$(jq '.kept_databases | length' "$STATE/status.json")" = 1
  check "the export did not open the site or run" bash -c "! grep -qE 'juristid-main-(web|export)[^|]* Up' '$OUT/containers-beside.log'"
  SCENARIO=again; update badmigration 1

  begin trial-fails
  update badtrial 4
  is_back

  begin opening-fails
  update badstart 4
  check "the previous version runs, on the new database" bash -c "$(declare -f runs tag rev); SERVICES='$SERVICES'; runs old && [ '$(migrated)' = 1 ]"
  check "no data was lost" test "$(data_now)" = "$BEFORE"
  check "the database's roles are right and it can be written to" bash -c "$(declare -f roles_right writes); roles_right && writes"
  check "the status says it went back" test "$(result)" = went-back
  check "the index was built again for the previous version" bash -c "! grep -q 'could not be rebuilt' '$OUT/opening-fails.log'"

  # The database has the table already, and the version that runs calls itself older than its database.
  SCENARIO=repair
  check "the previous version is not ready, as expected" bash -c "! docker exec juristid-main-web python manage.py deployment_readiness --quiet >'$OUT/repair-ready.log' 2>&1"
  check "and the reason is only that" test "$(grep -cE '^ +- ' "$OUT/repair-ready.log")" = 1
  BEFORE="$(data_now)" # with the entry that was changed after the way back
  update repair 0
  check "the repairing version runs" runs table
  check "no data was lost" test "$(data_now)" = "$BEFORE"

  begin watch-fails
  ( until grep -qs '^PHASE=watching' "$STATE/journal"; do sleep 0.2; done; sleep 3; docker stop juristid-main-web ) >/dev/null 2>&1 &
  local beside=$!
  update table 4
  kill "$beside" 2>/dev/null; wait
  check "the previous version runs" runs old
  check "no data was lost" test "$(data_now)" = "$BEFORE"

  begin unproven
  update unproven 5
  check "a person is asked for, and no backup is restored" bash -c "[ -e '$STATE/NEEDS-A-PERSON' ] && [ '$(migrated)' = 1 ]"
  SCENARIO=unproven-again; update table 5

  begin files-deleted
  update badfiles 5
  check "the site is closed and a person is asked for" bash -c "$(declare -f closed); closed && [ -e '$STATE/NEEDS-A-PERSON' ]"
}

# -- a new Docker ------------------------------------------------------------------------------------------------------------

# The images come from a builder with the older store, as GitHub's; the server has the new one.
new_docker() {
  local classic
  release table table migrations=$TABLE previous=1
  docker save "juristid-main-web:$(tag old)" -o "$W/old.tar"
  classic="$(docker image inspect -f '{{.Id}}' "juristid-main-web:$(tag table)")"
  C --profile ops down --remove-orphans >/dev/null 2>&1
  [ -s /etc/docker/daemon.json ] || echo '{}' >/etc/docker/daemon.json
  jq '.features["containerd-snapshotter"] = true' /etc/docker/daemon.json >"$W/daemon.json" && cp "$W/daemon.json" /etc/docker/daemon.json
  systemctl restart docker.service
  docker info >"$OUT/docker-info.log" 2>&1
  SCENARIO=new-docker
  check "this Docker has the new image store" grep -q "io.containerd.snapshotter" "$OUT/docker-info.log"
  docker load -i "$W/old.tar" >>"$OUT/start.log" 2>&1
  begin new-docker
  update table 0
  check "the new version runs" runs table
  check "Docker does call the image something else here" test "$(docker image inspect -f '{{.Id}}' "juristid-main-web:$(tag table)")" != "$classic"
  check "nothing is left behind" nothing_left
  publishing table
}

# -- power ---------------------------------------------------------------------------------------------------------------------

# The power goes in PHASE: no program gets to finish anything. Then the machine starts again: Docker starts what was running,
# /tmp is as it was (the harder case), and the next run of the updater finds the journal.
power_cut() { # power_cut RELEASE PHASE SECONDS_INTO_IT
  local cut scope
  setsid bash "$UPDATER" --config "$ETC/update.env" --release-dir "$W/releases/$1" >"$OUT/$SCENARIO.cut.log" 2>&1 &
  local group=$!
  until grep -qs "^PHASE=$2\$" "$STATE/journal"; do
    kill -0 "$group" 2>/dev/null || { note "$SCENARIO" FAIL "the update ended before phase $2"; return 1; }
    sleep 0.05
  done
  sleep "$3"
  cut="$(sed -n 's/^PHASE=//p' "$STATE/journal")"
  # Nothing outlives a power cut: Docker, containerd with its shims, every process of every container, the updater.
  # (With containerd left alive, Docker takes a dying database for a running one, stops it and never starts it again.)
  kill -9 -- "-$group" 2>/dev/null
  pkill -9 -f "juristid-update.sh|juristid-backup.sh|juristid-verify-backup.sh|docker compose" || true
  systemctl kill -s KILL docker.service containerd.service
  pkill -9 -f containerd-shim || true
  for scope in /sys/fs/cgroup/system.slice/docker-*.scope; do echo 1 >"$scope/cgroup.kill"; done
  until ! cat /sys/fs/cgroup/system.slice/docker-*.scope/cgroup.procs 2>/dev/null | grep . >/dev/null; do sleep 0.2; done
  check "the power went in phase $2 (it was ${cut:-over})" test "$cut" = "$2"
  systemctl reset-failed docker.service containerd.service >/dev/null 2>&1; systemctl start containerd.service docker.service
  until docker info >/dev/null 2>&1; do sleep 1; done
  # The machine is up; the timer's first run does not wait for anything else.
  bash "$UPDATER" --config "$ETC/update.env" --resume >"$OUT/$SCENARIO.log" 2>&1
  RESUMED=$?
}
resumed_with() { check "the next run ends with $1 (it was $RESUMED: $(grep -E '^(RESULT|WAITS)' "$OUT/$SCENARIO.log" | tail -n 1))" test "$RESUMED" = "$1"; }

power() {
  local unit
  # systemd starts neither by itself: the power comes back when power_cut says so.
  for unit in docker containerd; do
    mkdir -p "/run/systemd/system/$unit.service.d"; printf '[Service]\nRestart=no\n' >"/run/systemd/system/$unit.service.d/rehearsal.conf"
  done
  systemctl daemon-reload
  release plain plain previous=1
  release slow slow migrations="$TABLE core.9999_e2e_slow" previous=1
  release badmigration badmigration migrations="$TABLE core.9999_e2e_fails" previous=1
  release badstart badstart migrations=$TABLE previous=1 rebuild=YES
  release table table migrations=$TABLE previous=1

  begin power-closing; power_cut table closing 3 && { resumed_with 4; is_back; }
  begin power-backed-up; power_cut plain backed-up 3 && { resumed_with 4; is_back; }
  begin power-changing; power_cut slow changing 15 && { resumed_with 4; is_back; }
  begin power-restoring; power_cut badmigration restoring 1 && { resumed_with 4; is_back; }
  begin power-restored; power_cut badmigration restored 1 && { resumed_with 4; is_back; }
  begin power-opening; power_cut table opening 2 && {
    resumed_with 0; check "the new version runs" runs table; check "no data was lost" test "$(data_now)" = "$BEFORE"; check "nothing is left behind" nothing_left; }
  begin power-watching; power_cut table watching 5 && {
    resumed_with 0; check "the new version runs" runs table; check "no data was lost" test "$(data_now)" = "$BEFORE"; check "nothing is left behind" nothing_left; }
  begin power-stepping-back; power_cut badstart stepping-back 2 && {
    resumed_with 4; check "the previous version runs" runs old; check "no data was lost" test "$(data_now)" = "$BEFORE"; check "nothing is left behind" nothing_left
    SCENARIO=repair-after-power; release repair table migrations=$TABLE previous=1; update repair 0; check "the repairing version runs" runs table; }
}

case "$GROUP" in good | failures | power) "$GROUP" ;; new-docker) new_docker ;; *) die "no group $GROUP" ;; esac

# No password and no key in what is kept.
printf '%s\n' "$SUPER_PW" "$APP_PW" "$MIG_PW" "$BAK_PW" "$WORD" github_pat_ "PRIVATE KEY" >"$W/secrets"
SCENARIO=end
check "no password in the logs" bash -c "! grep -rlF -f '$W/secrets' '$OUT'"
chmod -R a+rX "$OUT"
echo; grep -c PASS "$STEPS"; ! grep -P '\tFAIL\t' "$STEPS"
