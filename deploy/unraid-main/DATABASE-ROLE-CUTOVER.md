# Database-role cutover: maintenance procedure (juristid.W059, MP-4)

**Status: ready, not performed.** Nothing in this file has been run on the production host. Each stage is the owner's decision,
taken in its own window. Creating a role, changing `juristid.env`, running a migration as a new role or rotating a password in
production is not authorised by this document or by the pull request that adds it.

Today every Juristid process connects to PostgreSQL as `juristid`, the cluster's bootstrap superuser. A SQL mistake in the
request path is then one step from the database container's shell (`COPY … TO PROGRAM`, `pg_read_server_files`, `ALTER
SYSTEM`). The cutover moves the application to four roles ([`app/core/db_roles.py`](../../app/core/db_roles.py)):

| Role | Logs in | What it holds | Connection limit |
|---|---|---|---|
| `juristid_owner` | no | owns the database, schema `public`, every table, sequence, function and trigger | 0 |
| `juristid_migrator` | yes (`juristid-migrate.env`) | nothing of its own; NOINHERIT; exactly one membership, of the owner `WITH INHERIT FALSE, SET TRUE, ADMIN FALSE`, so it acts only after `SET ROLE juristid_owner` (Django `assume_role`, `POSTGRES_ASSUME_ROLE`) | 4 |
| `juristid_app` | yes (`juristid.env`) | SELECT, INSERT, UPDATE, DELETE on every table; USAGE, SELECT on sequences (never UPDATE: no `setval`); **SELECT only** on `django_migrations`; nothing else; NOINHERIT | 64 |
| `juristid_backup` | yes (optional) | `pg_read_all_data` | 2 |
| `juristid_verify` | yes (kit only, optional) | the MCP reader's shape: SELECT on public except the withheld tables, no sequence, owns nothing ([`ops/kit/README.md`](../../ops/kit/README.md) «The verifier role») | the reader's |
| `juristid` | only over the `db` container's local socket after stage 3 | bootstrap superuser, kept for maintenance | — |

`juristid_mcp` and `juristid_mcp_writer` keep their shapes; only their grantor changes to `juristid_owner`.

The tested design and its evidence: `_worklogs/tech-quality-r108/B/DATABASE-ROLE-HARDENING-PLAN.md` (proof runs 1–3) and
`_worklogs/tech-quality-r108/C/` (this package). Two rehearsals run every stage below:
[`devtools/db_roles_prototype.sh`](../../devtools/db_roles_prototype.sh) (plain PostgreSQL and the whole test suite as the
runtime; remote compute task `roles-full`) and [`devtools/db_roles_compose_e2e.sh`](../../devtools/db_roles_compose_e2e.sh) (the
production compose file, the release image, the `migrate` service, the release kit's d1/d2 and these exact commands, on a
disposable Docker host; workflow «Database-role cutover rehearsal»).

## Conventions

```
REPO=/mnt/user/appdata/juristid-main/repo
CFG=/mnt/user/appdata/juristid-main/config
C="docker compose -p juristid-main -f $REPO/deploy/unraid-main/compose.yml"
SU="docker exec -i juristid-main-db psql -X -v ON_ERROR_STOP=1 -U juristid -d juristid"
ROLESQL=$REPO/scripts/deploy/juristid-role-sql.sh
STAGE=$CFG/cutover-stage            # mkdir -m 700; holds every generated file of a stage; emptied by `$ROLESQL cleanup`
export JURISTID_IMAGE_TAG=<the serving release's tag>   # so `run --rm web …` is the serving image, never `local`
```

`$SU` is the bootstrap superuser over the `db` container's **local socket**: the image trusts it, so it needs no password,
before or after the rotation. No step below prints, echoes or puts a password on a command line. Passwords travel on stdin
from a mode-600 file and appear in SQL only as SCRAM-SHA-256 verifiers. Do not run bare `docker compose config` (it prints
`env_file` values; [`OPERATOR.md`](OPERATOR.md) «What must not reach the transcript»).

**Role SQL is generated completely, then applied as one transaction** ([`juristid-role-sql.sh`](../../scripts/deploy/juristid-role-sql.sh),
P3-01). No generator is piped into `psql` any more: a generator that died half-way used to hand psql a valid prefix, which
it committed.

- `$ROLESQL generate $STAGE/<name>.sql -- <generator command>` writes `<name>.sql.partial` (umask 077) and keeps it as
  `<name>.sql` only when the generator exited 0 **and** its last line is `-- juristid-sql: complete`, which every generator
  (`database_roles --print-*`, `mcp_db_role` / `mcp_writer_db_role --print-sql`) prints last. Otherwise nothing is kept and
  it exits 2. It refuses to overwrite an existing file.
- `$ROLESQL apply $STAGE/a.sql $STAGE/b.sql …` refuses unless every file is complete, then runs them **in order as one
  transaction** through `$SU` with `ON_ERROR_STOP`, `lock_timeout 5s` and `transaction_timeout 60s` (PostgreSQL 17+). Any
  failed statement rolls everything back; exit 2. It prints counts only.
- `$ROLESQL cleanup $STAGE` deletes the stage's `*.sql`, `*.sql.partial`, `*.pw` and `*.env`.

Every stage runs in a quiet window: not 20:40–23:30Z (backup at 20:45, nightly cycle), with the host lock held as for a
release ([`OPERATOR.md`](OPERATOR.md)), and released on every exit.

## What the code does before, during and after (stage 0)

Stage 0 is an ordinary release that carries this change. It changes nothing on the host's database or credentials:

- **Process roles.** Compose marks every application service in its own `environment:` (which no env file overrides):
  `JURISTID_PROCESS_ROLE=web` on `web`, `worker` on `intake-reader`, `searchindex`, `intake-sweeper`, `notifications`, `file-scanner`,
  `migrate` on the `migrate` service only. The preflight fails a `juristid.env` that names `JURISTID_PROCESS_ROLE`,
  `POSTGRES_ASSUME_ROLE` or `JURISTID_DB_BOOTSTRAP_PASSWORD`.
- **Identity states** ([`db_roles.role_state`](../../app/core/db_roles.py), P2-01). Each process judges its own connection:
  - *pre-cutover*: the bootstrap superuser, session = current user, not a designed role. The known, owner-tracked state:
    `juristid.W059` at start-up (the message the release kit declares), `database_roles --status` exit 0, no alert;
  - *split*: session **and** current user are exactly `juristid_app`, NOINHERIT, limit 64, exactly its grants (missing **or**
    extra, sequence UPDATE included) — nothing reported;
  - *migration*: only with `JURISTID_PROCESS_ROLE=migrate`: session exactly `juristid_migrator`, current user exactly
    `juristid_owner` after SET ROLE, the migrator exactly its attributes (login, NOINHERIT, limit 4, none of SUPERUSER /
    CREATEROLE / CREATEDB / BYPASSRLS / REPLICATION) and exactly one membership (the owner, inherit off, set on, admin
    off), the owner NOLOGIN with no attribute and no membership;
  - *drift*: anything else. `POSTGRES_ASSUME_ROLE` on any process that is not the migrate service is drift by itself: it
    exempts nothing. A process that claims `migrate` with any other identity is `juristid.E059` at once, enforced or not.
- **`migrate` service** ([`compose.yml`](compose.yml)): the release image behind profile `ops`, `restart: "no"`, entrypoint
  [`scripts/migrate-guard.sh`](../../scripts/migrate-guard.sh). `up` never starts it; `juristid-migrate.env` is
  `required: false`. The guard runs nothing (exit 2, a STOP line, no value printed) unless `JURISTID_PROCESS_ROLE=migrate`,
  `POSTGRES_USER` is exactly `juristid_migrator`, `POSTGRES_ASSUME_ROLE` exactly `juristid_owner`, **and** the database
  confirms the migration state (`database_roles --check`).
- **Release plan.** [`scripts/deploy/lib.sh`](../../scripts/deploy/lib.sh) `db_role_cutover_state` reads the database
  owner **and** `$CFG/juristid-migrate.env`; the file's presence alone decides nothing (P2-03):
  owner `juristid`, no file → `single`: today's `run --rm web python manage.py migrate`;
  owner `juristid_owner`, the file exactly `POSTGRES_USER=juristid_migrator`, `POSTGRES_ASSUME_ROLE=juristid_owner` and a
  password line → `split`: `run --rm migrate python manage.py migrate`, then `run --rm migrate python manage.py
  database_roles --apply-runtime-grants`; anything else → `inconsistent`: the plan prints `# STOP: no migration path is safe
  here` and no migration, and the preflight fails.
- **Release kit** ([`ops/kit/d2-migrate.sh`](../../ops/kit/d2-migrate.sh)). The kit's d1 `migrate --plan` runs through
  compose on `juristid-main-internal` with the host's `$CFG/juristid.env` (the r108 kit's inline command named a network
  and an env path that do not exist). d2-migrate migrates by the stage the release **declares** (`KIT_DB_ROLE_STAGE` in
  `ops/kit/expected-state/rNNN.state`: `superuser` until the owner's cutover, `split` after) and only after the catalogue
  and the host's migrator file agree with it; in `split` it re-asserts and verifies the runtime grants, confirms the runtime
  with the runtime's own login and, when declared (`KIT_VERIFIER_ROLE`), the verifier's shape. On any STOP the swap does
  not happen: the previous image keeps serving, and a migration already applied stays (additive).
- **Bootstrap password** (P2-02). `db` takes `POSTGRES_PASSWORD` from `${JURISTID_DB_BOOTSTRAP_PASSWORD:-}`, a variable only
  [`juristid-db-init.env`](juristid-db-init.env.example) sets. `--env-file juristid.env` can no longer initialise a
  cluster (the image refuses an empty superuser password), and the user name is the literal `juristid` (first-boot guard).
  On an existing cluster the image ignores the variable; db's resolved definition is the same as r108's (CI and the
  rehearsal compare `config --hash db`), so the release does not recreate `db`.
- **Monitoring** (P3-02). The monitor's daily tier asks `web` and the four workers, each in its own container, for
  `database_roles --status`: all pre-cutover → ok («known, owner-tracked W059»); all split → ok; any drift → CRIT naming the
  process and the first problem; a mix of split and pre-cutover → WARN (stage 2 half done); unreadable → WARN.
- **Exact grant verification**: `database_roles --apply-runtime-grants` rolls back unless every relation is owned by the
  owner and the runtime holds exactly its privileges.

Stage 0 check: `/healthz` revision; `$C exec -T web python manage.py database_roles --status` prints `STATE pre-cutover
login=juristid acting=juristid process=web` and exits 0; the monitor's `db-roles` line is ok; the release's d1/d2 PASS
(declared `superuser`, the W059 preamble).

## Stage 1: create and populate the roles (no interruption in a quiet window)

The application keeps running as the superuser, which bypasses every grant, so nothing it does changes.

0. **Quiet.** Read-only:
   `$SU -Atc "SELECT pid, usename, state, now() - xact_start FROM pg_stat_activity WHERE datname = 'juristid' AND state <> 'idle'"`.
   No `idle in transaction`, no transaction older than a few seconds. Optionally `$C stop intake-reader searchindex
   intake-sweeper notifications` for the minute this takes (start them after step 7).
1. **Backup.** `juristid-backup.sh`, then `juristid-verify-backup.sh --level 2`. Record the set name.
2. **Credentials and staging.** `mkdir -m 700 $STAGE`. Generate the passwords (`openssl rand -base64 33 | tr -d '/+='`, each
   straight into a file, never echoed): runtime, migrator, backup and (if the kit's verifier is wanted) verifier. Write, all
   mode 600, root:
   - `$CFG/juristid-migrate.env` from [`juristid-migrate.env.example`](juristid-migrate.env.example);
   - `$STAGE/cutover-stage.pw` with the lines `juristid_app <pw>`, `juristid_migrator <pw>`, `juristid_backup <pw>`;
   - `$STAGE/cutover-app.env` with `POSTGRES_USER=juristid_app` and its `POSTGRES_PASSWORD`;
   - `$CFG/juristid-verify.env` (optional) with `POSTGRES_USER=juristid_verify` and its password;
   - all of them into the secrets escrow (DR1-C) before step 4.
   `juristid-migrate.env` alone does not switch the plan any more (the owner must agree), but a file without the owner is
   `inconsistent`: write it in this window, not earlier.
3. **Catalogue before.** The `snapshot` query block of `devtools/db_roles_prototype.sh`, through `$SU`, into
   `$REL/cutover/catalog-before.txt`; and the `counts` query into `counts-before.txt`.
4. **Generate** (nothing changes yet; each line STOPs on an incomplete output):
   ```
   $ROLESQL generate $STAGE/bootstrap.sql -- $C run --rm --no-deps -T web python manage.py database_roles \
       --print-bootstrap-sql --previous-owner juristid --passwords-stdin < $STAGE/cutover-stage.pw
   $ROLESQL generate $STAGE/mcp.sql    -- $C run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --owner juristid_owner
   $ROLESQL generate $STAGE/writer.sql -- $C run --rm --no-deps -T web python manage.py mcp_writer_db_role --print-sql --owner juristid_owner
   # optional, the kit's verifier (ops/kit README), its password as a verifier only:
   sed -n 's/^POSTGRES_PASSWORD=//p' $CFG/juristid-verify.env | $ROLESQL generate $STAGE/verify.sql -- \
       $C run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --role juristid_verify --owner juristid_owner --password-stdin
   ```
   `grep -F -f <password file> $STAGE/*.sql` finds nothing: the files hold verifiers only.
5. **Apply**, one transaction, bounded: `$ROLESQL apply $STAGE/bootstrap.sql $STAGE/mcp.sql $STAGE/writer.sql [$STAGE/verify.sql]`.
   On any error nothing changed. Retry in a quieter moment; do not continue.
6. **Runtime grants as the migrator:** `$C --profile ops run --rm --no-deps -T migrate python manage.py database_roles
   --apply-runtime-grants`. The guard first confirms the migrator acting as the owner; the command verifies itself and rolls
   back on any gap.
7. **Checks** (each with its expected result):
   - `$SU -Atc` «relations in public owned by `juristid`» = 0; non-extension functions owned by `juristid` = 0; the database
     owner is `juristid_owner`;
   - `counts` identical to `counts-before.txt`; catalogue after into `catalog-after.txt`;
   - as the candidate runtime, without touching `juristid.env`:
     `docker run --rm --network juristid-main-internal --env-file $CFG/juristid.env --env-file $STAGE/cutover-app.env juristid-main-web:$JURISTID_IMAGE_TAG python manage.py database_roles --check`
     prints `STATE split login=juristid_app acting=juristid_app process=web` and `OK …`;
   - the migration identity: `$C --profile ops run --rm --no-deps -T --entrypoint python migrate manage.py database_roles
     --check` prints `STATE migration login=juristid_migrator acting=juristid_owner process=migrate`;
   - `$C exec -T mcp python manage.py check_mcp_server` and `$C exec -T mcp-writer python manage.py check_mcp_write_gateway`
     where they run (E047/E050 are evaluated there).
8. `$ROLESQL cleanup $STAGE` removes the generated SQL (keep `cutover-stage.pw` and `cutover-app.env` until stage 3: delete
   them by hand then, or let stage 3's cleanup take them).

If a check fails: **R1** below.

## Stage 2: switch the application to the runtime role (about one minute of interruption)

1. `cp -p $CFG/juristid.env $CFG/juristid.env.bak-w059-<date>`. In `juristid.env` set `POSTGRES_USER=juristid_app` and its
   `POSTGRES_PASSWORD` (from `$STAGE/cutover-app.env`, with an editor or `sed` reading stdin; mode stays 600).
2. `$C up -d --no-build --no-deps web intake-reader searchindex intake-sweeper notifications`, and `file-scanner` where the
   virus check runs. `db`, `tunnel` and the
   parsers (no database environment) are untouched; `mcp`/`mcp-writer` have their own env files and stay as they are.
3. **Checks:** `/healthz` 200 with the release revision; `web`'s start-up log has **no** W059 line any more;
   `pg_stat_activity` shows `juristid_app` sessions and no `juristid` sessions other than your psql; for each of the five
   services `docker exec juristid-main-<service> python manage.py database_roles --status` prints `STATE split
   login=juristid_app acting=juristid_app`; the monitor's `db-roles` line is ok («every application process is exactly
   juristid_app»); a gate sign-in, Teemad, a Teema, Minu töö; `docker exec juristid-main-web python manage.py
   nightly_outcome` succeeds.
4. **The next night:** the nightly cycle (Lovable, register watch, ECB) and the backup show no `permission denied`. The
   backup still runs as the superuser over the local socket (`juristid-backup.sh` defaults to `--db-user juristid`; never
   pass `juristid_app`).

Do not grant the runtime role `pg_read_all_stats`, although docs/adr/0257 names it for this step: the role check counts
any membership as drift, and once stage 4 enforces it the application would not start. Until that check is changed,
Haldus → «Andmebaasi ühendused» lists only the application's own open sessions.

If anything fails: **R2**.

## Stage 3: close the door (no interruption)

1. **Rotate the superuser password** through the local socket: `$SU -c '\password juristid'` (psql computes the verifier
   client-side and prompts twice; nothing reaches a log). The new password goes **only** into escrow and
   `$CFG/juristid-db-init.env` as `JURISTID_DB_BOOTSTRAP_PASSWORD=` ([`juristid-db-init.env.example`](juristid-db-init.env.example),
   mode 600). From now on no container's environment holds a superuser credential, and `juristid.env.bak-w059-<date>` **no
   longer logs in**.
2. Optional: `host all juristid all reject` before the `scram-sha-256` line of `pg_hba.conf`, then
   `$SU -c "SELECT pg_reload_conf()"`. The superuser is then reachable only through `docker exec`.
3. `$ROLESQL cleanup $STAGE` and `rmdir $STAGE` (the passwords are in `juristid.env`, `juristid-migrate.env` and escrow).
4. The next release's kit declares `KIT_DB_ROLE_STAGE=split` (and `KIT_VERIFIER_ROLE=juristid_verify` if it was created) in
   its reviewed `expected-state/rNNN.state`.

## Stage 4: enforce (a later release or an env change)

`JURISTID_DB_ROLE_ENFORCE=1` in `juristid.env`, then the same five-service `up -d --no-deps` as stage 2. W059 becomes
`juristid.E059`: `web` and the workers refuse to start as anything but exactly the runtime. (The migrate service is refused
at once in every stage when it is not the designed migration identity.) Check: every service healthy; `$C logs web | grep -c
E059` = 0. Undo: remove the line, same `up`.

## Ordinary releases after the split

The release's d1 plan reads `migrate --plan` as the runtime (SELECT on `django_migrations` is the runtime's; no W059
preamble any more). The release's d2 calls `d2-migrate.sh` after its verified backup and before its swap: migrate as the
migrator, re-assert and verify the grants, confirm the runtime, then the swap. Additive migrations need no extra step: the
new tables are created by the owner and the grants are re-asserted. If d2-migrate STOPs, nothing is swapped.

## Administrative commands after the split

| Command | Before stage 2 | After stage 2 |
|---|---|---|
| `run --rm web python manage.py migrate` | migrates (as the superuser) | fails closed: «must be owner». The release plan prints `run --rm migrate …` once the database and `juristid-migrate.env` both say split |
| `run --rm migrate …` without or with an incomplete `juristid-migrate.env` | STOP from `migrate-guard.sh`, exit 2, nothing run | same |
| `exec -T web python manage.py mcp_db_role --apply` / `mcp_writer_db_role --apply` | as today | refused **by name** before any SQL: «… this connection is juristid_app, not a superuser … Nothing was changed» |
| `mcp_db_role --print-sql` (no `--owner`) | grants as the connected superuser | refused: «juristid_app owns no table … Pass --owner juristid_owner» |
| re-asserting or re-keying an MCP role | `--apply --password-stdin` from `web` | `sed -n 's/^POSTGRES_PASSWORD=//p' $CFG/juristid-mcp.env \| $ROLESQL generate $STAGE/mcp.sql -- $C run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --owner juristid_owner --password-stdin`, then `$ROLESQL apply $STAGE/mcp.sql` and `$ROLESQL cleanup $STAGE`; `mcp_writer_db_role` the same with `juristid-mcp-writer.env` |
| `database_roles --status` | `STATE pre-cutover`, exit 0 | `STATE split`, exit 0; exit 1 on drift only |
| `database_roles --check` | exit 1 (not the runtime) | `OK` as `web`; `OK the migration process …` in the migrate service |
| `database_roles --apply-runtime-grants` | — | `run --rm migrate …`, after every `migrate` (the plan and d2-migrate run it) |
| `juristid-backup.sh`, `juristid-verify-backup.sh`, `juristid-restore.sh` | superuser over the local socket | unchanged (they default to `juristid` over the socket) |
| `production_status`, `deployment_readiness`, `nightly_outcome`, the monitor | as today | as today, as `juristid_app` |

## Backup and restore after the split

- **Backup**: unchanged. `juristid-backup.sh` dumps as `juristid` over the local socket. The dump carries the grants to
  `juristid_owner`, `juristid_app`, `juristid_migrator`, `juristid_backup`, the MCP roles and `juristid_verify`, but no
  role (roles are cluster-wide).
- **Restore into the existing cluster** (`juristid-restore.sh`): unchanged; the roles exist. Then
  `$C --profile ops run --rm --no-deps -T migrate python manage.py database_roles --apply-runtime-grants`.
- **Recovery onto a newly initialised cluster** (rehearsed: prototype E2/R5; compose rehearsal «E»):
  1. Initialise with the bootstrap-only file: `$C --env-file $CFG/juristid-db-init.env up -d db` (the superuser `juristid`
     with the **current**, i.e. rotated, password). `--env-file juristid.env` cannot initialise a cluster: the image refuses,
     because that file has no `JURISTID_DB_BOOTSTRAP_PASSWORD`. Afterwards `$C up -d --no-build db` without the file (the
     password is read only at initialisation).
  2. Roles before the restore (a dump carries none), generated then applied:
     `$ROLESQL generate $STAGE/roles.sql -- $C run --rm --no-deps -T web python manage.py database_roles --print-bootstrap-sql --passwords-stdin < <stage file from escrow>`;
     a file `$STAGE/mcp-roles.sql` with `CREATE ROLE juristid_mcp LOGIN;`, `CREATE ROLE juristid_mcp_writer LOGIN;` (and
     `juristid_verify` if it existed) and the marker line `-- juristid-sql: complete`; `$ROLESQL apply $STAGE/roles.sql
     $STAGE/mcp-roles.sql`. `juristid-restore.sh` refuses to start while any role the dump grants to is missing, and names it.
  3. `juristid-restore.sh --database-only` as today (superuser, one transaction).
  4. MCP roles and the verifier re-asserted with `--owner juristid_owner --password-stdin` (table above); runtime grants as
     the migrator; `$ROLESQL cleanup $STAGE`.
  5. `$C up -d`; every service `STATE split`; `deployment_readiness` must say ready. **`jit`** (C1, proven): a database
     restored into an existing database loses `core/0002`'s `ALTER DATABASE … SET jit = off`; production's `db` runs
     `postgres -c jit=off`, which supplies it server-wide. Only a server started without that line needs `$SU -c "ALTER
     DATABASE juristid SET jit = off"`.

## Rollback

Four separate things, each its own decision (P2-04):

1. **Code rollback (image).** The ordinary release rollback: `JURISTID_IMAGE_TAG=<previous>`, `up -d --no-build --no-deps`
   the five services. **No migration is reversed and nothing in the database changes.** Additive schema stays applied: the
   previous image runs on the expanded schema, as every release since r103 has assumed. The role state is untouched: after
   the split the previous image keeps connecting as `juristid_app`, and the grants re-asserted for the new tables still
   hold (rehearsed: compose rehearsal «C», business and revision evidence identical). A previous image older than stage 0
   lacks the identity checks and the guard; that does not weaken the database's own refusals.
2. **Role rollback** (R1–R5 below). Independent of the image. It moves ownership back to `juristid` and empties the runtime;
   it does not touch the schema or the data.
3. **Schema reversal** is exceptional. It needs the owner's explicit approval for the named migration, with its own reason,
   and is never part of a code or role rollback. **0055 is never reversed.**
4. **Database restore** from a backup set is a separate owner decision (`juristid-restore.sh`), never a rollback step.

### Role rollback

The SQL is the same at every stage; what changes is who can still run it and what `juristid.env` must say after. Generate,
then apply as one transaction:

```
mkdir -m 700 $STAGE
$ROLESQL generate $STAGE/rb-roles.sql  -- $C run --rm --no-deps -T web python manage.py database_roles --print-rollback-sql --previous-owner juristid
$ROLESQL generate $STAGE/rb-mcp.sql    -- $C run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --owner juristid
$ROLESQL generate $STAGE/rb-writer.sql -- $C run --rm --no-deps -T web python manage.py mcp_writer_db_role --print-sql --owner juristid
$ROLESQL generate $STAGE/rb-verify.sql -- $C run --rm --no-deps -T web python manage.py mcp_db_role --print-sql --role juristid_verify --owner juristid  # if created
$ROLESQL apply $STAGE/rb-roles.sql $STAGE/rb-mcp.sql $STAGE/rb-writer.sql [$STAGE/rb-verify.sql]
$ROLESQL cleanup $STAGE
```

It moves every object back to `juristid`, revokes the runtime's grants and re-asserts the MCP roles with `juristid` as
grantor. The roles stay (drop them later with `DROP OWNED BY …; DROP ROLE …` once nothing uses them). Then **delete
`$CFG/juristid-migrate.env`**: owner `juristid` with the file present is `inconsistent` and stops the next release.

| Stage reached | Role rollback | Rehearsal |
|---|---|---|
| **R1** stage 1 only | the SQL above; delete `juristid-migrate.env`. The app never noticed: it is still the superuser | prototype R1 |
| **R2** after stage 2 | first restore `juristid.env.bak-w059-<date>` and `up -d --no-deps` the five services: service is back at once (the superuser's password is unchanged). Then R1 | prototype R2 |
| **R3** after stage 3 | the backup env file **no longer logs in** (rotated password); service continues as `juristid_app` meanwhile. If the `pg_hba` reject line was added, remove it and reload first. Run the SQL through `$SU` (local socket). Then edit `juristid.env` to `POSTGRES_USER=juristid` with the **rotated** password (from escrow or `juristid-db-init.env`, by an editor, never echoed), remove `JURISTID_DB_ROLE_ENFORCE`; `up -d --no-deps` the five services; delete `juristid-migrate.env` | prototype R3; compose rehearsal «RB» (after rotation and the reject line, on a recovered cluster) |
| **R4** after an additive migration | as R2/R3. The migration stays applied: the rollback SQL moves what the owner created to `juristid` like everything else | prototype R4; compose rehearsal «R»+«RB» |
| **R5** after recovery onto a new cluster | as R3 on the recovered cluster | prototype R5; compose rehearsal «E»+«RB» |

Check after any role rollback: every service `STATE pre-cutover login=juristid`, the monitor ok, the database owner
`juristid`, the runtime holds nothing, the kit declares `superuser` again.

## Connection limits and the test harness

Production limits are the role definitions above (`juristid_migrator` 4). The role prototype's full-suite run uses seven
parallel shards whose teardown flushes need the owner. The harness flushes through a test-only login,
`juristid_test_flush`, in the migrator's shape with its own allowance (`2 × shards + 2`), created and dropped by the
prototype (step F). The migrator's production limit is not raised to suit the test suite.

## Evidence

| What | Where |
|---|---|
| C1: jit, direct | `_worklogs/tech-quality-r108/C/evidence/c1-jit-0bfb/steps.tsv` (remote compute job 20261204-175519-0bfb) |
| Prototype, end to end | `_worklogs/tech-quality-r108/C/evidence/` (`roles-full`): steps A–F, R1–R5, V, the suite as the runtime |
| Compose rehearsal | workflow «Database-role cutover rehearsal» artifact `db-role-cutover-e2e` (`steps.tsv`, one log per step): P, S0–S3, R, C, E, RB, secrets |
| Real-login identity tests | `tests/test_db_role_identity.py` (positive controls, negative controls 1–7, the command and the guard in separate processes) |
| Unit and guard tests | `tests/test_db_role_cutover.py`, `tests/test_database_roles.py`, `tests/test_ops_kit*.py`, `ops/kit/tests/` |
