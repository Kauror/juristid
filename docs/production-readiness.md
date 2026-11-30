# Production readiness — the gates, in order

Everything the product needs before and during a real-data production step, in
one place. It exists because the sequence was assembleable only from four ADRs
and a deployment README, and the person doing it at 19:00 on a Friday is exactly
the person who should not have to assemble it.

**This is a checklist, not a script, and deliberately so.** Each numbered gate
is a place a human decides whether to continue. A
`deploy-and-import-everything.sh` would remove precisely the review points that
make a consequential data operation safe (ADR 0022).

Nothing here is a new procedure. Every command below already exists and is
documented where it lives; this sequences them and says what each one proves.

**And it proves rather than reports.** What the real instance currently holds is
deliberately not written down here — the last section says how to ask it.

---

## 0. Before anything

| | Check | How |
| --- | --- | --- |
| 0.1 | The commit is reviewed and green | Enforced by `release-image.yml`, which builds only a commit on main's first-parent history whose own `ci.yml` run on main passed in every job — or, while that run is absent or still running (never over one that finished red), whose merged pull request's green run recorded exactly this commit's tree as tested (2026-10-02). `ci.yml` no longer runs on a push to main: it runs on pull requests, by hand, and on main only when `main-proof.yml` cannot prove the pull request's run tested the merge commit's tree, so the pull-request proof is the usual one; the preflight repeats the history half on the host (ENG-015). A PR's checks are not main's |
| 0.2 | The commit id is known and written down | Deploy a commit, never a branch (`scripts/deploy/juristid-deploy-preflight.sh`) |
| 0.3 | The migration plan has been read | `manage.py migration_plan`, from the target image, before applying rather than after |
| 0.4 | The running build is what you think it is | `manage.py deployment_readiness` |

## 1. Code and schema

Schema deployment is separate from every data operation below it, and stays
separate. A migration that lands with an import is a migration nobody can roll
back independently.

| | Step | Command |
| --- | --- | --- |
| 1.1 | Preflight | `scripts/deploy/juristid-deploy-preflight.sh` |
| 1.2 | Verify and load the off-host-built release image, then read its migration plan | `deploy/unraid-main/README.md` §"Deploying a release" |
| 1.3 | Back up, immediately before the schema moves | `scripts/deploy/juristid-backup.sh` |
| 1.4 | Migrate, then replace | the same README section, same exported identity |
| 1.5 | Post-flight | `manage.py deployment_readiness`, then the A–M browser list in the same README. **When the release manifest says `search_rebuild_required: YES`**, this first post-flight is `deployment_readiness --search-phase=pre-rebuild` |
| 1.5a | **If the release moves `INDEX_VERSION`** — one rebuild, then prove it | `manage.py rebuild_search_index`, then `manage.py check_search_integrity --full`, then the **final** `manage.py deployment_readiness` (no flag), which fails while any row is on an older version — `deploy/unraid-main/README.md` §11 |

**1.5a is not part of every release, and it is not optional on the ones it
belongs to.** The query chokepoint reads only rows carrying the current
`INDEX_VERSION`, so a release that changes it leaves the whole existing corpus
ineligible the moment it starts serving. Nothing converges that on its own: the
`searchindex` worker discharges `SearchRebuildDebt`, every row of which is
written by a *vocabulary edit*, and a deploy is not one — so the worker is
healthy, `check_search_freshness` is clear, and search answers nothing. All
three are true together and none of them is lying. `check_search_integrity`
distinguishes them, and any finding it reports stops the release — and since
ENG-142 so does the final `deployment_readiness`: it fails on search rows built
under an older `INDEX_VERSION` (or on Matters with no current row at all), so a
skipped rebuild cannot end the deployment green. Whether a release needs 1.5a is
no longer a matter of memory either: the release manifest states
`index_version: OLD -> NEW` and `search_rebuild_required: YES/NO`, derived from
the two commits by `scripts/ci/index_version_change.py`.

The build sits ahead of the backup on purpose: the migration plan is a question
about the *target* image, so that image has to exist before it can be asked, and
building one writes no business data and changes no schema. The backup does not
move with it — its value is being the last thing before the first command that
changes the database.

**A first deployment of the reference-data baseline sits inside step 1.** The
nine policy areas arrive with the migration at 1.4; the public institutions do
not, because they are operator-seeded reference data. Between the two,
`deployment_readiness` at 1.5 will refuse — correctly, the deployment really is
missing the vocabulary its features run on. Close the gap before calling the
deployment done:

