"""What a deployment can be asked about itself, without changing anything.

Three questions an operator has to answer around every release, and one they
have to answer after a restore:

* **What is this database about to be asked to do?** — the migration plan, read
  before it is applied rather than after (`manage.py migration_plan`).
* **Does the code now running match the database and the storage under it?** —
  the readiness check that fails closed when it does not
  (`manage.py deployment_readiness`).
* **Is the canonical state still the canonical state?** — the fingerprint a
  restore is measured against (`manage.py recovery_fingerprint`).

Everything here is read-only. Nothing in this module migrates, writes evidence
or applies business data: a deployment carries code and schema, and every
consequential write to the register stays a separate reviewed command
(docs/adr/0022).

Django's own migration APIs answer the migration questions. Grepping migration
files for `RemoveField` would be a guess about something the loader already
knows exactly, squashes and replacements included.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from django.apps import apps
from django.conf import settings
from django.db import connection, migrations
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.state import ProjectState
from django.db.models import NOT_PROVIDED, Field

# --------------------------------------------------------------------------
# Migrations
# --------------------------------------------------------------------------

#: Operations whose forward direction removes or rewrites something, mapped to
#: what an operator needs to have decided before running them. An operator
#: safety gate, not a substitute for reading the migration: it says "somebody
#: must have thought about this", not "this is safe".
#:
#: "Additive" means the release still serving keeps working against the new
#: schema — it can **read and write** it. That is the property that matters,
#: twice: the deployment sequence leaves the old web process serving while
#: migrations run, and the documented rollback after an additive release is a
#: code-only one (deploy/unraid-main/RECOVERY.md). Reading is not enough: an
#: INSERT from code that has never heard of a NOT NULL column fails just as
#: surely as a SELECT of a dropped one (ENG-014).
#:
#: Three kinds of risk. The first four change the shape of data that already
#: exists; the two constraint operations change what the database accepts or
#: stops guaranteeing; the last two run arbitrary code with the whole database
#: in reach.
CONSEQUENTIAL_OPERATIONS: dict[str, str] = {
    "RemoveField": "drops a column; the release still serving may yet select it",
    "DeleteModel": "drops a table; nothing rolls that back but a restore",
    "RenameField": "the old and the new name never both exist",
    "RenameModel": "the old and the new table never both exist",
    "AddConstraint": (
        "the database starts refusing rows it accepted; the release still serving "
        "may write one, and existing rows must already satisfy it"
    ),
    "RemoveConstraint": (
        "the database stops guaranteeing something; rows written from now on may "
        "break what the release still serving, or a rollback to it, assumes"
    ),
    # `app.core.index_operations`: the same two, with a concurrent build. The
    # lock differs; what the database guarantees afterwards does not.
    "AddUniqueIndexConstraintConcurrentlyWhenPossible": (
        "the database starts refusing rows it accepted; the release still serving "
        "may write one, and existing rows must already satisfy it"
    ),
    "RemoveUniqueIndexConstraintConcurrentlyWhenPossible": (
        "the database stops guaranteeing something; rows written from now on may "
        "break what the release still serving, or a rollback to it, assumes"
    ),
    "RunPython": "arbitrary code with the whole database in reach",
    "RunSQL": "arbitrary SQL with the whole database in reach",
}

#: Operations the release still serving survives by construction: a new table
#: it never touches, an index, an extension, or state Django keeps for itself.
#: Anything neither here, in `CONSEQUENTIAL_OPERATIONS` nor judged field by
#: field below is flagged as unclassified — an operation this gate has never
#: seen is not evidence of safety.
ADDITIVE_OPERATIONS: frozenset[str] = frozenset(
    {
        "CreateModel",
        "AddIndex",
        "RemoveIndex",
        "RenameIndex",
        "AddIndexConcurrently",
        "RemoveIndexConcurrently",
        # `app.core.index_operations`: the two above, built plainly only inside
        # a transaction, which the release's migrate step never is.
        "AddIndexConcurrentlyWhenPossible",
        "RemoveIndexConcurrentlyWhenPossible",
        "AlterModelOptions",
        "AlterModelManagers",
        "CreateExtension",
        "TrigramExtension",
        "UnaccentExtension",
        "BtreeGinExtension",
        "BtreeGistExtension",
        "CITextExtension",
        "CryptoExtension",
        "HStoreExtension",
    }
)

UNCLASSIFIED = "not an operation this gate knows; read it before deciding it is safe"


@dataclass(frozen=True)
class PlannedMigration:
    """One migration this process would apply, and why it may need a decision."""

    app_label: str
    name: str
    #: ``operation class name -> why it is consequential``. Empty when the
    #: migration is purely additive.
    consequential: dict[str, str]

    @property
    def label(self) -> str:
        return f"{self.app_label}.{self.name}"

    @property
    def is_additive(self) -> bool:
        return not self.consequential


@dataclass(frozen=True)
class MigrationState:
    """The relationship between the code in this process and its database."""

    #: On disk and not applied. Non-empty means new code, old schema.
    pending: tuple[PlannedMigration, ...]
    #: Applied and not on disk. Non-empty means old code, new schema — the
    #: rollback case, and the one that is invisible unless asked for.
    unknown: tuple[str, ...]
    #: The leaf of every migrated app *on disk*: where this code would migrate
    #: the database to. A statement about the code, not about the database —
    #: `deployment_readiness` reports it beside `pending`.
    leaves: tuple[str, ...]
    #: The last *applied* migration of every migrated app: what the database's
    #: schema actually is. This is what `recovery_fingerprint` records and
    #: compares (ENG-116). The on-disk leaves passed a restore with a migration
    #: missing, because they describe the code in the process rather than the
    #: rows in `django_migrations`, and they would fail a correct restore onto a
    #: newer build for the opposite reason.
    applied_leaves: tuple[str, ...] = ()

    @property
    def is_consistent(self) -> bool:
        return not self.pending and not self.unknown

    @property
    def consequential(self) -> tuple[PlannedMigration, ...]:
        return tuple(migration for migration in self.pending if not migration.is_additive)


def consequential_operations(
    migration: Any, *, state: ProjectState | None = None
) -> dict[str, str]:
    """Which of a migration's operations are not purely additive, and why.

    Separate from the plan so it can be exercised against a hand-built migration
    rather than against whatever the repository happens to contain today.

    Two operations cannot be judged by their class name, because whether the
    release still serving survives them depends on the field (ENG-014):

    * **AddField** is additive when old code can still INSERT without knowing the
      column: it is nullable, the *database* supplies a default (`db_default` —
      Django's `default` is applied by Django and dropped from the column
      afterwards, so the old release's INSERT gets no value), it is generated by
      the database, it is a many-to-many join table, or the table is new in this
      same migration.
    * **AlterField** is additive only when the column does not change — a
      `choices` or `verbose_name` edit, which is most of them here. Telling the
      two apart needs the field as it was, so ``state`` is the project state
      *before* this migration. Without one it cannot be told, and is flagged.
    """
    found: dict[str, list[str]] = {}
    created: set[str] = set()
    state = state.clone() if state is not None else None
    for operation in migration.operations:
        name = type(operation).__name__
        why = _why_consequential(operation, migration.app_label, created, state)
        if why:
            found.setdefault(name, [])
            if why not in found[name]:
                found[name].append(why)
        if isinstance(operation, migrations.CreateModel):
            created.add(operation.name_lower)
        if state is not None:
            operation.state_forwards(migration.app_label, state)
    return {name: "; ".join(reasons) for name, reasons in found.items()}


def _why_consequential(
    operation: Any, app_label: str, created: set[str], state: ProjectState | None
) -> str:
    name = type(operation).__name__
    if isinstance(operation, migrations.AddField):
        return _why_add_field(operation, created)
    if isinstance(operation, migrations.AlterField):
        return _why_alter_field(operation, app_label, created, state)
    if name in CONSEQUENTIAL_OPERATIONS:
        return CONSEQUENTIAL_OPERATIONS[name]
    if name in ADDITIVE_OPERATIONS:
        return ""
    return UNCLASSIFIED


def _why_add_field(operation: migrations.AddField, created: set[str]) -> str:
    field = operation.field
    if (
        operation.model_name_lower in created
        or field.many_to_many
        or field.null
        or field.db_default is not NOT_PROVIDED
        or getattr(field, "generated", False)
    ):
        return ""
    return (
        f"adds NOT NULL {operation.model_name_lower}.{operation.name} with no database "
        "default; the release still serving cannot insert a row without it, while it "
        "serves or after a code-only rollback"
    )


def _why_alter_field(
    operation: migrations.AlterField,
    app_label: str,
    created: set[str],
    state: ProjectState | None,
) -> str:
    column = f"{operation.model_name_lower}.{operation.name}"
    if operation.model_name_lower in created:
        return ""
    before = None
    if state is not None:
        model = state.models.get((app_label, operation.model_name_lower))
        before = model.fields.get(operation.name) if model is not None else None
    if before is None:
        return (
            f"alters {column}, and whether the column changes cannot be told without "
            "the state before it"
        )
    if not _changes_the_column(before, operation.field):
        if before.is_relation and _index_changes(before, operation.field):
            return (
                f"changes the index of foreign key {column}: Django drops and re-adds the "
                "foreign-key constraint to do it, which validates every row while holding "
                "SHARE ROW EXCLUSIVE on the referenced table (writes there wait); decide when "
                "the table is large"
            )
        return ""
    return (
        f"alters the {column} column; the release still serving may write what the "
        "new definition refuses"
    )


def _index_changes(before: Field, after: Field) -> bool:
    return bool(before.deconstruct()[3].get("db_index", True)) != bool(
        after.deconstruct()[3].get("db_index", True)
    )


def _changes_the_column(before: Field, after: Field) -> bool:
    """Whether the database would see a difference between two definitions.

    Django's own rule, from the public half of it: compare the deconstructed
    fields without the attributes Django says never reach the schema
    (`Field.non_db_attrs` — choices, help text, verbose name and the like).
    `db_column` is one of those only in the sense that it does not change the
    column's type; a different name is a different column, so it is compared.
    """
    _, before_path, before_args, before_kwargs = before.deconstruct()
    _, after_path, after_args, after_kwargs = after.deconstruct()
    if before_kwargs.get("db_column") != after_kwargs.get("db_column"):
        return True
    # An index is not the column: `db_index` adds or drops one (and its `_like`
    # companion), which is what `AddIndex`/`RemoveIndex` do, additive above. A
    # `unique` change is a constraint and is still compared (audit A-28). On a
    # foreign key the lock is another matter: `_why_alter_field` flags it.
    before_kwargs.pop("db_index", None)
    after_kwargs.pop("db_index", None)
    for attr in before.non_db_attrs:
        before_kwargs.pop(attr, None)
    for attr in after.non_db_attrs:
        after_kwargs.pop(attr, None)
    return (before_path, before_args, before_kwargs) != (after_path, after_args, after_kwargs)


def migration_state() -> MigrationState:
    """Ask Django what it would do, without doing any of it."""
    executor = MigrationExecutor(connection)
    loader = executor.loader
    targets = loader.graph.leaf_nodes()

    pending: list[PlannedMigration] = []
    for migration, backwards in executor.migration_plan(targets):
        if backwards:  # pragma: no cover - a forward plan never contains these
            continue
        before = loader.project_state((migration.app_label, migration.name), at_end=False)
        pending.append(
            PlannedMigration(
                app_label=migration.app_label,
                name=migration.name,
                consequential=consequential_operations(migration, state=before),
            )
        )

    # Applied rows for apps this code still migrates, minus what is on disk.
    # Restricted to `migrated_apps` on purpose: an app removed from
    # INSTALLED_APPS leaves its applied rows behind for ever, and reporting
    # those as "the database is ahead of the code" would cry wolf permanently.
    on_disk = set(loader.disk_migrations)
    replaced = {
        target for replacement in loader.replacements.values() for target in replacement.replaces
    }
    unknown = tuple(
        sorted(
            f"{app_label}.{name}"
            for app_label, name in loader.applied_migrations
            if app_label in loader.migrated_apps
            and (app_label, name) not in on_disk
            and (app_label, name) not in replaced
        )
    )

    leaves = tuple(sorted(f"{app_label}.{name}" for app_label, name in targets))
    return MigrationState(
        pending=tuple(pending),
        unknown=unknown,
        leaves=leaves,
        applied_leaves=_applied_leaves(loader, unknown),
    )


def _applied_leaves(loader: Any, unknown: tuple[str, ...]) -> tuple[str, ...]:
    """The last applied migration of every migrated app, read from the database.

    An applied node is a leaf of the applied set when none of its children *in
    the same app* is applied. Children in other apps are other apps' migrations
    that depend on this one (`matters.0001` on `auth.0012`), and counting them
    would make almost no app have a leaf at all.

    Rows the code does not know (`unknown` — a database ahead of the code) are
    part of what the schema is, so they are named too: two databases that
    differ only there are different schemas.
    """
    graph = loader.graph
    applied = {
        key
        for key in loader.applied_migrations
        if key[0] in loader.migrated_apps and key in graph.nodes
    }
    applied_leaves = {
        f"{app_label}.{name}"
        for app_label, name in applied
        if not any(
            child.key[0] == app_label and child.key in applied
            for child in graph.node_map[(app_label, name)].children
        )
    }
    return tuple(sorted(applied_leaves | set(unknown)))


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

#: What a storage class means for recovery. Canonical material must be backed
#: up; rebuildable material must never be mistaken for it; source material is
#: authoritative input and must not be writable.
CANONICAL = "canonical — must be backed up"
REBUILDABLE = "rebuildable — needs no canonical backup"
SOURCE = "source — authoritative input, read-only"


@dataclass(frozen=True)
class StorageRoot:
    """One storage class, and whether the deployment mounted it as intended."""

    name: str
    path: Path
    kind: str
    exists: bool
    writable: bool
    #: The mount contract this class is supposed to satisfy.
    must_be_writable: bool

    @property
    def problem(self) -> str:
        if not self.exists:
            return f"{self.name} ({self.path}) does not exist"
        if self.must_be_writable and not self.writable:
            return f"{self.name} ({self.path}) is not writable by this process"
        if not self.must_be_writable and self.writable:
            return (
                f"{self.name} ({self.path}) is writable; the historical corpus is "
                "authoritative input and belongs on a read-only mount"
            )
        return ""


def _is_writable(path: Path) -> bool:
    """Probe the mount rather than believe the code that reads it.

    `:ro` is enforced by the kernel, so this answers a question the Compose
    test cannot: whether the mount the container actually got is the mount the
    file describes. A probe file rather than `os.access`, because `os.access`
    reports permission bits and knows nothing about mount options.
    """
    probe = path / ".juristid-write-probe"
    try:
        with probe.open("wb"):
            pass
    except OSError:
        return False
    try:
        probe.unlink()
    except OSError:  # pragma: no cover - written but not removable
        pass
    return True


def storage_roots() -> tuple[StorageRoot, ...]:
    """Every storage class this deployment depends on, and its mount contract."""
    declared: list[tuple[str, Path | str, str, bool]] = [
        ("EVIDENCE_ROOT", settings.EVIDENCE_ROOT, CANONICAL, True),
        ("LEGACY_SOURCE_ROOT", settings.LEGACY_SOURCE_ROOT, CANONICAL, True),
        ("DERIVATIVE_ROOT", settings.DERIVATIVE_ROOT, REBUILDABLE, True),
    ]
    # Only where the deployment says it has one. A laptop has no corpus, and a
    # check that invents one would fail everywhere it does not matter.
    if settings.HISTORICAL_SOURCE_ROOT:
        declared.append(("HISTORICAL_SOURCE_ROOT", settings.HISTORICAL_SOURCE_ROOT, SOURCE, False))

    roots: list[StorageRoot] = []
    for name, raw, kind, must_be_writable in declared:
        path = Path(raw)
        exists = path.is_dir()
        roots.append(
            StorageRoot(
                name=name,
                path=path,
                kind=kind,
                exists=exists,
                writable=_is_writable(path) if exists else False,
                must_be_writable=must_be_writable,
            )
        )
    return tuple(roots)


# --------------------------------------------------------------------------
# Canonical, rebuildable and operational data
# --------------------------------------------------------------------------

#: Tables a restore does not have to bring back, because they are a projection
#: of something that does. Named here rather than inferred, so the
#: storage-class distinction lives in one place and a new model is canonical
#: until somebody argues otherwise.
REBUILDABLE_MODELS = frozenset(
    {
        "search.SearchDocument",
        # Which build of the projection is active. Bookkeeping about a
        # projection, and restored by the same rebuild (docs/adr/0118).
        "search.SearchGeneration",
        "documents.DocumentDerivative",
        # The archive's own search projection, rebuilt by
        # `opinion_archive_search rebuild` from rows a restore does bring back.
        "legacy_import.OpinionArchiveSearchDocument",
        # Extracted archive text. Rebuildable in the strict sense: it is a pure
        # function of the stored bytes and the parser version, and re-running
        # the extraction in an environment that forbids it writes back the same
        # BLOCKED rows rather than a different answer.
        "legacy_import.OpinionArchiveText",
        # The located pieces of a derivative's text. CASCADE from
        # `DocumentDerivative`, so they cannot be anything the derivative is not:
        # counted as canonical, a derivative rebuild between two fingerprints
        # read as `DocumentTextFragment: 2 -> 1` (ENG-118). A guard test holds
        # the rule for any future child (tests/test_deployment_state.py).
        "documents.DocumentTextFragment",
        # One interpretation of the final Excel register snapshot, derived from the
        # `MatterSourceReference` rows a restore does bring back (docs/adr/0021).
        # No command rebuilds it since the Excel load was removed on 2026-12-23, and
        # none is needed: production holds no row since the Lovable register replaced
        # the Excel one (docs/adr/0199, amendment 2026-11-29). It stays listed because
        # `tools/release_fingerprint.py` refuses a release that moves this list.
        "legacy_import.CurrentRegisterState",
    }
)


#: Tables that hold neither business state nor a projection of it, but the
#: system's own record of work it still owes itself. A restore brings them back
#: like everything else — they are ordinary rows in the same dump — and their
#: *contents* are nobody's canonical state, so a fingerprint that compared them
#: would report drift because a queue happened to be non-empty at one of the two
#: moments.
#:
#: `SearchRebuildDebt` is the whole membership and the reason this category
#: exists. A pending row there means "a vocabulary edit landed and the rebuild
#: has not run yet", which is a perfectly healthy state a few seconds long, and
#: `recovery_fingerprint --compare` reported it as
#: `canonical_counts.search.SearchRebuildDebt: 0 -> 1` — canonical-state
#: divergence, in the one command whose whole job is to tell an operator whether
#: a restore brought the register back. A probe that cries wolf during a normal
#: restore is worse than no probe (docs/adr/0041).
#:
#: It is deliberately not `REBUILDABLE_MODELS`: nothing rebuilds a debt row.
#: Rebuilding is what *clears* one.
#:
#: The same reasoning covers state the system keeps about people's sessions
#: rather than about the register (ENG-118). One mistyped shared-gate password
#: between two fingerprints was reported as
#: `canonical_counts.accounts.SharedGateThrottle: 0 -> 1`, and an unfinished
#: Uus teema form is ephemeral by design — it expires and is swept.
OPERATIONAL_MODELS = frozenset(
    {
        "search.SearchRebuildDebt",
        # Failed shared-password attempts per client: a lockout clock.
        "accounts.SharedGateThrottle",
        # The same for personal sign-in (docs/adr/0145 §9): failure counters per
        # account and network, and the networks an address has signed in from.
        # Both move with every sign-in; neither is part of the register.
        "accounts.AuthenticationThrottle",
        "accounts.TrustedSignInSource",
        # One-time activation and reset links, deleted by the nightly maintenance
        # 90 days after their use or expiry. The accounts stay canonical.
        "accounts.AccountCredentialToken",
        # An unfinished Uus teema form and the files staged on it.
        "matters.MatterIntakeSession",
        "matters.MatterIntakeFile",
        # A drawn form's one-time token: spent by its save, read by nothing else.
        "matters.MatterSaveOnce",
        # An AI client's OAuth state (docs/adr/0185): one-time enrolment links,
        # one-minute authorization codes and the hour-long access / rotating
        # refresh tokens. They change on every connection and refresh, and a
        # restore that lost them would only make each person reconnect. The
        # grants, the authenticators and the access events stay canonical.
        "mcp_access.McpEnrolmentLink",
        "mcp_access.McpAuthorizationCode",
        "mcp_access.McpToken",
        # Wrong-code counters per gate session and client address on the
        # consent page: a lockout clock, like the shared gate's own.
        "mcp_access.McpAuthorizeThrottle",
        # The write gateway's counters, deleted 90 days after their window.
        "mcp_writes.McpWriteCounter",
        # The MCP call log (docs/adr/0252): one row per tool call, written by the
        # gateway on every call, purged after 90 days. It grows while a release is
        # swapped and while a backup is verified, so it is restored and reported
        # but never compared; a restore that lost it would lose a log, not a record.
        "mcp_writes.McpToolCall",
        # The failure list (docs/adr/0279): it grows whenever something fails, also while a
        # release is swapped, and is purged after 90 days. A log, not a record.
        "core.RecordedFailure",
    }
)


def _local_app_labels() -> set[str]:
    return {config.label for config in apps.get_app_configs() if config.name.startswith("app.")}


def canonical_model_labels() -> tuple[str, ...]:
    """Every model whose rows a restore must bring back, in a stable order.

    Everything local that is not a projection and not the system's own work
    queue. Both exclusions are explicit allow-lists rather than a rule about
    names, so a new model is canonical until somebody argues otherwise and
    writes it down.
    """
    local = _local_app_labels()
    excluded = REBUILDABLE_MODELS | OPERATIONAL_MODELS
    return tuple(
        sorted(
            label
            for label in (
                f"{model._meta.app_label}.{model.__name__}" for model in apps.get_models()
            )
            if label.split(".", 1)[0] in local and label not in excluded
        )
    )


def rebuildable_model_labels() -> tuple[str, ...]:
    """Projections a restore may leave empty and rebuild afterwards."""
    known = {f"{model._meta.app_label}.{model.__name__}" for model in apps.get_models()}
    return tuple(sorted(REBUILDABLE_MODELS & known))


def operational_model_labels() -> tuple[str, ...]:
    """Work the system owes itself. Restored, reported, never compared."""
    known = {f"{model._meta.app_label}.{model.__name__}" for model in apps.get_models()}
    return tuple(sorted(OPERATIONAL_MODELS & known))


def model_counts(labels: tuple[str, ...]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for label in labels:
        app_label, model_name = label.split(".", 1)
        try:
            model = apps.get_model(app_label, model_name)
        except LookupError:  # pragma: no cover - a stale entry in the frozen set
            continue
        counts[label] = model._default_manager.count()
    return counts


# --------------------------------------------------------------------------
# The running build
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class RuntimeIdentity:
    """The three facts an operator confuses at their peril.

    A build time is not a version and an image tag is not a commit. Only the
    source revision answers "what code is this", and it used to be the one
    field somebody had to remember to set (docs/adr/0022).
    """

    revision: str
    revision_is_known: bool
    built_at: str
    environment: str
    stage: str


def runtime_identity() -> RuntimeIdentity:
    revision = (settings.APPLICATION_REVISION or "").strip()
    return RuntimeIdentity(
        revision=revision or "unknown",
        revision_is_known=bool(revision) and revision.lower() != "unknown",
        built_at=(settings.APPLICATION_BUILT_AT or "").strip(),
        environment=settings.APPLICATION_ENVIRONMENT,
        stage=settings.APPLICATION_STAGE,
    )


def postgresql_version_from_num(number: int) -> tuple[int, int]:
    """Major and minor from `server_version_num`: 180006 is 18.6.

    Since PostgreSQL 10 the number is major × 10000 + minor; the older
    major.major.minor reading (`% 10000 // 100`) turns 18.6 into 18.0. The one
    place both the recovery fingerprint and the search probe read it from
    (AUD-050).
    """
    return number // 10000, number % 10000


#: What a database this build is ready to serve answers to `SHOW jit`
#: (docs/adr/0153). JIT compiled the register's statements for longer than they
#: ran (AUD-039); `core/0002` and every Compose database service turn it off.
EXPECTED_JIT = "off"


#: The deliberate, documented route from canonical `PENDING` to a terminal
#: extraction state (docs/adr/0072 §3): an operator run, outside working hours.
EXTRACTION_RUN_COMMAND = "manage.py run_extraction_worker --once --limit 50"


def extraction_backlog() -> tuple[int, Any]:
    """(canonical versions waiting for extraction, when the oldest of them was filed).

    The same population the worker would take (`pending_versions`): `PENDING`
    and stale `PROCESSING`. Since ADR 0072 §3 nothing deployed drains it on its
    own, and since docs/adr/0072's 2026-10-10 amendment a file read on
    `Uus teema` while suggestions are off joins it honestly instead of being
    labelled read. So it is reported where an operator reads a deployment's
    state, rather than left for somebody to notice in Statistika.
    """
    from django.db.models import Min

    from app.documents.extraction.orchestrator import pending_versions

    waiting = pending_versions().order_by()
    summary = waiting.aggregate(oldest=Min("created_at"))
    return waiting.count(), summary["oldest"]


def jit_setting() -> str:
    """This connection's `SHOW jit`: what a new session of this database gets."""
    with connection.cursor() as cursor:
        cursor.execute("SHOW jit")
        row = cursor.fetchone()
    return str(row[0]) if row else ""


def postgresql_version() -> tuple[int, int]:
    """The server's major and minor, for a restore that has to match it.

    Asked of the server rather than read off the client: a dump is restored by
    a *server*, and the major it was taken from is the constraint (docs/adr/0022).
    """
    with connection.cursor() as cursor:
        cursor.execute("SHOW server_version_num")
        row = cursor.fetchone()
    return postgresql_version_from_num(int(row[0]) if row else 0)


# --------------------------------------------------------------------------
# Environment hygiene
# --------------------------------------------------------------------------

FALSE_VALUES = frozenset({"0", "false", "no", "off"})

#: Every on/off environment variable: the ones `config/settings.py` reads
#: (tests/test_boolean_settings_are_checked.py holds the two together) and
#: `SEED_DEV_DATA`. `config/env.py` treats anything it does not recognise as
#: false, and says nothing.
BOOLEAN_ENVIRONMENT_VARIABLES = (
    "DJANGO_DEBUG",
    "JURISTID_DB_ROLE_ENFORCE",
    "REPORTING_FACTS_CACHE",
    "LOCAL_AUTH_MFA_REQUIRED_FOR_ALL",
    "ACCOUNT_EMAIL_DELIVERY_ENABLED",
    "NOTIFICATION_EMAIL_ENABLED",
    "DJANGO_EMAIL_USE_TLS",
    "DEV_LOGIN_ENABLED",
    "DJANGO_STATIC_MANIFEST",
    "EXTRACTION_OCR_ENABLED",
    "MATTER_INTAKE_SUGGESTIONS_ENABLED",
    "DJANGO_SECURE_SSL_REDIRECT",
    "DJANGO_BEHIND_TLS_PROXY",
    "JURISTID_PUBLICATION_TITLE_FETCH",
    "JURISTID_REGISTER_WATCH_FETCH",
    "JURISTID_REGISTER_WATCH_AI",
    "JURISTID_REGISTER_AUTO_LINKS",
    "JURISTID_REGISTER_AGENDA_AUTO_ADD",
    "JURISTID_REGISTER_SWEEP",
    "JURISTID_REGISTER_SWEEP_AI",
    "JURISTID_RIIGIKOGU_MONITORING",
    "JURISTID_RIIGIKOGU_DOCUMENT_AI",
    "JURISTID_STATS_CHAT",
    "JURISTID_KODA_NEWS_CHECK",
    "JURISTID_AI_FX_FETCH",
    "JURISTID_AI_USAGE_LEDGER",
    "REAL_DATA_ALLOWED",
    "JURISTID_EVIDENCE_PILOT",
    "JURISTID_ONENOTE_CAPTURE_IMPORT",
    "JURISTID_LOVABLE_PILOT",
    "JURISTID_LOVABLE_SYNC",
    "JURISTID_LOVABLE_AUDIT",
    "MCP_ENABLED",
    "MCP_WRITES_ENABLED",
    "MCP_OPEN_READ",
    "MCP_ANON_ENABLED",
    "SEED_DEV_DATA",
)

#: The ones that are on while nobody says otherwise. For these a blank value is
#: reported too: `NAME=` reads as «not set» and switches the setting off.
ON_UNLESS_SET_OFF = frozenset(
    {
        "DJANGO_EMAIL_USE_TLS",
        "DJANGO_SECURE_SSL_REDIRECT",
        "DJANGO_STATIC_MANIFEST",
        "EXTRACTION_OCR_ENABLED",
        "JURISTID_AI_FX_FETCH",
        "JURISTID_AI_USAGE_LEDGER",
        "JURISTID_PUBLICATION_TITLE_FETCH",
        "JURISTID_REGISTER_SWEEP",
        "JURISTID_REGISTER_WATCH_FETCH",
        "REPORTING_FACTS_CACHE",
    }
)


def unparseable_boolean_variables(environ: dict[str, str] | None = None) -> dict[str, str]:
    """Boolean variables set to something that is neither true nor false.

    Returns ``name -> value`` so a check can name them. A caller says the names
    and never the values: a value nobody can read as on or off may be anything,
    a secret pasted on the wrong line included.
    """
    from config.env import TRUE_VALUES

    source: Any = os.environ if environ is None else environ
    unparseable: dict[str, str] = {}
    for name in BOOLEAN_ENVIRONMENT_VARIABLES:
        raw = source.get(name)
        if raw is None:
            continue
        value = str(raw).strip().lower()
        if value in TRUE_VALUES or value in FALSE_VALUES:
            continue
        if value == "" and name not in ON_UNLESS_SET_OFF:
            continue
        unparseable[name] = raw
    return unparseable


# --------------------------------------------------------------------------
# Readiness, as a value
# --------------------------------------------------------------------------


if TYPE_CHECKING:
    from app.search.freshness import SearchIndexState


#: The two moments `deployment_readiness` can be asked about a search index.
#:
#: A release that moves `INDEX_VERSION` is *supposed* to start serving on rows
#: of the old version: the query chokepoint ignores them and search returns too
#: little until step 11 of the runbook rebuilds the index. So a readiness check
#: run before that rebuild must be able to say "stale, as expected" without
#: failing — or every such release would be undeployable — and the check run
#: after it must fail on exactly the same state, because then it means the
#: rebuild was skipped and every search answers nothing (ENG-142).
SEARCH_PHASE_FINAL = "final"
SEARCH_PHASE_PRE_REBUILD = "pre-rebuild"
SEARCH_PHASES = (SEARCH_PHASE_FINAL, SEARCH_PHASE_PRE_REBUILD)


@dataclass(frozen=True)
class ReadinessReport:
    """Everything ``deployment_readiness`` asks, separated from how it prints.

    Extracted so that a second caller can have the verdict without the prose:
    ``production_status`` rolls this up beside the other current-state checks,
    and parsing a command's stdout to get there would make the roll-up depend on
    wording nobody thinks of as an interface (`app/core/production_status.py`).

    The command keeps its own output and its own exit behaviour. This holds the
    facts it prints and the problems it fails on, and nothing about either is
    decided here.
    """

    identity: RuntimeIdentity
    postgresql: tuple[int, int]
    migrations: MigrationState
    storage: tuple[StorageRoot, ...]
    reference: Any
    problems: tuple[str, ...]
    warnings: tuple[str, ...]
    search_index: SearchIndexState | None = None
    search_phase: str = SEARCH_PHASE_FINAL

    @property
    def ok(self) -> bool:
        """Warnings are not failures. Only `problems` decide readiness."""
        return not self.problems


def readiness_report(*, search_phase: str = SEARCH_PHASE_FINAL) -> ReadinessReport:
    """Ask this build about itself. Reads; never migrates and never writes.

    ``search_phase`` says which moment of a deployment this is (see
    `SEARCH_PHASES`). The default is the final one, so a search index left on an
    older version is a problem — which is what makes a skipped rebuild visible
    — and only a caller that names ``pre-rebuild`` gets it as a warning.

    Raises :class:`django.db.DatabaseError` when the database cannot be reached
    at all, which is the one condition that cannot be reported as a finding
    because every other finding needs the database to be established. Both
    callers turn it into their own message.
    """
    from app.core import reference_data

    problems: list[str] = []

    identity = runtime_identity()
    if settings.REAL_DATA_ALLOWED and not identity.revision_is_known:
        problems.append(
            "The running build does not know which commit it came from. "
            "Build with --build-arg GIT_SHA=<sha>, or set APPLICATION_REVISION."
        )

    major, minor = postgresql_version()
    if (major, 0) < settings.MINIMUM_POSTGRESQL_VERSION:
        required = ".".join(str(part) for part in settings.MINIMUM_POSTGRESQL_VERSION)
        problems.append(f"PostgreSQL {major} is older than the required {required}.")

    state = migration_state()
    if state.pending:
        problems.append(
            f"{len(state.pending)} migration(s) are not applied: "
            f"{', '.join(migration.label for migration in state.pending[:5])}"
            f"{' …' if len(state.pending) > 5 else ''}. "
            "This build is running against an older schema."
        )
    if state.unknown:
        problems.append(
            f"The database has applied {len(state.unknown)} migration(s) this build "
            f"does not have: {', '.join(state.unknown[:5])}"
            f"{' …' if len(state.unknown) > 5 else ''}. "
            "This build is older than its database."
        )

    # Asked once the schema is this build's: `core/0002` is what sets it on the
    # database, and an unapplied migration is already the problem above. A
    # database restored into a server started without `-c jit=off` lands here
    # too, because `pg_dump` does not carry `ALTER DATABASE` settings.
    if not state.pending and (jit := jit_setting()) != EXPECTED_JIT:
        problems.append(
            f"PostgreSQL JIT is {jit!r} for this database; this build expects "
            f"{EXPECTED_JIT!r} (docs/adr/0153). Start the server with `-c jit=off` "
            "or run `manage.py migrate core`."
        )

    roots = storage_roots()
    problems.extend(root.problem for root in roots if root.problem)

    baseline = reference_data.verify_reference_data()
    problems.extend(reference_data.readiness_problems(baseline))

    warnings = [
        f"{name} is neither true nor false and is being read as false."
        for name in sorted(unparseable_boolean_variables())
    ]

    # A warning, not a problem: the backlog exists by decision (ADR 0072 §3) and
    # a release must not fail on it. But it must never be silent.
    if not state.pending:
        waiting, oldest = extraction_backlog()
        if waiting:
            since = f", the oldest filed {oldest:%Y-%m-%d}" if oldest else ""
            warnings.append(
                f"{waiting} document version(s) wait for text extraction{since}. Nothing "
                "deployed extracts them on its own (docs/adr/0072 §3); run "
                f"`{EXTRACTION_RUN_COMMAND}` deliberately, outside working hours."
            )

    if search_phase not in SEARCH_PHASES:
        raise ValueError(f"unknown search phase {search_phase!r}")
    search = None
    if not state.pending:
        # Only once the schema is this build's: an unapplied migration is
        # already the problem, and the search tables may not match the model.
        from app.search.freshness import search_index_state

        search = search_index_state()
        if search.problem:
            if search_phase == SEARCH_PHASE_PRE_REBUILD:
                warnings.append(
                    f"{search.problem} Expected before the rebuild of a release that "
                    "changes INDEX_VERSION; the final check (no --search-phase) fails on it."
                )
            else:
                problems.append(search.problem)

    return ReadinessReport(
        identity=identity,
        postgresql=(major, minor),
        migrations=state,
        storage=roots,
        reference=baseline,
        problems=tuple(problems),
        warnings=tuple(warnings),
        search_index=search,
        search_phase=search_phase,
    )
