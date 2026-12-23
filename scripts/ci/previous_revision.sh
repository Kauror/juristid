#!/usr/bin/env bash
# The version before the newest migration: the newest commit of the main line that does not have it.
# scripts/ci/previous_revision.sh [HEAD] — prints one revision (.github/workflows/previous-on-new-schema.yml).
set -euo pipefail
head="${1:-HEAD}"
newest="$(git log -1 --no-merges --diff-filter=A --format=%H "$head" -- 'app/*/migrations/0*.py')"
[ -n "$newest" ] || { echo "no migration in the history" >&2; exit 1; }
for commit in $(git rev-list --first-parent --max-count=500 "$head"); do
  git merge-base --is-ancestor "$newest" "$commit" || { echo "$commit"; exit 0; }
done
echo "no version without $newest in the last 500" >&2
exit 1