| | Step | Command |
| --- | --- | --- |
| 1.6 | Read the reference-data plan | `manage.py reference_data plan` |
| 1.7 | Apply it, against the digest you just read | `manage.py reference_data apply --expect-plan-sha256 <digest>` |
| 1.8 | Confirm the baseline | `manage.py reference_data verify`, then `manage.py deployment_readiness` |

`plan` writes nothing. `apply` only ever adds a missing institution or a missing
reviewed alias — it never renames, retypes, merges or deactivates anything that
already exists, and refuses outright on any conflict (ADR 0029).

## 2. Backup — before any data change, not after

| | Check | How |
| --- | --- | --- |
| 2.1 | A fresh set exists | `scripts/deploy/juristid-backup.sh` |
| 2.2 | It is a set, not a directory of hopes | `scripts/deploy/juristid-verify-backup.sh --set DIR --level 2 --compose-file …` (level 1 is checksums only; level 2 also reads every data block of the dump to the end) |
| 2.3 | The evidence tree is in it | The backup refuses a data root with no evidence tree — that refusal is the check |
| 2.4 | The set says which objects are its own | Manifest version 3 and later writes `evidence.files0` / `legacy-source.files0`; level 2 proves every path in them is still in the shared pool |
| 2.5 | Canonical state is recorded | `manage.py recovery_fingerprint --skip-evidence-bytes`, its **stdout** redirected by the host shell into `/mnt/user/backups/juristid-main/fingerprints/fp-before-<operation>.json`. Never `--out` inside the container: `web` does not mount the backup root, and a relative path lands in the container's own layer. The copyable commands are `deploy/unraid-main/RECOVERY.md` §"Fingerprinting the live system" |
| 2.6 | Restore has been rehearsed | The CI "Backup and restore rehearsal" job, on every pull request (and on main when `main-proof.yml` dispatches `ci.yml`) — synthetic data, the procedure only. When a real production set was last restored is recorded in `deploy/unraid-main/RECOVERY.md`, not here. Neither is an off-host copy (`deploy/unraid-main/OFFHOST-BACKUP.md`) |

`evidence/` and `legacy-source/` under the backup root are a shared, append-only
**byte pool**, not a description of any one set: they hold every object that has
ever existed. What a set restores is its own membership inventory, which is why
2.4 is a separate row from 2.3 — a pool that is present says nothing about
whether *this* set's objects are (`deploy/unraid-main/RECOVERY.md`).

`recovery_fingerprint` covers **every** canonical holder of evidence bytes:
`DocumentVersion` and `OpinionArchiveBinary` alike, plus the legacy source tree
(`app/documents/references.py`). A restore that lost the opinion archive fails
the comparison rather than passing it.

## 3. Data operations — each one an explicit, separate decision

Every one of these has a plan phase that writes nothing and an apply phase that
commits. Run the plan, read the aggregate output, then decide. None of them is
implied by a deployment.

**Since ADR 0203 (2026-11-03) the operational register's source is Lovable.**
3.1–3.3 belong to the Excel-register era and are not run against the production
register: its Teemad are Lovable's topics (cohort `lovable-register`), and an
Excel import or cutover would write workbook data into it. The register's own
data operation is 3.11; its recurring comparison is `lovable_sync`, under the
host lock and in COMPARE mode
([ADR 0192](adr/0192-the-lovable-pilot-teemad-follow-lovable-nightly-one-way.md)).

