# 0021 — Deployment, backup and recovery on the Unraid host

- **Status:** Accepted
- **Date:** 2026-08-22
- **Supersedes in practice:** the deployment half of ADR 0008, which was written
  before a real deployment existed

## Context

ADR 0008 kept the hosting choice open and named Azure Container Apps as the
leaning. That decision is still open on paper. In fact the system has been
running on an Unraid host for weeks, holding the Chamber's twenty-year register,
and everything that decides whether that data survives — how it is deployed, how
it is backed up, what a restore does — was living in a README rather than in a
decision.

An audit of that arrangement found the gaps that matter are not exotic:

* the documented backup was `pg_dump | gzip > file`, whose exit status is
  gzip's, so a dump that died halfway produced a file that passed `gzip -t`;
* nothing said how to restore anything, on any host;
* evidence and the OneNote page XML were marked "back this up" with no
  procedure and no statement of how they stay consistent with a database dump
  taken separately;
* the deployment step was `git pull`, which deploys whatever `main` has become
  rather than what was reviewed;
* the running build's commit came from an environment variable a human had to
  remember to update;
* the tunnel — the only route in — ran `cloudflare/cloudflared:latest`;
* the existing backups sit on the same physical disk as the data they protect,
  and were being described as disaster recovery.

None of these is a subtle failure. All of them are the kind that is discovered
on the day they matter.

## Decision

### Deployment carries code and schema, never business data

A deployment applies migrations. It does not import the register, promote the
current register, apply an opinion archive, backfill owners or run a cutover.
Those write the Chamber's record, each has its own review gate, and none may
happen because a container restarted. Migrations stay a deliberate step and
never run at container start; a test asserts no service's start-up command can
reach either.

### A deployment targets a commit, not a branch

The deployment takes a full 40-character SHA and refuses an abbreviation: two
commits can share a prefix and the resolution is silent, and a branch name is
whatever that branch has become since somebody read it.

`scripts/deploy/juristid-deploy-preflight.sh` verifies the commit exists, that
it is ahead of what is running, that the checkout is clean, that the Compose
file resolves with no host port and a read-only corpus, that the environment
file exists at mode 600, and that there is room for a backup. It changes
nothing and prints the commands.

**An unexpectedly dirty checkout stops the deployment**, and the response is
never `git reset --hard` or `git clean`. Local changes on a production server
are evidence of something, and deleting them destroys the only record that it
happened.

### The image knows which commit it is

`GIT_SHA` is a build argument written into the image, and `APPLICATION_REVISION`
falls back to it. Three separate facts, kept separate: the **source revision**
answers what code this is, the **build stamp** answers when the image was made,
and the **image tag** is a name somebody chose. Only the first is a version, and
it is no longer something a person has to remember.

`manage.py deployment_readiness` refuses to call a real-data deployment ready
when the build cannot say what commit it came from.

### The image is built off the host (addendum, 2026-09-03)

The production image is built by `.github/workflows/release-image.yml`, for one
full commit SHA, on a GitHub runner — never on the Unraid host. The workflow
saves the image as `juristid-main-web-<sha12>.tar.gz` beside its `.sha256` and a
`release-manifest-<sha12>.txt`; the operator transfers the three, checks the
digest, and `docker load`s the archive, and only then does Compose resolve
`juristid-main-web:<sha12>` from the exported identity. The host's image
operations are `docker load` and `docker compose up`, and the replacement is
`up -d --no-build` so that the `build:` stanza CI still checks can never be
reached from the runbook by accident.

Why: the host's writable Docker storage is parity-backed through a USB
rotational disk, and BuildKit has died mid-build on it. A build that fails
halfway on the machine serving real data is not a place to learn anything.
Until this addendum the README and the preflight's printed plan still said
`docker compose … build`, contradicting the workflow; both now say the same
thing, and `tests/test_deployment_scripts.py` fails if either says build again.

### The migration plan is read before it is applied

