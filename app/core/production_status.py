"""One compact answer to "does the running application look internally healthy?"

A convenience roll-up over read-only checks that already exist, and deliberately
nothing more. Each row here is another command's verdict, reached by calling
that command's own report function rather than by running the command and
reading its prose — so a wording change stays a wording change, and this file
never becomes an interface nobody knew they were maintaining.

**It is not a new authority.** The individual commands remain the ones a runbook
cites, and each of them says more than a single PASS ever can. This exists
because the deployment procedure asks an operator to run five of them one after
another, and five exit codes read one at a time is where one gets skipped.

**Three things it deliberately does not answer.**

*What the next image would do to this database.* That is `migration_plan`,
against the target image, and a command running inside the current one cannot
answer it: it can only see the migrations it was built with. The readiness row
below says whether *this* build's schema is applied, which is a different
question with a similar shape, and it is not permission to skip the target-image
preflight (docs/adr/0022).

*Whether the container is alive and serving.* That is `/healthz`, the image
HEALTHCHECK and whatever is watching the containers. Nothing here makes an HTTP
request, and nothing here looks at Docker: the runtime layer is the runbook's,
and a Django command asking its own process whether it is up would be answering
with the fact that it ran.

*Whether the evidence bytes are still what was hashed.* `check_evidence_integrity`
answers that, and it stays out of this roll-up entirely — see
:data:`EXCLUDED` for why the cheap half is still too expensive to be routine.

**It repairs nothing.** No migration, no rebuild, no refresh, no retry, no
reconciliation, and in particular it never consumes the search-rebuild debt it
reports: `run_search_refresh_worker` is the only thing that pays that off, and a
status command that quietly drained the queue it was asked to describe would
make the next run's clean result meaningless. Every function called from here is
one its own module already documents as read-only.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.db import DatabaseError, InterfaceError, OperationalError, connection

#: Checks that belong to a routine status and are deliberately left out, with
#: the reason. Kept as data rather than prose because the omissions are the part
#: an operator has to be able to check we thought about.
EXCLUDED: tuple[tuple[str, str], ...] = (
    (
        "check_evidence_integrity",
        "Even its structural pass probes the filesystem once per DocumentVersion "
        "and lists the store to find orphans — tens of thousands of operations "
        "against a network mount. The deep --verify-sha pass reads every stored "
        "byte and is a maintenance window. Neither is routine; both stay their "
        "own command.",
    ),
    (
        "migration_plan",
        "Answers what the *target* image would do to this database. A command "
        "running inside the current image cannot see the next image's "
        "migrations, so this roll-up must not be read as covering it.",
    ),
    (
        "/healthz and container state",
        "Liveness and the runtime layer. External to the application, and the runbook's to check.",
    ),
)


@dataclass(frozen=True)
class CheckResult:
    """One row: what was asked, whether it passed, and a short aggregate why.

    ``detail`` is counts and classes of problem only — never a document title, a
    filename, an archive path, a SHA or anything about a person. Every check
    called from here already reports in aggregate for that reason, and this adds
    nothing to what they return.
    """

    key: str
    label: str
    ok: bool
    detail: str = ""
    #: False when the database went away before the question could be asked.
    made: bool = True


@dataclass(frozen=True)
class StatusReport:
    checks: tuple[CheckResult, ...]

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)


def _deployment_readiness() -> CheckResult:
    from app.core import deployment

    label = "Deployment readiness"
    try:
        report = deployment.readiness_report()
    except DatabaseError as error:
        # The one failure that cannot be a finding, because every other finding
        # needs the database to have answered. Reported as this check's failure
        # rather than raised, so the remaining rows still print.
        return CheckResult(
            "deployment", label, False, f"database unreachable ({type(error).__name__})"
        )
    if report.ok:
        return CheckResult("deployment", label, True)
    return CheckResult("deployment", label, False, _count(len(report.problems), "problem"))


def _search_integrity() -> CheckResult:
    from app.search.management.commands.check_search_integrity import build_report

    report = build_report()
    label = "Search integrity"
    if report.ok:
        return CheckResult("search_integrity", label, True)
    return CheckResult("search_integrity", label, False, _count(len(report.findings), "finding"))


def _search_freshness() -> CheckResult:
    """The same verdict `check_search_freshness` reaches, and for the same reasons.

    Debt that is merely *pending* is not a finding. A rename recorded four
    seconds ago is the system working, and a status command that called it a
    fault would train an operator to ignore the row. It becomes a finding when a
    rebuild has already failed — waiting will not fix that — or when the debt has
    outlived ``SEARCH_REBUILD_DEBT_STALE_SECONDS``, which means nothing is
    converging it.

    Reading the debt is all this does. `run_search_refresh_worker` is the only
    thing that consumes it.
    """
    from django.conf import settings

    from app.search.freshness import status

    state = status()
    label = "Search freshness"
    if state.is_clear:
        return CheckResult("search_freshness", label, True)

    owed = _count(state.owed, "rebuild")
    if state.failed_attempts:
        return CheckResult(
            "search_freshness",
            label,
            False,
            f"{owed} owed, {state.failed_attempts} failed attempt(s)",
        )

    age = int(state.seconds_owed())
    limit = settings.SEARCH_REBUILD_DEBT_STALE_SECONDS
    if age >= limit:
        return CheckResult(
            "search_freshness", label, False, f"{owed} owed for {age}s (max {limit}s)"
        )
    return CheckResult("search_freshness", label, True, f"{owed} owed, pending")


def _era_contracts() -> CheckResult:
    from app.legacy_import.contracts import ContractError, load_contracts

    label = "Era contracts"
    try:
        contracts = load_contracts()
    except ContractError as error:
        return CheckResult("era_contracts", label, False, str(error))
    return CheckResult("era_contracts", label, True, _count(len(contracts), "contract"))


def _archive_projection() -> CheckResult:
    from app.legacy_import.opinion_search import archive_index_findings

    findings = archive_index_findings()
    label = "Archive projection"
    if not findings:
        return CheckResult("archive_projection", label, True)
    return CheckResult("archive_projection", label, False, _count(len(findings), "finding"))


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _lovable_sync() -> CheckResult:
    """The nightly Lovable synchronisation (docs/adr/0192): ran, succeeded, recent."""
    from app.legacy_import.lovable_sync import sync_health

    health = sync_health()
    return CheckResult("lovable_sync", "Lovable sync", health.ok, health.detail)


def _lovable_observation() -> CheckResult:
    """The wider Lovable observation and its raw-data retention (docs/adr/0201).

    Separate from the pilot's row: the nightly script keeps the pilot's exit
    status when observation fails, so this is where a failing, stale or stuck
    observation — or a retention job that stopped pruning — becomes red. Off
    with no raw data (or with healthy retention) is green, detail ``off``. Reads
    only; never creates the control row."""
    from app.legacy_import.lovable_observability import observation_health

    health = observation_health()
    return CheckResult("lovable_observation", "Lovable observation", health.ok, health.detail)


def _register_watch() -> CheckResult:
    """The nightly register watch (docs/adr/0217): finished, recent, read something.

    Red when the newest run stopped before its end, when no run finished in 30
    hours (the cron line lost, the container recreated mid-run), or when the last
    run could read no register at all. Some registers failing is routine and
    stays green with the count. Fetching switched off is green ``off``."""
    from app.register_watch.watch import watch_health

    health = watch_health()
    return CheckResult("register_watch", "Register watch", health.ok, health.detail)


def _register_sweep() -> CheckResult:
    """The nightly sweep for new drafts (docs/adr/0218): finished, recent, read something.

    The same rules as the register watch's row. Switched off is green ``off``."""
    from app.register_watch.candidates import sweep_health

    health = sweep_health()
    return CheckResult("register_sweep", "Register sweep", health.ok, health.detail)


