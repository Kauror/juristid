#!/usr/bin/env bash
# Does `mcp` answer only on its fixed `mcp_edge` address — and still work? (audit A-04)
#
# deploy/unraid-main/compose.yml binds the MCP server to 10.213.251.10, its one
# address on `mcp_edge`, instead of 0.0.0.0. tests/test_deployment_unraid_main.py
# reads that off the file; this proves what Docker and the server actually do
# with it, on the production network model (`--profile mcp`), with the release
# image running the real `run_mcp_server` against a real, migrated PostgreSQL
# as the SELECT-only `juristid_mcp` role:
#
#   0. control: with the old wildcard bind, `web` (on `internal`) reaches
#      `mcp:8001` — so the checks below can fail, and are not vacuous;
#   1. with the file's bind, `mcp` turns healthy: its healthcheck asks the
#      fixed address, and that address is an allowed Host;
#   2. the tunnel client's own service definition reaches /healthz and the MCP
#      endpoint (a 401 without a token is an answer) through the alias `mcp`;
#   3. `web` cannot connect to port 8001 — not by name, not at `mcp`'s
#      `internal` address, not at its `mcp_edge` address;
#   4. `mcp-writer` cannot connect to it over `mcp_write` either;
#   5. `mcp` still reaches PostgreSQL (as `juristid_mcp`) and the gateway's
#      fixed address;
#   6. after `docker restart` and after a recreate, `mcp` is healthy again and
#      the tunnel client reaches it.
#
# `mcp-writer` is a stand-in (a plain HTTP listener on its fixed address): what
# is under test is `mcp`'s listener, not the gateway. A synthetic project,
# temporary data root and environment files; nothing here touches /mnt/user.
# Usage: scripts/check-mcp-edge-bind.sh IMAGE
set -euo pipefail

# CI only, for the reason check-mcp-edge-alias.sh gives: compose.yml fixes the
# container and network names, so `-p` is no namespace on the production host.
if [ "${GITHUB_ACTIONS:-}" != "true" ]; then
  echo "refused: CI only (GITHUB_ACTIONS is not true); this script creates and recreates containers" >&2
  exit 2
fi
if [ -n "$(docker ps -aq --filter label=com.docker.compose.project=juristid-main)" ]; then
  echo "refused: a juristid-main stack exists on this Docker host" >&2
  exit 2
fi

image="${1:?usage: $0 IMAGE (the release image, e.g. juristid:ci)}"
project=juristid-mcp-bind-ci
server=juristid-main-mcp
writer=juristid-main-mcp-writer
edge_address=10.213.251.10
writer_address=10.213.250.10

work="$(mktemp -d)"
export JURISTID_IMAGE_TAG=mcpbindci
docker tag "$image" "juristid-main-web:${JURISTID_IMAGE_TAG}"
export JURISTID_DATA_ROOT="$work/data" JURISTID_SOURCE_ROOT="$work/source"
mkdir -p "$JURISTID_DATA_ROOT" "$JURISTID_SOURCE_ROOT"
owner_password="ci-owner-$(od -An -N12 -tx1 /dev/urandom | tr -d ' \n')"
reader_password="ci-reader-$(od -An -N12 -tx1 /dev/urandom | tr -d ' \n')"
export JURISTID_DB_BOOTSTRAP_PASSWORD="$owner_password"
for name in JURISTID_ENV_FILE JURISTID_MCP_ENV_FILE JURISTID_MCP_TUNNEL_ENV_FILE JURISTID_MCP_WRITER_ENV_FILE; do
  : > "$work/$name.env"
  export "$name=$work/$name.env"
done
printf '%s\n' \
  POSTGRES_DB=juristid POSTGRES_USER=juristid "POSTGRES_PASSWORD=$owner_password" \
  DJANGO_SECRET_KEY=ci-only-secret-not-used-anywhere-else-for-the-bind-rehearsal-web \
  > "$JURISTID_ENV_FILE"
printf '%s\n' \
  POSTGRES_DB=juristid POSTGRES_USER=juristid_mcp "POSTGRES_PASSWORD=$reader_password" \
  DJANGO_SECRET_KEY=ci-only-secret-not-used-anywhere-else-for-the-bind-rehearsal-mcp \
  MCP_ENABLED=1 JURISTID_PUBLIC_ORIGIN=https://juristid.example.test \
  MCP_RESOURCE_URLS=https://api.openai.com/v1/mcp/tunnel_ci \
  > "$JURISTID_MCP_ENV_FILE"

cat > "$work/stand-ins.yml" <<YAML
services:
  mcp-writer:
    entrypoint: ["python", "-m", "http.server"]
    command: ["8002", "--bind", "${writer_address}"]
    healthcheck:
      disable: true
YAML
# The state before A-04, for the control only.
cat > "$work/wildcard.yml" <<'YAML'
services:
  mcp:
    environment:
      MCP_LISTEN_HOST: 0.0.0.0
YAML

compose() {
  docker compose -p "$project" --profile mcp \
    -f deploy/unraid-main/compose.yml -f "$work/stand-ins.yml" "$@"
}
cleanup() {
  compose down -v --remove-orphans >/dev/null 2>&1 || true
  # The database files belong to PostgreSQL's uid inside its container.
  rm -rf "$work" 2>/dev/null || sudo -n rm -rf "$work" || true
}
trap cleanup EXIT