`manage.py migration_plan` lists pending migrations and flags the operations
that are not purely additive — `RemoveField`, `DeleteModel`, `RenameField`,
`RenameModel`, `RunPython`, `RunSQL` — using Django's own migration executor
rather than grepping files.

This matters because of the deployment shape: the previous release keeps serving
while migrations run, so there is a window of **old application, new schema**.
That window is safe when migrations are additive and unsafe when they are not.
Rather than assume additivity, the plan says which it is, before it is applied.

**Additive means the previous release can read *and write* the new schema**
(2026-09-24, ENG-014). The list above judged by operation class alone, and so
called a NOT NULL `AddField` additive: Django applies a field's `default` itself
and drops it from the column afterwards, so the previous release's INSERT — which
does not name the new column — fails, in the window and after a code-only
rollback. The classifier now also flags a NOT NULL `AddField` with no
`db_default` on an existing table, an `AlterField` that changes the column (a
`choices`-only edit does not), `AddConstraint` and `RemoveConstraint`, and any
operation it does not know. Only an operation it can show to be safe is called
additive.

**When a migration is not additive, the deployment takes a maintenance window.**
Six users and an announced ten minutes is better than a silent compatibility
gamble, and this system has no architecture that would make zero downtime true.

### Four health questions, kept apart

| | Proves | Where |
| --- | --- | --- |
| Liveness | the process is up and its database answers | `/healthz`, the image HEALTHCHECK |
| Readiness | schema applied, mounts correct, configuration coherent | `manage.py deployment_readiness` |
| Restore fidelity | the canonical state is the one that was backed up | `manage.py recovery_fingerprint --compare` |
| Evidence integrity | the store and the database still describe each other | `manage.py check_evidence_integrity` |

The last two are the pair most likely to be treated as one, so the distinction
is written down here as well as in `RECOVERY.md`. A fingerprint comparison needs
an earlier fingerprint and answers "did everything come back"; it cannot see an
orphaned object, because an orphan was never in the fingerprint. The integrity
check needs nothing but the deployment and answers "is the live pair consistent
right now"; it cannot see that forty Matters are missing, because it has nothing
to compare against. A restore runs both, in that order.

Neither is scheduled by anything in this repository. The integrity check's
structural pass is cheap enough to be scheduled if the host ever gains a
decided scheduling mechanism; its `--verify-sha` pass reads every stored byte
and is a maintenance window, so it is asked for explicitly, never implied, and
must not appear in a healthcheck or a startup path
(`app/documents/integrity.py`).

Readiness is a command, not an endpoint, for two reasons: it loads the migration
graph and probes every mount, which has no business on a request path; and it
reports mount contracts, auth mode and PostgreSQL major, which a publicly
reachable endpoint has no reason to publish.

The readiness check probes the mounts by writing a file rather than by reading
permission bits, because `:ro` is a mount option the kernel enforces and
`os.access` knows nothing about it. That is how it can tell that the historical
corpus is genuinely read-only rather than merely intended to be.

### Backups produce a set, and a set is verifiable

`scripts/deploy/juristid-backup.sh` produces a database dump in PostgreSQL
**custom format**, a manifest of non-secret metadata, SHA-256 checksums, and two
append-only mirrors — evidence, and the OneNote page XML.

Custom format rather than `.sql.gz` for one reason above all: it removes the
pipeline. `pg_dump` compresses on its own, so there is no second process whose
success can stand in for the first one failing. It also makes
`pg_restore --list` possible, which is the difference between "this file
decompresses" and "this file contains the tables it should". Existing `.sql.gz`
backups remain restorable and are not invalidated.

The set is built under a `.partial` name and renamed only after it has been
written and checked, so a crash leaves something obviously incomplete rather
than something plausible.

**The backup script deletes nothing.** Since 23.12.2026 a separate script
deletes old sets (ADR 0267); until then no retention rule was agreed.

### The pool holds the bytes; the set holds the membership (addendum, 2026-09-12)