def _register_reading() -> CheckResult:
    """No register has failed several nights in a row (docs/adr/0278).

    The failing register is named in the label and not only in the detail: the
    monitor's message carries the labels of the failing rows and nothing else.
    A public register's name says nothing about a person or a document."""
    from app.register_watch import coverage

    failing = coverage.failing()
    if not failing:
        return CheckResult("register_reading", "Register reading", True)
    names = ", ".join(state.get_source_display() for state in failing)
    nights = max(state.failed_nights for state in failing)
    return CheckResult(
        "register_reading",
        f"Register reading: {names}",
        False,
        f"{_count(len(failing), 'register')}, up to {_count(nights, 'night')}",
    )


def _nightly_cycle() -> CheckResult:
    """The newest finished nightly cycle, as the application recorded it (OPS-09).

    The same reading Haldus → Öised tsüklid and the overview give (`integration_status`):
    red for a failed, partial or wholly missing night, so this roll-up no longer stays
    green through a night the cycle itself called a problem. Red, too, when a step has been
    skipped on purpose for `LONG_DELIBERATE_NIGHTS` nights or more (OPS-08): the host's
    monitor reports a failing row once a day, which is the reminder a forgotten pause needs.
    A step newly skipped after it ran (INV-01) is named in the detail without failing the
    row. No record yet is green ``no record yet``: nothing is invented before the first."""
    from app.core import integration_status

    label = "Nightly cycle"
    found = integration_status.history(3)
    done = [
        n
        for n in found.nights
        if n.state not in {integration_status.PENDING, integration_status.RUNNING}
    ]
    if not done:
        return CheckResult("nightly_cycle", label, True, "no record yet")
    night = done[0]
    skips = integration_status.deliberate_skips(found)
    notes = "; ".join(skip.code for skip in skips)
    day = night.day.isoformat()
    if night.state in {
        integration_status.FAILED,
        integration_status.PARTIAL,
        integration_status.MISSING,
    }:
        detail = (
            f"{day} missing: the cycle left no record"
            if night.state == integration_status.MISSING
            else f"{day} {night.state}: {_count(night.problems, 'step')} need attention"
        )
        return CheckResult("nightly_cycle", label, False, detail + (f"; {notes}" if notes else ""))
    if any(skip.long for skip in skips):
        return CheckResult("nightly_cycle", label, False, f"{day} {night.state}; {notes}")
    return CheckResult(
        "nightly_cycle", label, True, f"{day} {night.state}" + (f"; {notes}" if notes else "")
    )


