#!/usr/bin/env bash
# Write every document of a new release, unsigned (.github/workflows/sign-release.yml, docs/adr/0276).
#
#   TARGET=… SHORT=… FOLLOWS="…" scripts/ci/write_release.sh DIR
#
# DIR holds image/ (the release-image artifact), migrations/<sha>.txt, documents/{test,live}/*.json (the
# earlier releases), taken (their tags) and proofs.json. The version's name and its data steps are what
# deploy/release.toml of TARGET says. DIR/out gets `<class>-release.json` for the test and the live
# server, and `<class>-return.json`, the way back, where there is one.
set -euo pipefail
DIR="$1"
git show "$TARGET:deploy/release.toml" >"$DIR/release.toml"
python3 scripts/ci/release_json.py said "$DIR/release.toml" >"$DIR/said.json"
VERSION="$(jq -r .version "$DIR/said.json")"
git ls-tree -r --name-only "$TARGET" -- app >"$DIR/files"
while read -r command; do
  grep -qE "^app/[a-z_]+/management/commands/$command\.py\$" "$DIR/files" || { echo "REFUSED $TARGET has no command $command" >&2; exit 1; }
done < <(jq -r '.data_steps[][0]' "$DIR/said.json")
read -ra versions <<<"$FOLLOWS"
bash scripts/ci/assert_host_version.sh "$TARGET" "${versions[@]}"
follows=()
rebuild=()
for version in "${versions[@]}"; do
  follows+=(--follows "$version")
  python3 scripts/ci/index_version_change.py --previous "$version" --target "$TARGET" --env-file "$DIR/index"
done
[ -z "$(sed -n '/^INDEX_VERSION_CHANGED=YES$/p' "$DIR/index")" ] || rebuild=(--search-rebuild)

python3 scripts/ci/plan_release.py --target "$TARGET" --version "$VERSION" "${follows[@]}" --migrations "$DIR/migrations" \
  --documents "$DIR/documents/test" --taken "$DIR/taken" --proofs "$DIR/proofs.json" --out "$DIR/plan.json"
plan() { jq -r "$1" "$DIR/plan.json"; }
sequence="$(plan .sequence)"
previous="$(plan '.previous_sequence // empty')"
proven=()
[ "$(plan .previous_works_on_schema)" = false ] || proven=(--previous-works-on-schema)
plan '.migrations[]' >"$DIR/new-migrations"
git show "$TARGET:docs/release-notes/uuendused.toml" >"$DIR/notes.toml"
git show "$(plan .previous_revision):docs/release-notes/uuendused.toml" >"$DIR/notes-before.toml"

mkdir -p "$DIR/out"
say() { echo "$*" | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"; }
say "$VERSION is release $sequence; new migrations: $(plan '.migrations | join(", ") | if . == "" then "none" else . end')"
while read -r version; do
  say "NOT PROVED: previous-on-new-schema.yml has not passed on main for $TARGET over $version."
  say "  Lost: this version cannot be installed at night, and there is no way back from it."
  say "  To keep them: look at that run, or start it, and then sign again (docs/adr/0276, rule 4)."
done < <(plan '.unproven[]')
for class in test live; do
  before=()
  [ -z "$previous" ] || before=(--previous "$DIR/documents/$class/test-$previous.json")
  python3 scripts/ci/release_json.py build --manifest "$DIR/image/release-manifest-$SHORT.txt" --out "$DIR/out/$class-release.json" \
    --key-class "$class" --sequence "$sequence" --said "$DIR/release.toml" --host-version "$(git show "$TARGET:scripts/deploy/HOST_VERSION")" \
    "${follows[@]}" --migrations "$DIR/new-migrations" --notes "$DIR/notes.toml" --notes-before "$DIR/notes-before.toml" \
    ${before[@]+"${before[@]}"} ${proven[@]+"${proven[@]}"} ${rebuild[@]+"${rebuild[@]}"}
  if [ -z "$previous" ]; then
    say "no way back for the $class server: there is no signed release before this one"
  elif ! python3 scripts/ci/release_json.py return --of "$DIR/out/$class-release.json" --previous "$DIR/documents/$class/test-$previous.json" \
    --out "$DIR/out/$class-return.json" --sequence $((sequence + 1)) 2>"$DIR/no-return"; then
    say "no way back for the $class server: $(cat "$DIR/no-return")"
  fi
done
[ -z "${GITHUB_OUTPUT:-}" ] || printf '%s\n' "sequence=$sequence" "version=$VERSION" >>"$GITHUB_OUTPUT"