The two mirrors above are a shared, append-only **byte pool**. They are not a
description of any one set, and for a long time nothing else was one either — so
"restore this set" meant "copy the pool", which is the same thing only while
nothing has ever left the active tree.

The operational reset of 12.09.2026 made them different things. Active evidence
went to zero; the pool kept its 20 068 pre-reset objects, because these pools
never delete. The set taken that day is an accurate record of a deployment
holding no evidence at all, and restoring it would have produced an empty
register beside twenty thousand orphaned files — a state that has never existed.

So from **manifest version 3** each set carries one membership inventory per
pooled tree, `evidence.files0` and `legacy-source.files0`: the relative paths
that were active when the set was sealed, NUL-delimited and sorted, covered by
`SHA256SUMS`. Level 2 proves every path in them is still a regular file in the
pool and that their sizes total exactly what the set recorded; the restore
copies those paths and nothing else. The bytes still live once.

Three things this deliberately is not:

* **Not a per-set copy of the bytes.** 8 GB duplicated per set fills a disk
  without adding a recoverable byte, which is why the pool exists at all.
* **Not a reading of `empty_source_allowed_for`.** That field records that the
  operator passed `--allow-empty`, and a stale flag left in a runbook after the
  tree filled up again is recorded identically. It is an audit note about a
  flag; the inventory is a measurement of the tree.
* **Not `rsync --delete`.** Exact membership needs a target that holds nothing
  else, and the way to get one is to refuse and let the operator decide — not
  for a recovery script to delete files it did not put there.

Sets at version 1 or 2 record no membership and nothing can invent one for them
afterwards. They stay verifiable and restorable, with the pool-wide copy said
out loud; the one refused case is a pre-membership set whose own manifest shows
the empty-tree guard was relaxed, where the pool-wide copy is *known* to be
wrong rather than merely unproven.

### Database and evidence are made consistent by ordering

`pg_dump` is transactionally consistent with itself and with nothing else. This
system writes evidence bytes before the `DocumentVersion` row that describes them
commits, so a filesystem copy taken before the dump can lack an object whose row
the dump contains.

The mirrors are therefore synchronised **twice**, once before the dump and once
after. Any object whose row is in the dump had its bytes written before the dump
began, so one of the two passes holds it. The reverse — an object with no row —
is an orphan, which is harmless and already has a command.

The membership inventory is captured **between** the dump and the second pass,
which preserves the same argument from both sides: anything the dump refers to
existed before the dump began and is therefore named, and anything named is
present in the source when the second pass runs and is therefore in the pool.
Objects appearing after that moment may enter the pool and are simply not
members of this set — a pool with extras, never a set with gaps.

That argument, as first written, depended on evidence being append-only, and it
stopped being true with Kustuta teema (ADR 0096): a deletion removes a Teema's
rows and, straight after the commit, its objects; `prune_orphaned_evidence`
removes objects no row names. A deletion committing while the dump ran left its
rows in the dump and its objects out of an inventory read after it (ENG-114).
**Amended 2026-09-26:** membership is the union of a listing taken as the dump
begins — whose objects are copied into the pool before `pg_dump` starts — and
the listing taken after it, less objects that vanished before the dump began.
Every member must be in the pool before the set is sealed. Objects remain
immutable; the *pools* remain append-only; the *source tree* does not.

### Verification has three levels, and only the third means much

1. checksums and non-emptiness;
2. `pg_restore --list` finds the tables that should be there;
3. the set restores into a disposable database and the application reads the
   register back out of it.

Level 3 is the `recovery` job in CI, on synthetic data: seed, back up with the
production script, destroy the database and the storage trees, restore with the
production restore script, and require the canonical fingerprint — row counts,
evidence byte digests, page-XML digests, migration leaves — to match. Failure
injection runs beside it: a missing evidence mount, an absent destination, a
corrupted archive and a truncated archive must each fail loudly and leave
nothing that looks like a backup.