| | Operation | Plan | Apply | Owner decides |
| --- | --- | --- | --- | --- |
| 3.1 | Register import (Excel era) | `import_legacy_register --dry-run` | `--apply --expect-plan-sha256 …` | The plan digest: workbook, mapping and contract bytes, every row decision and the rows it resolved to (ADR 0184) |
| 3.2 | Current portfolio | `final_register_cutover --snapshot <sha> --dry-run` | `--apply` | The snapshot digest must be in `REVIEWED_SNAPSHOT_SHA256` |
| 3.3 | Historical cutover | `historical_cutover_state --cutover-year 2026 --dry-run` | `--apply` | The cutover year is a reviewed constant |
| 3.4 | Opinion archive catalogue | `opinion_archive plan --opinions … --expect-archive-sha256 …` | `opinion_archive catalogue --expect-archive-sha256 …` (required, ADR 0184) | Archive digest |
| 3.5 | Opinion archive bytes | `opinion_archive materialize-plan` | `opinion_archive materialize` | Holding bytes is not filing them |
| 3.6 | Opinion canonical records | `opinion_archive plan` (same plan) | `opinion_archive apply` | Only automatic classes file themselves |
| 3.7 | Archive text and search | `opinion_archive_search status` | `extract-text`, then `rebuild` | Not blocked by any gate, and no longer performed by anything running on its own (ADR 0072). There is no scan state in front of a parser, and corpus-wide extraction is not a deployed service: draining this backlog is what took production's checkpoint `fsync` from 2.5 s to 155 s on 2026-09-10. Run `run_extraction_worker --once --limit N` deliberately, outside working hours, and watch the array; the rebuild after it remains a separate owner-decided operation |
| 3.8 | Second-pass proposals | `opinion_archive content-plan` | `content-apply` | Proposals only; nothing files (ADR 0023) |
| 3.10 | Counterparty coverage — diagnostic only | `reference_data coverage --expect-register-snapshot-sha256 <sha>` | *(none — it never writes)* | Whether the reviewed institutions resolve enough of the register to be worth a backfill decision |
| 3.11 | Lovable register replacement | `lovable_pilot replace --package P --step validate`, `plan`, `dry-run` | `--step apply` with `JURISTID_LOVABLE_PILOT=1` on that one-off container only, then `--step verify` and `lovable_sync enroll --cohort lovable-register` | Package and plan digests, operator intent and a named, verified backup set; site and MCP stopped for the window (ADR 0203 §1, §4) |

**3.4, 3.5 and 3.6 are three different acts, and the order is fixed.**
Cataloguing records what the archive holds; materialising holds the bytes;
applying decides whose letter it is. Run them as

> 3.4 catalogue → 3.5 materialise → 3.7 search → review → 3.6 apply

`opinion_archive catalogue` writes only `OpinionArchiveBatch`,
`OpinionArchiveItem`, `OpinionArchiveMetadata` and `OpinionMatchCandidate`. It
creates **no** Submission — not even for a proposal 3.6 would file without
asking anyone — and its report says `loodud arvamusi 0` rather than leaving that
to be inferred.

`opinion_archive apply` is unchanged and still does 3.4 and 3.6 together, which
is why 3.6's row names it. Use it for 3.6 *after* the review, not as the way to
reach 3.5: doing that files letters before anybody has read them.

Between 3.5 and 3.6 sits the part no command performs. The review queue asks
two questions since ADR 0181: who works it (`may_use_opinion_queue` — an
account acting as ADMINISTRATOR, unchanged) and whether they may read business
content (`may_read_business_content`). An ADMINISTRATOR without a business role
reads it only through an audited break-glass grant; without one the queue
answers 403 (`QUEUE_NEEDS_A_READER`). Behind the shared gate nobody acts as
ADMINISTRATOR — the persona list offers SPECIALIST and DEPARTMENT_HEAD only
(`PERSONA_ROLES`), and Haldus's verified administrator session grants no
business role (ADR 0186 §1) — so 3.4 and 3.5 can run on the current deployment
while 3.6 is still not reachable on it (ADR 0016, ADR 0019).

### A schema change to a derived table

Adding a column to `CurrentRegisterState` is a schema change whose *correct
values* come from a rebuild, not from a default. `opinion_sent_recorded`
(migration `legacy_import.0011`) is the worked example: it defaults to `False`,
and until the derived state is rebuilt from the approved snapshot every current
Matter reads as still being drafted.

The ordering that follows from that, and from the same rule for any future
derived column:

| | Step |
| --- | --- |
| 3.9.1 | Back up |
| 3.9.2 | Verify and load the target release image (built off-host) |
| 3.9.3 | Apply the migration with the target image |
| 3.9.4 | **Rebuild the derived state before the new web container serves traffic** — `final_register_cutover --snapshot <approved> --apply`, which is idempotent and, on an already-reconciled portfolio, performs ACTIVATE 0 / RETIRE 0 and only rewrites derived rows |
| 3.9.5 | Verify the derived table before exposing it: row count, CURRENT count, drafting count |
| 3.9.6 | Replace web and the intake reader |
| 3.9.7 | Verify the dashboard reads what the cutover reads |

Doing 3.9.6 before 3.9.4 shows every reader a wrong number for as long as it
takes to notice.

## 4. Verify — after every data operation