def _backup_set(now: Any = None) -> CheckResult:
    """The newest backup set the application has seen proven, and its age (OPS-09).

    Read from what the database already records, never from the sets directory:
    that directory is not mounted into this container. Every APPLY run of the
    Lovable synchronisation is handed the set the host took for it, and keeps
    the set's name (`LovableSyncRun.backup_set`) only after reading the set's
    ``VERIFIED-L2`` proof and hashing its dump again (`lovable_sync.backup_set_problem`,
    DR-05); a set it refused is recorded as no set, with ``NO_VERIFIED_BACKUP``
    as the run's error. So a named set *is* a level-2 verified one, and its name
    is the moment it was taken.

    Red when the newest APPLY run carries no proven set, or when the newest
    proven set is older than the integration page's daily limit
    (`integration_status.DAILY_STALE_AFTER`, 36 hours). Green ``not taken here``
    while the synchronisation does not write (COMPARE, OFF, after the cutover):
    only APPLY takes a set. The host's own nightly backup and its sets are the
    monitor's to watch (`juristid-check-backup-age.sh`); this row does not see them.
    """
    import datetime as dt

    from django.utils import timezone

    from app.core.integration_status import DAILY_STALE_AFTER
    from app.legacy_import.lovable_sync import NO_BACKUP
    from app.legacy_import.lovable_sync_models import LovableSyncControl, LovableSyncRun, SyncMode

    label = "Backup set (L2)"
    now = now or timezone.now()
    # Read, never get_or_create: a status command creates no control row.
    writing = LovableSyncControl.objects.filter(pk=1, mode=SyncMode.APPLY, cut_over=False).exists()
    if not writing:
        return CheckResult("backup_set", label, True, "not taken here: the sync does not write")
    runs = LovableSyncRun.objects.filter(mode=SyncMode.APPLY)
    latest = runs.order_by("-started_at").first()
    if latest is None:
        return CheckResult("backup_set", label, True, "no record yet")
    if not latest.backup_set:
        code = latest.error.split(" ", 1)[0].rstrip(":") if latest.error else ""
        reason = latest.error if code == NO_BACKUP else NO_BACKUP
        day = timezone.localtime(latest.started_at).date().isoformat()
        return CheckResult("backup_set", label, False, f"{day} run had no verified set ({reason})")
    try:
        taken = dt.datetime.strptime(latest.backup_set[5:], "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.UTC)
    except ValueError:
        return CheckResult("backup_set", label, False, "the newest set's name is unreadable")
    hours = int((now - taken).total_seconds() // 3600)
    if now - taken > DAILY_STALE_AFTER:
        limit = int(DAILY_STALE_AFTER.total_seconds() // 3600)
        return CheckResult(
            "backup_set", label, False, f"newest verified set {hours} h old (max {limit} h)"
        )
    return CheckResult("backup_set", label, True, f"newest verified set {hours} h old")


def _file_scan() -> CheckResult:
    """The background virus check (docs/adr/0270): red for a finding nobody has decided on,
    a scanner that does not answer, or signatures that are no longer updated. A file that
    could not be checked is a count in the detail and stays green. Off is green ``off``."""
    from app.documents.file_scan import health

    found = health()
    return CheckResult("file_scan", "Virus check", found.ok, found.detail)


def _data_export() -> CheckResult:
    """Haldus → Eksport (docs/adr/0268 §10): red when a request waits for a job that never
    comes, or when files that should be gone are still there."""
    from app.data_export.requests import health

    ok, detail = health()
    return CheckResult("data_export", "Export", ok, detail)


#: The checks, in the order they are printed. Order is part of the output
#: contract: an operator reading two runs side by side compares rows by
#: position, and a set would reorder between them.
CHECKS: tuple[Callable[[], CheckResult], ...] = (
    _deployment_readiness,
    _search_integrity,
    _search_freshness,
    _era_contracts,
    _archive_projection,
    _lovable_sync,
    _lovable_observation,
    _register_watch,
    _register_sweep,
    _register_reading,
    _nightly_cycle,
    _backup_set,
    _file_scan,
    _data_export,
)

#: The key and the row name of a check that could not be asked, by its function's
#: name: the same ones its own answer carries (`tests/test_production_status_without_database.py`).
#: The host's monitor keeps one state per row name.
NAMES: dict[str, tuple[str, str]] = {
    "_deployment_readiness": ("deployment", "Deployment readiness"),
    "_search_integrity": ("search_integrity", "Search integrity"),
    "_search_freshness": ("search_freshness", "Search freshness"),
    "_era_contracts": ("era_contracts", "Era contracts"),
    "_archive_projection": ("archive_projection", "Archive projection"),
    "_lovable_sync": ("lovable_sync", "Lovable sync"),
    "_lovable_observation": ("lovable_observation", "Lovable observation"),
    "_register_watch": ("register_watch", "Register watch"),
    "_register_sweep": ("register_sweep", "Register sweep"),
    "_register_reading": ("register_reading", "Register reading"),
    "_nightly_cycle": ("nightly_cycle", "Nightly cycle"),
    "_backup_set": ("backup_set", "Backup set (L2)"),
    "_file_scan": ("file_scan", "Virus check"),
    "_data_export": ("data_export", "Export"),
}


def production_status() -> StatusReport:
    """Run every included check and return all of their verdicts.

    Every check runs. Stopping at the first failure would report one problem on
    a system that has three, and the operator would then fix one and run it
    again — which is the loop this command exists to collapse.

    A check reports its own known failure modes as ``ok=False``. Anything else —
    an ``AttributeError``, a name that moved, a contract this file got wrong —
    propagates, because a bug in the roll-up must not be able to read as a
    healthy system. The one exception: a database that cannot be reached at all
    is a finding rather than a traceback, for the check that met it and for every
    one after it. Those are listed as not made, and never as passed.
    """
    results: list[CheckResult] = []
    unreachable = False
    for check in CHECKS:
        try:
            results.append(check())
        except (OperationalError, InterfaceError) as error:
            if not unreachable and _database_answers():
                raise
            unreachable = True
            key, label = NAMES[check.__name__]
            results.append(
                CheckResult(
                    key,
                    label,
                    False,
                    f"not checked: database unreachable ({type(error).__name__})",
                    made=False,
                )
            )
    return StatusReport(checks=tuple(results))


def _database_answers() -> bool:
    """Whether a new question still gets an answer: a broken query is not an outage."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except DatabaseError:
        return False
    return True


def render(report: StatusReport, *, width: int = 26) -> list[str]:
    """The report as deterministic lines. No clock, no ordering by outcome.

    A check that was not made is neither PASS nor FAIL, and the whole is then
    «INCOMPLETE»: the host's monitor reads that as an answer it could not get,
    sends one message, and leaves what it knows of every row as it was.
    """

    def verdict(check: CheckResult) -> str:
        return "NOT CHECKED" if not check.made else "PASS" if check.ok else "FAIL"

    lines = [f"{check.label:<{width}}{verdict(check)}" for check in report.checks]
    whole = "PASS" if report.ok else "FAIL"
    if not all(check.made for check in report.checks):
        whole = "INCOMPLETE"
    lines.extend(["", f"{'Overall':<{width}}{whole}"])
    return lines


def as_dict(report: StatusReport) -> dict[str, Any]:
    """The same verdicts, structured. Used by ``--json``."""
    return {
        "ok": report.ok,
        "checks": [
            {"key": check.key, "label": check.label, "ok": check.ok, "detail": check.detail}
            for check in report.checks
        ],
    }
