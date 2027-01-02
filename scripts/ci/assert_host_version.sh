#!/usr/bin/env bash
# A version that changes the server's own files has to say so (docs/adr/0287).
#
#   assert_host_version.sh TARGET PREVIOUS…
#
# The updater never changes the scripts, the Compose file or the cron files it lives beside. It only compares
# scripts/deploy/HOST_VERSION with the number in the signed release, and waits when that one is higher. So when those
# files differ between a version people run and the new one, and the number does not, the server would install the new
# version over old files and nobody would know. This is where that is refused: before the image is built, and again
# before it is signed.
set -euo pipefail
target="${1:?the new commit}"
shift
# The same list as in scripts/deploy/juristid-host-files.sh: what the server uses, without its prose.
paths=(scripts/deploy deploy/unraid-main ":(exclude,glob)**/*.md")
number() { git show "$1:scripts/deploy/HOST_VERSION" 2>/dev/null || echo 0; }
for previous in "$@"; do
  changed="$(git diff --name-only "$previous" "$target" -- "${paths[@]}")"
  [ -n "$changed" ] || continue
  if [ "$(number "$target")" -le "$(number "$previous")" ]; then
    echo "REFUSED the server's own files differ from ${previous:0:12}, and scripts/deploy/HOST_VERSION is still $(number "$target"). Raise it by one in a change of its own:" >&2
    echo "$changed" >&2
    exit 1
  fi
  echo "the server's own files change from ${previous:0:12}: host version $(number "$previous") -> $(number "$target")"
done
