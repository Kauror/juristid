#!/usr/bin/env bash
# The background virus check against the scanner it runs with (docs/adr/0270): the
# production compose file's own `clamav` service, its settings, limits and read-only
# root, asked through the application's own client. "clamd answers" proves nothing, so
# what is checked is that it detects, and that a file it cannot open is not «clean».
#
# EICAR, the agreed harmless test string, is only ever sent over the socket.
set -euo pipefail
cd "$(dirname "$0")/.."
W="$(mktemp -d)"
: > "$W/empty.env"
export JURISTID_MIGRATE_ENV_FILE="$W/empty.env" JURISTID_ENV_FILE="$W/empty.env" JURISTID_MCP_ENV_FILE="$W/empty.env" JURISTID_MCP_TUNNEL_ENV_FILE="$W/empty.env" \
  JURISTID_MCP_WRITER_ENV_FILE="$W/empty.env" JURISTID_DATA_ROOT="$W" POSTGRES_PASSWORD=unused
dc() { docker compose -p juristid-scanner-e2e -f deploy/unraid-main/compose.yml --profile scanner "$@"; }
C=juristid-main-clamav
cleanup() { docker logs --tail 40 "$C" 2>&1 || true; dc down -v >/dev/null 2>&1 || true; }
trap cleanup EXIT

dc up -d --no-deps clamav
for i in $(seq 1 90); do
  docker exec "$C" clamdcheck.sh >/dev/null 2>&1 && break
  [ "$i" -lt 90 ] || { echo "::error::clamd never answered"; exit 1; }
  sleep 5
done
echo "clamd answers after about $((i * 5)) s"
docker stats --no-stream --format 'memory {{.MemUsage}}' "$C"
docker exec "$C" sh -c 'pidof freshclam >/dev/null' || { echo "::error::freshclam is not running"; exit 1; }
# A volume the updater cannot write to leaves a healthy scanner with ever older signatures.
docker exec "$C" sh -c 'f=/var/lib/clamav/.probe; touch "$f" && rm "$f"' || { echo "::error::the signature volume is not writable"; exit 1; }

HOST="$(docker inspect -f '{{(index .NetworkSettings.Networks "juristid-main-scanner").IPAddress}}' "$C")"
MALWARE_SCANNER_BACKEND=clamav MALWARE_SCANNER_HOST="$HOST" DJANGO_SETTINGS_MODULE=config.settings \
  DJANGO_SECRET_KEY=ci-only-secret-not-used-anywhere-else DJANGO_DEBUG=1 uv run python - <<'PY'
import datetime as dt
import io
import zipfile

from app.documents.scanner_backends import backend

scanner = backend()
# The image brings old signatures; the service updates them before it answers.
engine = scanner.engine()
age = dt.datetime.now(dt.UTC) - engine.signatures_at
print(engine.name, "signatures", age, "old", flush=True)
assert age < dt.timedelta(days=4), "the first signatures in use are old ones"

eicar = (r"X5O!P%@AP[4\PZX54(P^)7CC)7}$" + "EICAR-STANDARD-ANTIVIRUS-TEST-FILE" + r"!$H+H*").encode()


def zipped(content: bytes, locked: bool = False) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("fail.txt", content)
    data = bytearray(out.getvalue())
    if locked:  # The «encrypted» bit in both headers.
        data[6] |= 1
        data[data.index(b"PK\x01\x02") + 8] |= 1
    return bytes(data)


# What the link heuristic calls phishing and we do not (PhishingScanURLs no).
LETTER = b"""From: a@example.invalid
To: b@example.invalid
Subject: Uudiskiri
MIME-Version: 1.0
Content-Type: text/html; charset=utf-8

<html><body><a href="http://klikid.example.com/x">https://www.paypal.com/</a></body></html>
"""

for name, body, state in (
    ("ordinary text", b"tavaline fail", "CLEAN"),
    ("test virus", eicar, "FOUND"),
    ("test virus in a zip", zipped(eicar), "FOUND"),
    ("letter with a misleading link", LETTER, "CLEAN"),
    ("locked zip", zipped(b"tekst", locked=True), "UNCHECKED"),
    ("over the stream limit", bytes(112 * 1024 * 1024), None),
):
    try:
        said = scanner.scan(body[i : i + 65536] for i in range(0, len(body), 65536))
    except RuntimeError as error:
        said = error
    print(f"{name}: {said}")
    assert getattr(said, "state", None) == state or (state is None and getattr(said, "state", "") != "CLEAN")
PY
# clamd is the main process: when it dies, the container starts again.
docker exec "$C" sh -c 'kill -9 $(pidof clamd)' || true
for i in $(seq 1 60); do
  sleep 5
  [ "$(docker inspect -f '{{.RestartCount}}' "$C")" -ge 1 ] && docker exec "$C" clamdcheck.sh >/dev/null 2>&1 && break
  [ "$i" -lt 60 ] || { echo "::error::a dead clamd was not started again"; exit 1; }
done
echo "scanner e2e: all passed"
