#!/usr/bin/env bash
# Fetch the third-party tools the disaster-recovery rehearsal needs, each one
# checked against its publisher's checksum before it is executable.
#
# SYNTHETIC REHEARSAL TOOLING. Runs inside a throwaway KOCORP Compute job
# (net = proxy), never on the production host. Nothing here is a production
# install: production would run the digest-pinned official restic image
# (deploy/unraid-main/OFFHOST-BACKUP.md §3.1) and its own postgres:18 container.
#
#   restic       GitHub release binary, sha256 against the release's SHA256SUMS
#   rest-server  GitHub release archive, sha256 against the release's SHA256SUMS
#                (the disposable destination: an append-only push endpoint and
#                a separate admin endpoint over one repository directory)
#   pg 18 client apt.postgresql.org .debs (postgresql-client-18, libpq5), sha256
#                against the noble-pgdg Packages index. The job image ships a
#                PostgreSQL 16 client, which cannot dump an 18 server; the
#                production scripts run pg_dump/pg_restore 18 inside the db
#                container, so the rehearsal needs the same major.
#
# The release signatures (SHA256SUMS.asc, the PGDG InRelease) are NOT checked:
# the job image has no gpg. The checksums come over HTTPS from the publisher.
#
# Usage: fetch-tools.sh TOOLS_DIR
# Prints `export` lines for PATH and LD_LIBRARY_PATH on success.

set -euo pipefail

TOOLS="${1:?usage: fetch-tools.sh TOOLS_DIR}"
RESTIC_VERSION="${DR_RESTIC_VERSION:-0.20.0}"
REST_SERVER_VERSION="${DR_REST_SERVER_VERSION:-0.15.0}"
PGDG_DIST="${DR_PGDG_DIST:-noble-pgdg}"

mkdir -p "$TOOLS/bin" "$TOOLS/dl" "$TOOLS/pg"
cd "$TOOLS/dl"

fetch() { curl -fsSL --retry 3 -o "$2" "$1"; }

checked() {
  # checked FILE SUMS_FILE: the file's line from the publisher's list, verified
  local file="$1" sums="$2" line
  line="$(grep -E "[[:space:]]\*?${file}\$" "$sums" | head -n 1)"
  [ -n "$line" ] || { echo "fetch-tools: $file is not listed in $sums" >&2; exit 1; }
  printf '%s  %s\n' "${line%% *}" "$file" | sha256sum -c --quiet - ||
    { echo "fetch-tools: $file does not match its published sha256" >&2; exit 1; }
  echo "fetch-tools: $file sha256 ${line%% *} matches the publisher's list" >&2
}

# -- restic -----------------------------------------------------------------
base="https://github.com/restic/restic/releases/download/v${RESTIC_VERSION}"
asset="restic_${RESTIC_VERSION}_linux_amd64.bz2"
fetch "$base/SHA256SUMS" restic.SHA256SUMS
fetch "$base/$asset" "$asset"
checked "$asset" restic.SHA256SUMS
python3 -c "import bz2,sys; sys.stdout.buffer.write(bz2.open(sys.argv[1]).read())" "$asset" >"$TOOLS/bin/restic"
chmod 755 "$TOOLS/bin/restic"

# -- rest-server ------------------------------------------------------------
base="https://github.com/restic/rest-server/releases/download/v${REST_SERVER_VERSION}"
asset="rest-server_${REST_SERVER_VERSION}_linux_amd64.tar.gz"
fetch "$base/SHA256SUMS" rest-server.SHA256SUMS
fetch "$base/$asset" "$asset"
checked "$asset" rest-server.SHA256SUMS
tar -xzf "$asset"
install -m 755 "$(find . -type f -name rest-server -perm -u+x | head -n 1)" "$TOOLS/bin/rest-server"

# -- PostgreSQL 18 client ---------------------------------------------------
pgdg="https://apt.postgresql.org/pub/repos/apt"
fetch "$pgdg/dists/$PGDG_DIST/main/binary-amd64/Packages.gz" Packages.gz
python3 -c "import gzip,sys; open(\"Packages\",\"wb\").write(gzip.open(sys.argv[1]).read())" Packages.gz
for package in postgresql-client-18 libpq5; do
  # The newest version of the package in the index: Filename and SHA256.
  read -r filename sha < <(awk -v want="$package" '
    /^Package: / { p = $2 } /^Version: / { v = $2 } /^Filename: / { f = $2 } /^SHA256: / { s = $2 }
    /^$/ { if (p == want) print v "\t" f "\t" s; p = v = f = s = "" }
  ' Packages | sort -V | tail -n 1 | cut -f2,3)
  [ -n "${filename:-}" ] || { echo "fetch-tools: $package is not in the $PGDG_DIST index" >&2; exit 1; }
  deb="$(basename "$filename")"
  fetch "$pgdg/$filename" "$deb"
  printf '%s  %s\n' "$sha" "$deb" | sha256sum -c --quiet - ||
    { echo "fetch-tools: $deb does not match the Packages index" >&2; exit 1; }
  echo "fetch-tools: $deb sha256 $sha matches the $PGDG_DIST index" >&2
  if command -v dpkg-deb >/dev/null 2>&1; then
    dpkg-deb -x "$deb" "$TOOLS/pg"
  else
    mkdir -p "x-$package" && (cd "x-$package" && ar x "../$deb" && tar -xf data.tar.* -C "$TOOLS/pg")
  fi
done

PGBIN="$TOOLS/pg/usr/lib/postgresql/18/bin"
PGLIB="$TOOLS/pg/usr/lib/x86_64-linux-gnu"
LD_LIBRARY_PATH="$PGLIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" "$PGBIN/pg_dump" --version >&2
"$TOOLS/bin/restic" version >&2
"$TOOLS/bin/rest-server" --version >&2 || true

echo "export PATH=\"$TOOLS/bin:$PGBIN:\$PATH\""
echo "export LD_LIBRARY_PATH=\"$PGLIB\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}\""