| | Check | Command |
| --- | --- | --- |
| 4.1 | Counts reconcile | the operation's own `status` / `verify` phase |
| 4.2 | Evidence is present and is what was hashed | `manage.py check_evidence_integrity --verify-sha` — every holder in `EVIDENCE_REFERENCES`: document versions and the opinion archive's letters |
| 4.3 | Nothing is holding bytes nobody references, and no DONE version lost its text | `manage.py prune_orphaned_evidence` (no `--delete`); for renders, `manage.py check_derivative_integrity` and `manage.py prune_orphaned_derivatives` (no `--delete`) |
| 4.4 | Search is complete, current and not stale | `manage.py check_search_integrity --full` — the default samples each kind's text; only `--full` recomputes every row and can prove "current" |
| 4.4a | Nothing is owed to the search index | `manage.py check_search_freshness` |
| 4.5 | Archive search matches what is held | `manage.py opinion_archive_search verify` |
| 4.6 | Era contracts still describe the workbook | `manage.py check_era_contracts` |
| 4.6a | No row breaks a rule the services keep | `manage.py check_domain_invariants` |
| 4.6b | The derived register state is what today's code would derive | `manage.py check_current_register_state` — a difference means a cutover rerun is owed (Excel era: since ADR 0203 that is an owner decision, never run against the Lovable register) |
| 4.7 | Canonical state changed the way the plan said | `manage.py recovery_fingerprint --compare /tmp/fp-before.json`, after the 2.5 file has been copied into the container on stdin (`exec -T web sh -c 'cat > /tmp/fp-before.json' < "$FP"`) — RECOVERY.md §"Fingerprinting the live system". A data operation exits non-zero by design; read the differences against its plan |
| 4.8 | It is usable | the A–M browser list in `deploy/unraid-main/README.md` |

