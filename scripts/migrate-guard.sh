#!/bin/sh
# The `migrate` service's entrypoint (deploy/unraid-main/compose.yml,
# deploy/unraid-main/DATABASE-ROLE-CUTOVER.md).
#
# The service exists so that, once the database roles are split, a release
# migrates as the migrator login and SET ROLEs to the NOLOGIN owner (Django's
# `assume_role`, POSTGRES_ASSUME_ROLE). Without `juristid-migrate.env` it would
# fall back to `juristid.env` and migrate as whatever that names: the runtime
# after the cutover (refused: «must be owner»), the bootstrap superuser before
# it (every table it created would belong to the superuser, not the owner).
#
# The contract is exact, not «anything but the names we thought of» (PR #792
# review, P2-01):
#   - JURISTID_PROCESS_ROLE=migrate, which compose sets in this service's own
#     `environment:` and no env file can override;
#   - POSTGRES_USER is exactly juristid_migrator and POSTGRES_ASSUME_ROLE exactly
#     juristid_owner (app/core/db_roles.py MIGRATOR_ROLE, OWNER_ROLE);
#   - then the database itself is asked (`database_roles --check` in this
#     process role): the login really is the migrator, the session really acts
#     as the owner, and both roles have exactly their designed attributes and
#     membership. Only then does the command run.
#
# Exit 2 and a STOP line, nothing printed of any value.
set -eu

MIGRATOR=juristid_migrator
OWNER=juristid_owner

stop() {
  echo "STOP: $*" >&2
  exit 2
}

[ "${JURISTID_PROCESS_ROLE:-}" = migrate ] \
  || stop "JURISTID_PROCESS_ROLE is not 'migrate': this entrypoint belongs to the compose migrate service only."
if [ -z "${POSTGRES_ASSUME_ROLE:-}" ]; then
  echo "STOP: POSTGRES_ASSUME_ROLE is not set: juristid-migrate.env is missing or incomplete." >&2
  echo "      Before the database-role cutover, migrate with: run --rm web python manage.py migrate" >&2
  exit 2
fi
[ "$POSTGRES_ASSUME_ROLE" = "$OWNER" ] \
  || stop "POSTGRES_ASSUME_ROLE must be exactly $OWNER (juristid-migrate.env)."
[ "${POSTGRES_USER:-}" = "$MIGRATOR" ] \
  || stop "POSTGRES_USER must be exactly $MIGRATOR (juristid-migrate.env), not the runtime role, the bootstrap superuser, the owner or any other login."
[ "$#" -gt 0 ] || stop "nothing to run."
if ! confirmed="$(python manage.py database_roles --check 2>&1)"; then
  printf '%s\n' "$confirmed" | sed 's/^/  /' >&2
  stop "the database does not confirm the designed migration identity (above); nothing was run."
fi
exec "$@"
