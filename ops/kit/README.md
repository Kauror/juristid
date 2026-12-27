# ops/kit: the release kit, under version control

Until r108, each release kit was generated outside the repository (`mk108.py` and friends in `_worklogs/release-NNN/`).
Its shared gates were copied from kit to kit and never ran in CI. This directory moves the release-independent part into the
repository (technical quality review r108, MP-6 / OPS-05 / TQ-E-13), where the CI quality job tests it on every change.

Nothing here runs on the host by itself. A kit is generated with `build.sh`, copied to `$REL` and run by the operator, as before.

## Layout

| Path | What it is |
|---|---|
| `lib.sh` | The shared gates. Every function prints one line per finding and returns non-zero; the caller decides to STOP. |
| `d1-gates.sh` | The release-independent core of d1, in order: layout, window, host lock, checkout, write-once baseline, checkout move, exact identity, `migrate --plan`, MCP privilege shapes. A release's own payload pins run after it. |
| `d2-migrate.sh` | The release-independent migration core of d2 (PR #792): migrates by the **declared** database-role stage (`KIT_DB_ROLE_STAGE`: `superuser` through `web`, `split` through the `migrate` service), only after the catalogue and the host's `juristid-migrate.env` agree; in `split` re-asserts and verifies the runtime grants, confirms the runtime by its own login and the verifier's shape (`KIT_VERIFIER_ROLE`). Exit 2 on any STOP, so the release's swap never runs and the previous image keeps serving. |
| `host-lock-check.sh` | Read-only report on who holds `/tmp/juristid-host-lock`, and the owner-verified removal of a provably stale lock. |
| `expected-state/rNNN.state` | Shell-sourced; `build.sh` installs it as the kit's `expected-state.env` (the repository ignores `*.env` as secrets, and this file holds none). The **declared** production state a release expects: the MCP role shapes (sequences included), the declared `migrate --plan` preamble, the declared read-only skips and the timing table. `tests/test_ops_kit.py` holds it to the code. |
| `acceptance/` | `run_in_web.sh` streams a read-only check into the web container. It can use the verifier role (below). It also holds the r104 re-pinned checks and the persona prelude. |
| `build.sh` | Builds `kit-rNNN/`, `kit-rNNN.tar.gz` and its SHA256SUMS from these sources and a `release.env`, reproducibly. |
| `tests/run-tests.sh` | Every `lib.sh` function against synthetic states: shimmed `psql`, `git` and `docker`, a fixed clock, locks in a temp dir. |
| `tests/e2e-kit.sh` | Builds a kit and runs the **generated** `d1-gates.sh` against a fake host. It also reproduces both r108 d1 interruptions (below). |

Run the tests locally on Linux, or on the host:

```
bash ops/kit/tests/run-tests.sh && bash ops/kit/tests/e2e-kit.sh && python3 ops/kit/tests/test_r104_repinned.py
```

## The eleven requirements

| # | Requirement | Where |
|---|---|---|
| 1 | Exact revision and image identity | `kit_identity_check loaded|serving`. Requires a 40-hex revision and a `sha256:<64>` image id, never a short sha, a tag or a branch. Covers the checkout, the loaded image's id, the image's baked `/app/GIT_SHA`, and the serving container's image and revision. `build.sh` refuses a `release.env` without them. |
| 2 | Declared privilege shapes, sequences included | `kit_reader_shape`, `kit_writer_shape` and `kit_sequence_shape`, checked against `expected-state/*.state`. Sequence privileges are exact (both roles: none), and owning any public relation is a FAIL. |
| 3 | No frozen counts | Table counts come from the declaration, which a test derives from the migrated schema. Business counts may move only as the night's own records explain (`kit_growth_check`). |
| 4 | Read-only skips named by check | `kit_readonly_skips` matches each `SKIPPED-READONLY` against the declared list by name. `kit_verdict_summary` treats any other «SKIP…» form as a FAIL and never counts a skip as a pass. |
| 5 | Write-once baseline | `kit_record_once` writes to `$REL/d1.baseline/` (mode 444, with a sha256 MANIFEST) once, while PREVIOUS still runs. It is reused on every re-run and never re-observed from a moved state. |
| 6 | Machine-readable phase state | `kit_state_mark` appends to `$REL/STATE`. `kit_state_show` prints `FURTHEST AT PHASES NEXT MIGRATED SERVING` as KEY=VALUE lines. |
| 7 | Safe advice after an interruption | `kit_resume_advice` says what was done, what was not, and the one safe next step for each phase. `d1-gates.sh` prints it on every STOP. |
| 8 | Strict migrate-plan parsing | `kit_plan_block` accepts only Django's system-check preamble with the declared checks (`juristid.W059` with its message prefix and exactly one HINT), and refuses everything else. The plan is then compared with `KIT_EXPECTED_PLAN`. |
| 9 | Consistent timing | `kit_window_gate` uses ONE timing table (backup, cycle, quiet window, step durations, margin). The latest start of each step is derived from it, not hand-set. |
| 10 | Owner-verified stale-lock recovery | `host-lock-check.sh` is read-only by default. `--clear-if-stale --reason` moves the lock (never deletes it) only after five proofs, and logs the move. `kit_host_lock_guard` names the clear command and the minutes left before the 20:45 backup. `d1-gates.sh` releases its own lock on EVERY exit (memory: a STOP's lock made the 1.12 backup and cycle skip) and never removes another run's lock. |
| 11 | Reproducible kit generation | `build.sh` produces sorted entries with a fixed mtime (the source commit's time), owner 0/0, fixed modes and `gzip -n`. `VERSION` names the source, the declared state and the exact target, plus the sha256 of every file. `e2e-kit.sh` builds twice and compares the bytes. |

## The two r108 d1 interruptions (3.12), reproduced

- **d1 #1 (05:14Z).** `migrate --plan` printed the `juristid.W059` system-check preamble before the plan. The kit had not declared it, so d1 STOPped after the checkout had moved. `e2e-kit.sh` E3 replays this with an undeclared check: the run STOPs, the host lock is released, `STATE` says `NEXT=rerun-d1` and PREVIOUS still serves. A re-run with the real W059 output, which is now declared, PASSes from TARGET by reading the baseline.
- **d1 #2 (05:32Z).** The operator had moved `$REL/d1` aside, and the r107 hash record went with it. With the checkout no longer at r107, the record could not be taken again. E4 replays this:
  - Moving run logs aside is harmless now.
  - If the baseline is moved, the run STOPs before any gate, naming the path and saying «restore by copy, never move».
  - A copy restores it.
  - A baseline that is gone entirely STOPs with «the previous state cannot be observed again». It is never re-recorded from the moved state.

## Read-only, honestly (correction)

The r108 package and the performance report said that running the checks as a role without SUPERUSER, plus `default_transaction_read_only=on` (by `PGOPTIONS` or as a role setting), makes them read-only. **That is not enforcement.**
- `default_transaction_read_only` is a session default that any script can switch off (`SET default_transaction_read_only = off`).
- A transaction can declare itself `READ WRITE`.
- A script can open a new connection without the option.
- A NOSUPERUSER role that holds write privileges writes as soon as it does any of these.

`tests/test_ops_kit_verifier_role.py::test_dropping_superuser_alone_does_not_make_a_session_read_only` proves it on PostgreSQL. The session default is a useful first layer, because it turns an accidental write into an error. Only privileges make a role read-only.

### The verifier role (designed and tested synthetically; NOT created in production)

The verifier is a role in the MCP reader's shape, created the way an operator creates a role:

```
python manage.py mcp_db_role --apply --role juristid_verify --password-stdin
```

That gives SELECT on the public tables except the withheld ones (`KIT_READER_WITHHELD`), no privilege on any sequence, ownership of nothing, NOINHERIT and the reader's role settings. `run_in_web.sh` uses it when `KIT_VERIFY_ENV_FILE` points to a mode-600 file with `POSTGRES_USER` and `POSTGRES_PASSWORD`. The credentials travel on stdin only, never in argv or the container's environment. The streamed program switches every Django connection to the role, proves `current_user`, and then runs the write probe.

`tests/test_ops_kit_verifier_role.py` proves the four cases. In each, the refusal is a privilege error (42501), whatever the session does:

1. **A normal write:** UPDATE, INSERT, DELETE, and nextval() on a sequence, with the default switched off.
2. **`SET TRANSACTION READ WRITE`** followed by a write.
3. **A new connection opened by a script**, asking for `default_transaction_read_only=off`.
4. **A check that becomes write-dependent:** a fresh sign-in's session row, a cache row, `last_login`. It fails loudly. Unless the release declares it `SKIPPED-READONLY` by name, `kit_verdict_summary` then reports NOT ACCEPTED.

**Residual risks** (tested and documented, not closed):
- Once the session default is off, the verifier can create TEMP tables (TEMPORARY stays with PUBLIC, as `app/mcp_server/db_role.py` explains) and large objects (`lo_create`). Neither touches business data.
- Checks that read a withheld table (e.g. a persona resolved from `accounts_user`) cannot run as the verifier. They stay on the session-read-only path, or must be rewritten to read `accounts_user_mcp`.

**Activation is the owner's decision.** Creating `juristid_verify` in production belongs in the DB-role cutover window, together with the application role changes: [`deploy/unraid-main/DATABASE-ROLE-CUTOVER.md`](../../deploy/unraid-main/DATABASE-ROLE-CUTOVER.md) stage 1 step 5 creates it with `--owner juristid_owner` (after the split `web` cannot `--apply`), and its rollback re-asserts it. The role prototype (`devtools/db_roles_prototype.sh`, step V) rehearses both. Nothing creates it in production by itself.

## Deferred

- **SBOM.** Generating and verifying a runtime SBOM in the kit is deferred. The review produced one by hand (`sbom-runtime-c4beea3a.cdx.json`).
- **Porting the release-specific d1/d2 gates** (the payload pins, schema proofs, preflight and backup/swap) onto `lib.sh` is deferred. Until that is done, a release's `mk`-generated scripts call these functions after `d1-gates.sh`, and its d2 calls `d2-migrate.sh` after its verified backup and before its swap, in place of its own `migrate` line.