`check_search_integrity` reports stale indexed text as well as missing rows.
Renaming an Organisation or a Tag changes what every record naming them
projects, and it still deliberately triggers no fan-out — but since ADR 0041 it
no longer triggers *nothing*: the rename records a durable obligation in its own
transaction and the `searchindex` service discharges it with a full rebuild,
built beside the index in use and swapped in whole (ADR 0118). `check_search_freshness` is the one-line question ("is anything owed,
and has it been owed too long"), and is the container's healthcheck.
`check_search_integrity` reports the same debt in context and consumes none of
it. If the debt is old, the first thing to check is whether
`run_search_refresh_worker` is running; `rebuild_search_index` remains the
manual answer and is always safe — and since ENG-085 it also clears the debt
rows that existed when it started, so freshness goes green with the index. Debt
recorded while it ran is left for the worker, and a failed rebuild clears
nothing.

### An optional roll-up: `production_status`

Several checks above are read-only questions about the **currently running**
application and database, and the procedure asks for them one after another.
`manage.py production_status` asks five of them in one go and prints one row
each, followed by three rows about the scheduled jobs — the nightly Lovable
synchronisation (ADR 0192), the wider Lovable observation (ADR 0201) and the
nightly register watch (ADR 0217: red when the newest run stopped before its end,
when no run finished in 30 hours, or when the last run read no register at all),
the register sweep, and — since r101 (audit r99 OPS-09) — the **nightly cycle**: the
newest finished cycle as `NightlyStepRecord` holds it, the same reading as Haldus →
Öised tsüklid. It is red for a failed, partial or wholly missing night (so the roll-up
no longer stays green through a night the cycle itself called a problem) and when a
step has been skipped on purpose for three recorded nights or more (OPS-08: the host
monitor's `status` check then warns once a day until the step runs again or the pause
is lifted). A step newly skipped on purpose after it ran is named in the row's detail
without failing it; before the first record the row is green `no record yet`. After a
problem night the row stays red until the next good night, also right after a deploy —
read its detail before deciding anything:

```
PRODUCTION STATUS

Deployment readiness      PASS
Search integrity          PASS
Search freshness          PASS
Era contracts             PASS
Archive projection        PASS
Lovable sync              PASS
Lovable observation       PASS
Register watch            PASS
Register sweep            PASS
Nightly cycle             PASS
Backup set (L2)           PASS

Overall                   PASS
```

Non-zero exit on any `FAIL`, and zero only when every included check passed.
`--detail` adds each failing row's aggregate count; `--json` emits the same
verdicts structured. It calls the same report functions the individual commands
call, rather than running them and reading their output.

**It reports and never repairs.** A failing row points at that check's own
command and that check's own documented remedy; nothing is migrated, rebuilt,
refreshed, retried or reconciled on the way, and the search-rebuild debt it
reports is never consumed (`app/core/production_status.py`).

**It is a convenience, not a gate.** The rows in §0–§4 remain authoritative, and
each of those commands says more than a single PASS can. `production_status`
does not replace any of them, and in particular not these:

| Not covered by `production_status` | Still its own gate |
| --- | --- |
| What the **target image** would do to this database | 0.3 — `migration_plan`, run from the image being deployed |
| The release artifact itself | §1 |
| The pre-deploy backup | §2 |
| `/healthz`, container and compose state | `deploy/unraid-main/README.md` |
| The post-deploy browser pass | 4.8 |
| Evidence bytes | 4.2 — `check_evidence_integrity`, deliberately excluded: even its structural pass probes the filesystem once per version |
| Any repair, rebuild or data operation | §3 and §5, each a separately authorized decision |

The first row is the one to keep hold of. `production_status` runs *inside the
image that is already deployed*, so it can only see the migrations that image
was built with — it describes the current application and database, and it is
not permission to skip the target-image preflight at 0.3.

## 5. Rollback

| | Situation | Answer |
| --- | --- | --- |
| 5.1 | The release is wrong | Redeploy the previous commit — `deploy/unraid-main/README.md` §"Rolling back" |
| 5.2 | A migration is wrong | Restore; a schema change is not undone by redeploying code. **A backward migrate across `matters.0049` drops Muu links** — every `Entry.url` and `EntryRevision.url` goes with the columns and does not come back when migrating forward (`deploy/unraid-main/RECOVERY.md` §"A backward migrate across `matters.0049`") |
| 5.3 | A data operation is wrong | Restore from the set taken at gate 2, then re-plan |
| 5.4 | Evidence is missing | `check_evidence_integrity` names the rows; restore the evidence tree |
| 5.5 | Search is wrong | Rebuild. It is derived, and rebuilding it is not a recovery event |

The distinction in 5.5 is the one worth internalising: **derived state is never
a reason to restore.** `REBUILDABLE_MODELS` in `app/core/deployment.py` is the
authoritative list — today `SearchDocument`, `SearchGeneration`,
`DocumentDerivative` and its `DocumentTextFragment` rows,
`OpinionArchiveSearchDocument`, `OpinionArchiveText` and `CurrentRegisterState`
— and it is what a restore comparison is allowed to find empty. A table that
CASCADEs from one of these is one of these; a test holds that rule, because the
fragments were once counted as canonical and a derivative rebuild read as lost
rows (ENG-118). Everything else is canonical until
somebody argues otherwise, which is the safe default rather than an assessment
of each table.

`OPERATIONAL_MODELS` beside it is a shorter list with a different meaning:
`SearchRebuildDebt`, the shared-gate throttle (`SharedGateThrottle`) and
unfinished Uus teema forms (`MatterIntakeSession`, `MatterIntakeFile`). Those
rows *are* restored — the dump has no table list — but their number is never
compared, because it says what the system owed itself, or who was mid-form, at
one instant rather than what the register holds. Without that, a restore taken
seconds after somebody renamed a Valdkond reported canonical divergence for a
queue that was about to empty itself (ADR 0041), and one mistyped gate password
did the same (ENG-118).

## Current state — read it from the instance, not from here

**This document is the procedure. It does not know what production holds.**
Every count, every "converged", every "blocked" is an observation with a date on
it, and a checked-in observation goes stale where nobody looks — the same reason
`APPLICATION_STAGE` is a label rather than a gate.

This section used to answer the question itself, under the heading *Where
production actually stands*. It was true of the instance it described and false
within weeks, and a later audit read it as present state and reopened work that
had already shipped. The observations are kept, dated, in
[`docs/production-snapshots/`](production-snapshots/) — historical evidence, not
authority.

So: for any deployment or data decision, current state is the output of the
relevant read-only check, run against the instance you are about to change, at
the time you are about to change it. This document already says which check
proves which property — nothing new is needed:

| Question | Where it is answered |
| --- | --- |
| What build is running, and is it healthy | 0.4 — `deployment_readiness` |
| What a migration would do | 0.3 — `migration_plan`, from the target image |
| What a data operation would change | 3.x — that operation's own plan / `--dry-run` |
| What the reference baseline holds | `reference_data verify` |
| Whether the last operation landed as planned | 4.x, and `recovery_fingerprint --compare` |

A plan phase writes nothing, so running one to find out where you are is always
safe, and is the answer to "is this still true?" for every row in §3.

Decisions that remain to be *made* are not state and do not live here either;
they are in [`docs/open-decisions.md`](open-decisions.md).
