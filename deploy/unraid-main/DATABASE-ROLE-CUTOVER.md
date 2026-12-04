# Database-role cutover: maintenance procedure (juristid.W059, MP-4)

**Status: ready, not performed.** Nothing in this file has been run on the production host. Each stage is the owner's decision,
taken in its own window. Creating a role, changing `juristid.env` or rotating a password in production is not authorised by
this document or by the pull request that adds it.

Today every Juristid process connects to PostgreSQL as `juristid`, the cluster's bootstrap superuser. A SQL mistake in the
request path is then one step from the database container's shell (`COPY … TO PROGRAM`, `pg_read_server_files`, `ALTER
SYSTEM`). The cutover moves the application to four roles ([`app/core/db_roles.py`](../../app/core/db_roles.py)):

| Role | Logs in | What it holds | Connection limit |
|---|---|---|---|
| `juristid_owner` | no | owns the database, schema `public`, every table, sequence, function and trigger | 0 |
| `juristid_migrator` | yes (`juristid-migrate.env`) | nothing of its own; membership of the owner `WITH INHERIT FALSE, SET TRUE`, so it acts only after `SET ROLE juristid_owner` (Django `assume_role`, `POSTGRES_ASSUME_ROLE`) | 4 |
| `juristid_app` | yes (`juristid.env`) | SELECT, INSERT, UPDATE, DELETE on every table; USAGE, SELECT on sequences; **SELECT only** on `django_migrations`; nothing else | 64 |
| `juristid_backup` | yes (optional) | `pg_read_all_data` | 2 |
| `juristid_verify` | yes (kit only, optional) | the MCP reader's shape: SELECT on public except the withheld tables, no sequence, owns nothing ([`ops/kit/README.md`](../../ops/kit/README.md) «The verifier role») | the reader's |
| `juristid` | only over the `db` container's local socket after stage 3 | bootstrap superuser, kept for maintenance | — |

`juristid_mcp` and `juristid_mcp_writer` keep their shapes; only their grantor changes to `juristid_owner`.

The tested design and its evidence: `_worklogs/tech-quality-r108/B/DATABASE-ROLE-HARDENING-PLAN.md` (proof runs 1–3) and
`_worklogs/tech-quality-r108/C/` (this package: C1 jit proof, C4 rollback rehearsals). The prototype that rehearses every
stage below is [`devtools/db_roles_prototype.sh`](../../devtools/db_roles_prototype.sh) (KOCORP task `roles-full`).

## Conventions

```
C="docker compose -p juristid-main -f /mnt/user/appdata/juristid-main/repo/deploy/unraid-main/compose.yml"
CFG=/mnt/user/appdata/juristid-main/config
SU="docker exec -i juristid-main-db psql -X -v ON_ERROR_STOP=1 -U juristid -d juristid"
```

`$SU` is the bootstrap superuser over the `db` container's **local socket**: the image trusts it, so it needs no password,
before or after the rotation. No step below prints, echoes or puts a password on a command line. Passwords travel on stdin
from a mode-600 file and appear in SQL only as SCRAM-SHA-256 verifiers. Do not run bare `docker compose config` (it prints
`env_file` values; [`OPERATOR.md`](OPERATOR.md) «What must not reach the transcript»).

Every stage runs in a quiet window: not 20:40–23:30Z (backup at 20:45, nightly cycle), with the host lock held as for a
release ([`OPERATOR.md`](OPERATOR.md)), and released on every exit.

## What the code does before, during and after (stage 0)

Stage 0 is an ordinary release that carries this change. It changes nothing on the host:

- **`migrate` service** ([`compose.yml`](compose.yml)): the release image behind profile `ops`, `restart: "no"`, entrypoint
  [`scripts/migrate-guard.sh`](../../scripts/migrate-guard.sh). `up` never starts it. Its second env file
  `juristid-migrate.env` is `required: false`, so no ordinary start needs it. The guard refuses (exit 2, a STOP line, no
  value printed) unless `POSTGRES_ASSUME_ROLE` is set and the login is neither `juristid_app`, `juristid` nor the owner.
- **Release plan**: [`scripts/deploy/lib.sh`](../../scripts/deploy/lib.sh) `deployment_plan` prints today's
  `run --rm web python manage.py migrate` while `$CFG/juristid-migrate.env` is absent. Once it exists (stage 1) the plan
  prints `run --rm migrate python manage.py migrate` and then `run --rm migrate python manage.py database_roles
  --apply-runtime-grants`. The preflight checks the file is mode 600 and names `POSTGRES_USER`, `POSTGRES_PASSWORD` and
  `POSTGRES_ASSUME_ROLE` (names only). `migration_plan` stays on `web`: reading `django_migrations` is the runtime's.
- **First-boot guard**: `db`'s `POSTGRES_USER` and `POSTGRES_DB` are the literal `juristid`, not `${POSTGRES_USER:-…}`. No
  `--env-file` can initialise a fresh cluster with `juristid_app` as its superuser. The resolved definition is unchanged
  (CI compares Compose's own `config --hash db` for both spellings), so the release does not recreate `db`.
- **Startup privilege check**: [`scripts/serve-after-checks.sh`](../../scripts/serve-after-checks.sh) runs `manage.py check
  --deploy --database default`. On real data `juristid.W059` is printed at every `web` start while `web` is not a
  least-privilege runtime. It is a warning (the service starts) until stage 4 sets `JURISTID_DB_ROLE_ENFORCE=1`, which makes
  it the error `juristid.E059`. The migration process is judged by its login only, so an authorised migrator is never
  refused. At stage 0 expect the W059 line in `web`'s start-up log: that is the superuser, as today.
- **Exact grant verification**: `database_roles --apply-runtime-grants` rolls back unless every relation is owned by the
  owner and the runtime holds exactly its privileges (all four DML, not any one; nothing extra; `django_migrations`
  SELECT only).
- **Old administrative commands**: see «Administrative commands after the split» below. Before stage 2 they behave as today.

Stage 0 check: `/healthz` revision; `$C exec -T web python manage.py database_roles --check` exits 1 and lists the
superuser's problems (expected before the split); the release's d1/d2 gates PASS with the W059 preamble the kit declares.

## Stage 1: create and populate the roles (no interruption in a quiet window)

The application keeps running as the superuser, which bypasses every grant, so nothing it does changes.

0. **Quiet.** Read-only:
   `$SU -Atc "SELECT pid, usename, state, now() - xact_start FROM pg_stat_activity WHERE datname = 'juristid' AND state <> 'idle'"`.
   No `idle in transaction`, no transaction older than a few seconds. Optionally `$C stop intake-reader searchindex
   intake-sweeper notifications` for the minute this takes (start them after step 7).
1. **Backup.** `juristid-backup.sh`, then `juristid-verify-backup.sh --level 2`. Record the set name.
2. **Credentials.** Generate four passwords (`openssl rand -base64 33 | tr -d '/+='`, each straight into a file, never
   echoed): runtime, migrator, backup and (if the kit's verifier is wanted) verifier. Write:
   - `$CFG/juristid-migrate.env` from [`juristid-migrate.env.example`](juristid-migrate.env.example), mode 600, root;
   - a mode-600 staging file `$CFG/cutover-stage.pw` with the lines `juristid_app <pw>`, `juristid_migrator <pw>`,
     `juristid_backup <pw>` (the `--passwords-stdin` format);
   - all of them into the secrets escrow (DR1-C) before step 4.
   **Do not create `juristid-migrate.env` earlier than this step**: its presence switches the release plan.
3. **Catalogue before.** The `snapshot` query block of `devtools/db_roles_prototype.sh`, through `$SU`, into
   `$REL/cutover/catalog-before.txt`; and the `counts` query into `counts-before.txt`.
4. **Bootstrap**, one transaction, bounded:
   ```
   $C run --rm --no-deps -T web python manage.py database_roles --print-bootstrap-sql --previous-owner juristid \
       --passwords-stdin < $CFG/cutover-stage.pw \
     | (echo "SET lock_timeout = '5s'; SET transaction_timeout = '30s';"; cat) \
     | $SU -1
   ```
   On any error nothing changed (one transaction). Retry in a quieter moment; do not continue.
5. **MCP roles and the verifier, for the new owner:**
   ```
   { $C run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --owner juristid_owner
     $C run --rm --no-deps -T web python manage.py mcp_writer_db_role --print-sql --owner juristid_owner
     # optional, the kit's verifier (ops/kit README), password as its verifier only:
     sed -n 's/^POSTGRES_PASSWORD=//p' $CFG/juristid-verify.env \
       | $C run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --role juristid_verify \
           --owner juristid_owner --password-stdin
   } | $SU -1
   ```
   Without the verifier line the MCP passwords stay as they are. `juristid-verify.env` (mode 600: `POSTGRES_USER=juristid_verify`,
   `POSTGRES_PASSWORD=…`) is what the kit's `KIT_VERIFY_ENV_FILE` points at.
6. **Runtime grants as the migrator:** `$C run --rm migrate python manage.py database_roles --apply-runtime-grants`.
   It verifies itself and rolls back on any gap.
7. **Checks** (each with its expected result):
   - `$SU -Atc` «relations in public owned by `juristid`» = 0; non-extension functions owned by `juristid` = 0; the database
     owner is `juristid_owner`;
   - `counts` identical to `counts-before.txt`; catalogue after into `catalog-after.txt`;
   - as the candidate runtime, without touching `juristid.env`:
     `docker run --rm --network juristid-main-internal --env-file $CFG/juristid.env --env-file $CFG/cutover-app.env juristid-main-web:<tag> python manage.py database_roles --check`
     prints `OK` (`cutover-app.env`, mode 600, holds `POSTGRES_USER=juristid_app` and its password); the same with
     `check --database default` and `deployment_readiness` succeeds;
   - `$C exec -T mcp python manage.py check_mcp_server` and `$C exec -T mcp-writer python manage.py check_mcp_write_gateway`
     where they run (E047/E050 are evaluated there).

If a check fails: **Rollback R1** below.

## Stage 2: switch the application to the runtime role (about one minute of interruption)

1. `cp -p $CFG/juristid.env $CFG/juristid.env.bak-w059-<date>`. In `juristid.env` set `POSTGRES_USER=juristid_app` and its
   `POSTGRES_PASSWORD` (from the staging file, with an editor or `sed` reading stdin; mode stays 600).
2. `$C up -d --no-build --no-deps web intake-reader searchindex intake-sweeper notifications`. `db`, `tunnel` and the
   parsers (no database environment) are untouched; `mcp`/`mcp-writer` have their own env files and stay as they are.
3. **Checks:** `/healthz` 200 with the release revision; `web`'s start-up log has **no** W059 line any more;
   `pg_stat_activity` shows `juristid_app` sessions and no `juristid` sessions other than your psql;
   `$C exec -T web python manage.py database_roles --check` prints `OK`; a gate sign-in, Teemad, a Teema, Minu töö; a monitor
   run (`juristid-monitor.sh`) green; `docker exec juristid-main-web python manage.py nightly_outcome` succeeds.
4. **The next night:** the nightly cycle (Lovable, register watch, ECB) and the backup show no `permission denied`. The
   backup still runs as the superuser over the local socket (`juristid-backup.sh` defaults to `--db-user juristid`; never
   pass `juristid_app`).

If anything fails: **Rollback R2**.

## Stage 3: close the door (no interruption)

1. **Rotate the superuser password** through the local socket: `$SU -c '\password juristid'` (psql computes the verifier
   client-side and prompts twice; nothing reaches a log). The new password goes **only** into escrow and
   `$CFG/juristid-db-init.env` ([`juristid-db-init.env.example`](juristid-db-init.env.example), mode 600). From now on no
   container's environment holds a superuser credential, and `juristid.env.bak-w059-<date>` **no longer logs in**
   (rehearsed: R3).
2. Optional: `host all juristid all reject` before the `scram-sha-256` line of `pg_hba.conf`, then
   `$SU -c "SELECT pg_reload_conf()"`. The superuser is then reachable only through `docker exec`.
3. Delete `$CFG/cutover-stage.pw` and `cutover-app.env` (the passwords are in `juristid.env`, `juristid-migrate.env` and
   escrow). The release kit's next build declares the split state (`ops/kit/expected-state/`): the migrate plan line is
   `run --rm migrate …`.

## Stage 4: enforce (a later release or an env change)

`JURISTID_DB_ROLE_ENFORCE=1` in `juristid.env`, then the same five-service `up -d --no-deps` as stage 2. W059 becomes
`juristid.E059`: `web` refuses to start as anything but a least-privilege runtime, and `migrate` refuses a privileged
migration login. Check: `web` healthy; `$C logs web | grep -c E059` = 0. Undo: remove the line, same `up`.

## Administrative commands after the split

| Command | Before stage 2 | After stage 2 |
|---|---|---|
| `run --rm web python manage.py migrate` | migrates (as the superuser) | fails closed: «must be owner». Use `run --rm migrate …`; the release plan prints it once `juristid-migrate.env` exists |
| `run --rm migrate …` without `juristid-migrate.env` | STOP from `migrate-guard.sh`, exit 2, nothing run | same |
| `exec -T web python manage.py mcp_db_role --apply` / `mcp_writer_db_role --apply` | as today | refused **by name** before any SQL: «… this connection is juristid_app, not a superuser … Nothing was changed», with the path below |
| `mcp_db_role --print-sql` (no `--owner`) | grants as the connected superuser | refused: «juristid_app owns no table … Pass --owner juristid_owner» |
| re-asserting or re-keying an MCP role | `--apply --password-stdin` from `web` | `sed -n 's/^POSTGRES_PASSWORD=//p' $CFG/juristid-mcp.env \| $C run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --owner juristid_owner --password-stdin \| $SU -1` (the password only as its verifier); `mcp_writer_db_role` the same with `juristid-mcp-writer.env` |
| `database_roles --check` | exits 1 (the superuser's problems) | `OK` as `web` |
| `database_roles --apply-runtime-grants` | — | `run --rm migrate …`, after every `migrate` (the plan prints it) |
| `juristid-backup.sh`, `juristid-verify-backup.sh`, `juristid-restore.sh` | superuser over the local socket | unchanged (they default to `juristid` over the socket) |
| `production_status`, `deployment_readiness`, `nightly_outcome`, the monitor | as today | as today, as `juristid_app` (prototype step D: every worker and monitor command, no privilege refusal) |

## Backup and restore after the split

- **Backup**: unchanged. `juristid-backup.sh` dumps as `juristid` over the local socket. The dump carries the grants to
  `juristid_owner`, `juristid_app`, `juristid_migrator`, `juristid_backup`, the MCP roles and `juristid_verify`, but no
  role (roles are cluster-wide). `juristid_backup` (`pg_read_all_data`) produces the same table of contents (prototype E)
  and is available for an off-host reader; switching the nightly backup to it is not part of this cutover.
- **Restore into the existing cluster** (`juristid-restore.sh`): unchanged; the roles exist. Then
  `$C run --rm migrate python manage.py database_roles --apply-runtime-grants`.
- **Recovery onto a newly initialised cluster** (rehearsed: prototype E2 and R5, `devtools/db_roles_jit_proof.sh` step 4):
  1. Initialise with the superuser's password only: `$C --env-file $CFG/juristid-db-init.env up -d db`. **Never**
     `--env-file juristid.env` after the cutover: it would give the new superuser the runtime's password. (The user name
     cannot go wrong: the first-boot guard fixes it to `juristid`.)
  2. Roles before the restore (a dump carries none):
     `$C run --rm --no-deps -T web python manage.py database_roles --print-bootstrap-sql --passwords-stdin < <stage file from escrow> | $SU -1`,
     then `$SU -c "CREATE ROLE juristid_mcp LOGIN" -c "CREATE ROLE juristid_mcp_writer LOGIN"` (and `juristid_verify` if it
     existed). `juristid-restore.sh` refuses to start while any role the dump grants to is missing, and names it.
  3. `juristid-restore.sh` as today (superuser, one transaction).
  4. MCP roles re-asserted with `--owner juristid_owner --password-stdin` (table above); runtime grants as the migrator.
  5. `$C up -d`; `deployment_readiness` must say ready. **`jit`** (C1, proven): a database restored into an existing
     database loses `core/0002`'s `ALTER DATABASE … SET jit = off` (pg_restore without `--create` skips DATABASE PROPERTIES),
     and readiness then fails on exactly one subcheck, «PostgreSQL JIT is 'on' for this database». Production's `db` runs
     `postgres -c jit=off`, which supplies it server-wide: with it the restored database is ready, nothing else needed.
     Only a server started without that line needs `$SU -c "ALTER DATABASE juristid SET jit = off"`.

## Rollback

The rollback SQL is the same at every stage; what changes is who can still run it and what `juristid.env` must say after.

```
{ $C run --rm --no-deps -T web python manage.py database_roles --print-rollback-sql --previous-owner juristid
  $C run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --owner juristid
  $C run --rm --no-deps -T web python manage.py mcp_writer_db_role --print-sql --owner juristid
  $C run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --role juristid_verify --owner juristid  # if created
} | $SU -1
```

It moves every object back to `juristid`, revokes the runtime's grants and re-asserts the MCP roles with `juristid` as
grantor. The roles stay (drop them later with `DROP OWNED BY …; DROP ROLE …` once nothing uses them).

| Stage reached | Rollback | Rehearsal |
|---|---|---|
| **R1** stage 1 only | the SQL above; delete `juristid-migrate.env` (the plan returns to `run --rm web`). The app never noticed: it is still the superuser | prototype R1: the superuser app runs unchanged after stage 1, and after the rollback |
| **R2** after stage 2 | first restore `juristid.env.bak-w059-<date>` and `up -d --no-deps` the five services: service is back at once (the superuser's password is unchanged). Then R1 | R2: the previous env alone restores service before any SQL; after the SQL the runtime holds nothing |
| **R3** after stage 3 | the backup env file **no longer logs in** (rotated password). Service continues as `juristid_app` meanwhile, so there is no outage to fix in a hurry. Run the SQL through `$SU` (local socket, no password needed). Then edit `juristid.env` to `POSTGRES_USER=juristid` with the **rotated** password, read from escrow or `juristid-db-init.env` into the file by an editor, never echoed; `up -d --no-deps` the five services. If the `pg_hba` reject line was added, remove it first and reload | R3: the old password refused; the app with the old env refuses to start; the runtime keeps serving; rollback with the rotated credential; the app as the superuser with the rotated password |
| **R4** after a forward migration | reverse migrations are run **with the current image** before the code goes back (`run --rm migrate python manage.py migrate <app> <target>`: an image older than stage 0 has no `migrate-guard.sh` and ignores `POSTGRES_ASSUME_ROLE`). Then the SQL, then the older image as the superuser | R4: rollback SQL covers what the migrator created; the reverse migration (matters 0054) and forward again as the superuser |
| **R5** after recovery onto a new cluster | as R2/R3 on the recovered cluster (the same SQL) | R5 on a copy of the recovered database |

A **code-only rollback** after stage 2 to an older image is safe with the runtime role (no older release needs a privileged
operation at runtime), as long as its migrations were reversed first (R4).

## Connection limits and the test harness

Production limits are the role definitions above (`juristid_migrator` 4). The role prototype's full-suite run uses seven
parallel shards whose teardown flushes need the owner; run 3 hit «too many connections for role juristid_migrator» four
times. The harness now flushes through a test-only login, `juristid_test_flush`, in the migrator's shape with its own
allowance (`2 × shards + 2`), created and dropped by the prototype (step F). The migrator's production limit is not raised
to suit the test suite; the run records it unchanged.

## Evidence

| What | Where |
|---|---|
| C1: jit, direct | `_worklogs/tech-quality-r108/C/evidence/c1-jit-0bfb/steps.tsv` (KOCORP job 20261204-175519-0bfb): restored DB on a jit=on server fails readiness on the JIT line alone; the same DB passes with the server-wide jit=off; the role-split restore procedure passes as `juristid_app`; compose `db` command `['postgres', '-c', 'jit=off']` |
| C2–C4, end to end | `_worklogs/tech-quality-r108/C/evidence/` (the `roles-full` run of this branch): steps A–F, R1–R5, V |
| C2 compose | the CI container job «The database's resolved definition is unchanged, and migrate stays inactive» |
| Unit and guard tests | `tests/test_db_role_cutover.py`, `tests/test_database_roles.py`, the deployment guard tests |