wait_healthy() {
  for _ in $(seq 1 90); do
    status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$server" 2>/dev/null || true)"
    if [ "$status" = healthy ]; then
      echo "ok: $server is healthy ($1)"
      return 0
    fi
    sleep 2
  done
  echo "FAIL: $server is not healthy ($1): ${status:-no status}"
  docker logs --tail 50 "$server" || true
  docker inspect -f '{{json .State.Health}}' "$server" || true
  exit 1
}

address_on() {
  docker inspect -f "{{(index .NetworkSettings.Networks \"$1\").IPAddress}}" "$server"
}

# From the tunnel client's own service definition (mcp_edge only, nobody,
# read-only root), entrypoint replaced. busybox wget.
tunnel_reaches_mcp() {
  compose run --rm --no-deps --entrypoint /bin/sh mcp-tunnel -c '
    set -e
    wget -q -T 5 -O /dev/null http://mcp:8001/healthz
    echo "ok: the tunnel client reaches http://mcp:8001/healthz"
    answer="$(wget -S -T 5 -O /dev/null --header "Content-Type: application/json" \
      --post-data "{}" http://mcp:8001/mcp 2>&1 || true)"
    echo "$answer" | grep -q " 401" || { echo "FAIL: /mcp did not answer 401: $answer"; exit 1; }
    echo "ok: the tunnel client reaches http://mcp:8001/mcp (401 without a token)"
  '
}

# 0 = refused/unreachable for every target given; prints each result.
connects() {
  local where="$1"
  shift
  "$where" python -c '
import socket, sys
reached = []
for host in sys.argv[1:]:
    s = socket.socket()
    s.settimeout(3)
    try:
        code = s.connect_ex((host, 8001))
    except OSError as error:
        code = f"error {error}"
    finally:
        s.close()
    print(f"  {host}:8001 -> {code}")
    if code == 0:
        reached.append(host)
sys.exit(1 if reached else 0)
' "$@"
}
from_web() { compose run --rm --no-deps -T --entrypoint "$1" web "${@:2}"; }
from_writer() { docker exec "$writer" "$@"; }

docker version --format 'Docker Engine {{.Server.Version}} (API {{.Server.APIVersion}})'
docker compose version

echo "--- the database, migrated, with the SELECT-only reader role"
compose up -d --wait db
compose run --rm --no-deps -T web python manage.py migrate --noinput > "$work/migrate.log" 2>&1 \
  || { tail -40 "$work/migrate.log"; exit 1; }
printf '%s\n' "$reader_password" \
  | compose run --rm --no-deps -T web python manage.py mcp_db_role --apply --password-stdin

compose up -d --no-deps mcp-writer

echo "--- 0. control: the old wildcard bind is reachable from web"
compose -f "$work/wildcard.yml" up -d --no-deps mcp
wait_healthy "wildcard bind"
if connects from_web mcp; then
  echo "FAIL: web could not reach the wildcard-bound mcp, so the checks below prove nothing"
  exit 1
fi
echo "ok: with 0.0.0.0, web reaches mcp:8001 (the A-04 finding)"

echo "--- 1. the file's bind: mcp recreated on its fixed mcp_edge address"
compose up -d --no-deps mcp
wait_healthy "bound to $edge_address"
test "$(address_on juristid-main-mcp-edge)" = "$edge_address"
docker exec "$server" python manage.py check_mcp_server

check_isolation() {
  echo "--- 2. the tunnel client reaches it ($1)"
  tunnel_reaches_mcp
  echo "--- 3. web, on internal, cannot connect ($1)"
  connects from_web mcp juristid-main-mcp "$(address_on juristid-main-internal)" "$edge_address" \
    || { echo "FAIL: web reaches mcp's listener"; exit 1; }
  echo "--- 4. mcp-writer, on mcp_write, cannot connect ($1)"
  connects from_writer "$(address_on juristid-main-mcp-write)" "$edge_address" \
    || { echo "FAIL: mcp-writer reaches mcp's listener"; exit 1; }
  echo "--- 5. mcp still reaches PostgreSQL and the gateway ($1)"
  docker exec "$server" python manage.py shell -c "
from django.db import connection
with connection.cursor() as cursor:
    cursor.execute('select current_user')
    user = cursor.fetchone()[0]
assert user == 'juristid_mcp', user
print('ok: mcp reaches PostgreSQL as', user)
"
  docker exec "$server" python -c "
import urllib.request
status = urllib.request.urlopen('http://${writer_address}:8002/', timeout=5).status
assert status == 200, status
print('ok: mcp reaches the gateway at ${writer_address}:8002')
"
}
check_isolation "first start"

echo "--- 6. docker restart"
docker restart "$server" > /dev/null
wait_healthy "after docker restart"
check_isolation "after docker restart"

echo "--- 6. recreate"
compose up -d --no-deps --force-recreate mcp
wait_healthy "after a recreate"
check_isolation "after a recreate"

echo "PASS: mcp listens on ${edge_address}:8001 only, and works"