That proves the *procedure*. Nothing except restoring a particular production
set proves that set, and this repository never touches production.

### A restore refuses to destroy

`scripts/deploy/juristid-restore.sh` verifies the set before writing anything,
refuses a database that already holds tables, restores evidence with
`--ignore-existing` so it can never overwrite an object newer than the backup,
and stops at the first `pg_restore` error.

The refusal has no override flag. Restoring over live data replaces every row
written since the dump; if that is genuinely the intention, dropping the
database is a thing to do deliberately, at a prompt, with the runbook open.

### Storage classes decide the backup plan

Canonical (PostgreSQL, evidence, page XML) must be backed up. Rebuildable
(derivatives, the search projection) must not be mistaken for it and is rebuilt
after a restore. Source (the historical corpus) is authoritative read-only input
with its own recovery path. Secrets are never in a set at all.

`recovery_fingerprint` encodes this: canonical counts are compared, rebuildable
counts are reported and never compared, because a correct restore comes back
with an empty search projection.

### Nothing secret is ever in a backup

Not the environment file, not the database password, not the shared gate
password, not the tunnel credential, and not the manifest — which carries counts
and digests only, so a set is safe to copy elsewhere. `RECOVERY.md` states which
secrets must be restored and which may simply be regenerated; only the database
password is genuinely awkward, and even that is recoverable.

### The tunnel is pinned and waits for a working origin

`cloudflare/cloudflared` is pinned to a version tag with a written update
procedure, not `latest`: an unrelated `docker pull` must not be able to replace
the ingress of a real-data system. The tunnel now depends on `web` being
**healthy**, not merely started, so a deployment does not put 502s on the public
hostname while gunicorn boots.

Container health proves the tunnel process started and nothing more. The honest
verification that the public route works is external and manual, and
`RECOVERY.md` says so rather than adding a healthcheck that always passes.

### A local recovery copy is not disaster recovery

The backups described here protect against a bad deployment, a mistaken command,
a failed migration and a directory deleted by hand. They do not protect against
the disk, the host, the filesystem or the building, because they share it.

This ADR names the contract an off-host copy has to satisfy — different failure
boundary, the whole set, verified after arrival, written by a credential that
cannot delete, restorable by somebody who has lost the host, and rehearsed — and
does **not** choose a destination. That is an operations decision with cost and
custody implications, recorded in `docs/open-decisions.md`.

Until it exists, the honest statement is: protected against operator error,
**not** protected against loss of the host.

## Alternatives considered

**Migrations at container start.** Rejected, and it was already rejected. It
turns every restart into a schema change, including restarts nobody is watching.

**Restore automation that drops the database first.** Rejected. It would make
the dangerous case — restoring over data that was still good — the easy one.

**A scheduled backup on this host.** Not adopted here. Adding a cron entry means
editing a file generated from the Unraid flash drive, and getting that wrong
removes the host's own mover and parity jobs. The schedule is a decision to
design deliberately, not a line to add in passing.

**A cloud backup provider.** Not adopted. Choosing one is a management decision
about cost and custody, and inventing one in a repository is how a project
acquires a vendor nobody agreed to.

**Kubernetes, Terraform, Ansible, an external secrets manager.** Not adopted.
One small internal application on an existing host; explicit recoverability is
the objective and none of these advances it.

## Consequences

- A deployment takes longer to start and cannot be done from memory. That is the
  intent: the steps it adds are the backup and the two things that make a
  rollback possible.
- The repository can now make a stronger claim than "the commands look right":
  a synthetic set is created, destroyed and restored on every pull request, with
  evidence digests checked.
- The unresolved risk is named rather than papered over. Loss of the host is
  currently unrecoverable, and it is written where an operator will read it.

## Reversibility

High. The scripts are shell and the commands are read-only; the Compose changes
are a pinned tag, a build argument and a health condition. If the deployment
target ever moves to a managed platform, the storage-class distinctions and the
verification levels are the parts worth carrying over — the mechanics are not.
