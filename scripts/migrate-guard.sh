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
# Neither may happen quietly, so nothing runs here unless POSTGRES_ASSUME_ROLE
# is set and the login is neither the runtime role, the bootstrap superuser nor
# the owner itself.
#
# Exit 2 and a STOP line, nothing printed of any value.
set -eu

if [ -z "${POSTGRES_ASSUME_ROLE:-}" ]; then
  echo "STOP: POSTGRES_ASSUME_ROLE is not set: juristid-migrate.env is missing or incomplete." >&2
  echo "      Before the database-role cutover, migrate with: run --rm web python manage.py migrate" >&2
  exit 2
fi
case "${POSTGRES_USER:-}" in
  "" | juristid | juristid_app | "$POSTGRES_ASSUME_ROLE")
    echo "STOP: POSTGRES_USER must be the migrator login (juristid-migrate.env), not the runtime role, the bootstrap superuser or the owner." >&2
    exit 2
    ;;
esac
if [ "$#" -eq 0 ]; then
  echo "STOP: nothing to run." >&2
  exit 2
fi
exec "$@"
