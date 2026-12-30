"""One run of the register watch, and what a lawyer does with what it found (ADR 0217).

A run takes each open Teema, makes sure the sources its title names are watched
(`ensure_targets`), reads each source (`check_target`), stores what is new, and
lets the model judge what a title search found (`app.register_watch.ai`).

A lawyer then adds a finding to the Teema (`add_to_teema`), which records a
`Menetluse areng` through the same use case as `+ Märge`, or skips it
(`dismiss`). Neither the run nor the model writes anything on a Teema.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import groupby
from operator import attrgetter
from typing import Any

from django.conf import settings
from django.db import connection, transaction
from django.db.models import F, Min, Q, QuerySet
from django.utils import timezone

from app.core.errors import DomainError
from app.matters.models import Matter
from app.register_watch import ai, notices, outbound, phrases
from app.register_watch.models import (
    FindingStatus,
    Relevance,
    TargetOrigin,
    WatchFinding,
    WatchRun,
    WatchSource,
    WatchTarget,
)
from app.register_watch.sources import adr, http, pdr, riigi_teataja, riigikogu
from app.register_watch.sources.http import FetchError
from app.register_watch.sources.items import Found, Item

logger = logging.getLogger(__name__)

ALREADY_DECIDED = "See dokument on juba otsustatud."
#: Sources whose items are found by a title search and so may not belong.
REGISTERS = {WatchSource.HTM_REGISTER: pdr.HTM, WatchSource.KLIM_REGISTER: pdr.KLIM}
ADR_REGISTERS = {
    WatchSource.ADR_JDM: adr.JDM,
    WatchSource.ADR_MKM: adr.MKM,
    WatchSource.ADR_RAM: adr.RAM,
    WatchSource.ADR_SOM: adr.SOM,
    WatchSource.ADR_KUM: adr.KUM,
    WatchSource.ADR_KAM: adr.KAM,
}
SEARCHED = set(REGISTERS) | set(ADR_REGISTERS)
#: Riigi Teataja's list of draft procedures, by the ministry's letters in the EIS
#: number (ADR 0277). Kept out of `SEARCHED`: a bill's number is not looked for
#: there, and what it finds is never sent to the model.
DRAFT_LISTS = {
    WatchSource.RT_SIM: "SIM",
    WatchSource.RT_REM: "REM",
    WatchSource.RT_VAM: "VÄM",
}
#: Every source a person may give search words for.
PHRASED = SEARCHED | set(DRAFT_LISTS)
#: The search phrases a person can see and change: from the title, or their own.
PHRASE_ORIGINS = (TargetOrigin.PHRASE, TargetOrigin.PERSON)
#: How far back a register search reaches; the first check keeps the older part as seen.
SEARCH_DAYS = 120


def watched_matters() -> QuerySet[Matter]:
    """The open Teemad a register may be searched for.

    A search word is something about the Teema that leaves the application: the
    register's server reads and logs the query. So the outbound rule of the
    model prompt (`outbound.may_send`, ADR 0217 §4) holds for the searches too —
    a restricted or a TEST Teema is never searched for, by its bill mark, its
    title's words or a lawyer's own words (audit INTB-09, QA26-BUG-06).
    """
    return outbound.sendable_topics()


def baseline_days() -> int:
    return int(getattr(settings, "REGISTER_WATCH_BASELINE_DAYS", 45))


# -- sources -----------------------------------------------------------------------


def ensure_targets(matter: Matter) -> list[WatchTarget]:
    """The Teema's sources; the ones its title names are created on first sight."""
    mark = riigikogu.bill_mark(matter.title)
    if mark is not None:
        number, kind = mark
        label = f"{number} {kind}"
        if not matter.watch_targets.filter(
            source=WatchSource.RIIGIKOGU, origin=TargetOrigin.TITLE
        ).exists():
            bill = riigikogu.find_bill(number, kind)
            if bill is not None:
                WatchTarget.objects.get_or_create(
                    matter=matter,
                    source=WatchSource.RIIGIKOGU,
                    identifier=bill["uuid"],
                    defaults={
                        "label": label,
                        "origin": TargetOrigin.TITLE,
                        "url": riigikogu.page_url(bill["uuid"]),
                    },
                )
        for source in sorted(SEARCHED):
            WatchTarget.objects.get_or_create(
                matter=matter,
                source=source,
                identifier=label,
                defaults={"label": label, "origin": TargetOrigin.TITLE},
            )
    else:
        home = phrases.ministry_source(matter)
        text = phrases.words(matter.title)
        # A phrase is created once: a lawyer's own words, or their switching the
        # search off, are never overwritten from the title again.
        if (
            home is not None
            and text
            and not matter.watch_targets.filter(source=home, origin__in=PHRASE_ORIGINS).exists()
        ):
            WatchTarget.objects.get_or_create(
                matter=matter,
                source=home,
                identifier=text,
                defaults={"label": text, "origin": TargetOrigin.PHRASE},
            )
    return list(matter.watch_targets.filter(active=True).order_by("source"))


def _has_every_word(item: Item, text: str) -> bool:
    title = item.title.casefold()
    return all(word.casefold() in title for word in text.split())


def read(target: WatchTarget, *, today: dt.date) -> list[Item]:
    source = WatchSource(target.source)
    if source == WatchSource.RIIGIKOGU:
        return riigikogu.bill_items(target.identifier)
    if source in ADR_REGISTERS:
        since = today - dt.timedelta(days=SEARCH_DAYS)
        return adr.search(ADR_REGISTERS[source], target.identifier, since=since)
    if source in DRAFT_LISTS:
        follows_bill = WatchTarget.objects.filter(
            matter_id=target.matter_id, source=WatchSource.RIIGIKOGU, active=True
        ).exists()
        return riigi_teataja.stages(
            DRAFT_LISTS[source],
            target.identifier,
            since=today - dt.timedelta(days=SEARCH_DAYS),
            today=today,
            parliament=not follows_bill,
        )
    if target.origin == TargetOrigin.TITLE:
        return pdr.search(REGISTERS[source], target.identifier)
    # The PDR search matches the text as one piece: search a phrase's first word
    # and keep the titles that hold every word.
    first = target.identifier.split()[0]
    found = pdr.search(REGISTERS[source], first)
    if isinstance(found, Found):
        return found.keep(lambda item: _has_every_word(item, target.identifier))
    return [item for item in found if _has_every_word(item, target.identifier)]


def shortfall(target: WatchTarget, items: list[Item], *, today: dt.date) -> str:
    """What this read left unread, in the run's words, or ``""`` (audit INTB-01/02).

    A register search reads one newest-first page. The page fell short when the
    register counted more than it gave, none of the rows is one this source
    already found, and even the oldest row is newer than what the last check
    reached (or, on the first check, newer than the baseline): the documents
    between were never read. Rows that could not be read are said too.
    """
    if not isinstance(items, Found):
        return ""
    parts = []
    if items.unread:
        parts.append(f"{items.unread} rida vastuses ei olnud loetav")
    if items.short and target.source in DRAFT_LISTS:
        # Not newest-change-first: an old draft that moved may be among the rest.
        parts.append(f"loeti {items.rows} rida {items.reported}-st, ülejäänud jäid lugemata")
    elif items.short:
        if target.checked_at is not None:
            reached = timezone.localdate(target.checked_at)
        else:
            reached = today - dt.timedelta(days=baseline_days())
        if items.oldest is None or items.oldest >= reached:
            known = set(
                target.findings.filter(
                    external_id__in=[item.external_id[:200] for item in items]
                ).values_list("external_id", flat=True)
            )
            if not known:
                parts.append(
                    f"loeti {items.rows} dokumenti {items.reported}-st, vanemad jäid lugemata"
                )
    return "; ".join(parts)


def store(target: WatchTarget, items: Iterable[Item], *, today: dt.date) -> tuple[int, int]:
    """Keep what is new; ``(new, offered)``. The first check keeps old items as seen."""
    first = target.checked_at is None
    cutoff = today - dt.timedelta(days=baseline_days())
    known = set(target.findings.values_list("external_id", flat=True))
    new = offered = 0
    for item in items:
        if item.external_id in known:
            continue
        known.add(item.external_id)
        old = first and (item.occurred_on is None or item.occurred_on < cutoff)
        WatchFinding.objects.create(
            target=target,
            matter_id=target.matter_id,
            external_id=item.external_id[:200],
            title=item.title[:500] or "(pealkirjata)",
            occurred_on=item.occurred_on,
            url=item.url[:1000],
            detail=item.detail[:300],
            status=FindingStatus.BASELINE if old else FindingStatus.PENDING,
        )
        new += 1
        offered += 0 if old else 1
    return new, offered


#: One register watch at a time: a session-level advisory lock, released when
#: the run ends or its process dies. The number is this app's own.
RUN_LOCK = 217_0001
ALREADY_RUNNING = "Registrite kontroll juba käib."


def _error_text(error: BaseException) -> str:
    """What a failure says in the run's log: a register's own words, or the class."""
    if isinstance(error, FetchError):
        return str(error)[:300]
    return f"{type(error).__name__}: {error}"[:300]


@contextmanager
def _one_run_at_a_time() -> Iterator[None]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [RUN_LOCK])
        (taken,) = cursor.fetchone()
    if not taken:
        raise DomainError(ALREADY_RUNNING)
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [RUN_LOCK])


@dataclass(frozen=True)
class _Failed:
    """A search a register answered with a passing fault, and its line in the run's log."""

    matter: Matter
    target: WatchTarget
    line: dict[str, Any]


#: The second try leaves a register alone after this many failures in a row.
SECOND_TRY_FAILURES = 3


def _watch_matter(
    record: WatchRun,
    matter: Matter,
    *,
    use_ai: bool,
    ai_client: Any,
    usage: Any,
    today: dt.date,
    again: list[_Failed],
) -> None:
    """One Teema. Whatever goes wrong here is written down and the run goes on.

    A register that answers something unexpected (ADR 0217 §5) is one Teema's or
    one source's problem: the rest of the night is still read, and the error is
    in the run's log for Haldus and `production_status`.

    A Teema handed in by name (`run(matters=…)`, ``--teema``) is checked against
    the same outbound rule as the nightly list: one that may not be sent is
    skipped before anything about it is set up or read (INTB-09).

    A search that met a passing fault is added to ``again`` for `_second_try`.
    """
    if not outbound.may_send(matter):
        return
    try:
        with transaction.atomic():
            targets = ensure_targets(matter)
    except Exception as error:
        if not isinstance(error, FetchError):
            logger.exception("register watch: sources of %s", matter.display_reference)
        record.errors.append({"teema": matter.display_reference, "viga": _error_text(error)})
        return
    for target in targets:
        if http.out_of_time():
            # The nightly step's time is spent (ADR 0231): the rest is read next
            # night; `run` writes the one line that says so.
            return
        failure = _check(record, matter, target, today=today)
        if failure is not None and http.may_pass(failure):
            again.append(_Failed(matter, target, record.errors[-1]))
    waiting = WatchFinding.objects.filter(matter=matter)
    _judge_and_tell(
        record, matter, waiting, record.started_at, use_ai=use_ai, ai_client=ai_client, usage=usage
    )


def _check(
    record: WatchRun, matter: Matter, target: WatchTarget, *, today: dt.date
) -> Exception | None:
    """Read one source, keep what is new and count it. A failure is the run's last
    error line, and is returned."""
    try:
        items = read(target, today=today)
        missing = shortfall(target, items, today=today)
        with transaction.atomic():
            new, offered = store(target, items, today=today)
    except Exception as error:
        if not isinstance(error, FetchError):
            logger.exception("register watch: %s", target)
        target.last_error = _error_text(error)[:500]
        target.save(update_fields=["last_error", "updated_at"])
        record.errors.append(
            {
                "teema": matter.display_reference,
                "allikas": str(target),
                "viga": _error_text(error),
            }
        )
        return error
    target.checked_at = timezone.now()
    # What was read is kept and the source counts as checked; what was left
    # unread is the source's problem line, so it is not a clean night.
    target.last_error = missing[:500]
    target.save(update_fields=["checked_at", "last_error", "updated_at"])
    if missing:
        record.errors.append(
            {
                "teema": matter.display_reference,
                "allikas": str(target),
                "viga": missing,
                "osaline": True,
            }
        )
    record.targets_checked += 1
    record.findings_new += new
    record.findings_offered += offered
    return None


def _judge_and_tell(
    record: WatchRun,
    matter: Matter,
    findings: QuerySet[WatchFinding],
    since: dt.datetime,
    *,
    use_ai: bool,
    ai_client: Any,
    usage: Any,
) -> None:
    """The model's verdict on the unjudged of ``findings``, then the owner's bell for
    those stored from ``since`` on."""
    try:
        if use_ai:
            unjudged = list(
                findings.filter(
                    status=FindingStatus.PENDING,
                    relevance=Relevance.UNJUDGED,
                    target__source__in=SEARCHED,
                ).select_related("target")
            )
            ai.judge(matter, unjudged, usage, client=ai_client)
        # The owner's bell: what this run newly offers, less what the model
        # called unrelated (ADR 0217 §6).
        fresh = (
            findings.filter(status=FindingStatus.PENDING, created_at__gte=since)
            .exclude(relevance=Relevance.UNRELATED)
            .count()
        )
        with transaction.atomic():
            notices.notify(matter, fresh)
    except Exception as error:
        logger.exception("register watch: judging or telling %s", matter.display_reference)
        record.errors.append({"teema": matter.display_reference, "viga": _error_text(error)})


def _second_try(
    record: WatchRun,
    again: list[_Failed],
    *,
    use_ai: bool,
    ai_client: Any,
    usage: Any,
    today: dt.date,
) -> None:
    """Ask once more what met a passing fault, after every Teema was read (ADR 0217).

    A ministry's search can time out for minutes and then answer again. A search that
    now answers takes its error off the run's log; one that fails again keeps it. A
    register that fails `SECOND_TRY_FAILURES` times in a row is down, not slow, and is
    left for the next night. Only what this pass stored is judged and told, so nothing
    is sent to the model or counted in the owner's bell twice.
    """
    in_a_row: dict[str, int] = {}
    for matter, failures in groupby(again, key=attrgetter("matter")):
        # The run has gone on for minutes: a Teema closed or restricted since is not searched for.
        if not watched_matters().filter(pk=matter.pk).exists():
            continue
        began = timezone.now()
        answered = False
        for failed in failures:
            source = failed.target.source
            if in_a_row.get(source, 0) >= SECOND_TRY_FAILURES:
                continue
            if http.out_of_time():
                break
            lines = len(record.errors)
            if _check(record, matter, failed.target, today=today) is None:
                in_a_row[source] = 0
                answered = True
                record.errors.remove(failed.line)
            else:
                in_a_row[source] = in_a_row.get(source, 0) + 1
                # Still one unread search: the first line stands for both tries.
                del record.errors[lines:]
        if answered:
            _judge_and_tell(
                record,
                matter,
                WatchFinding.objects.filter(matter=matter, created_at__gte=began),
                began,
                use_ai=use_ai,
                ai_client=ai_client,
                usage=usage,
            )
            _add_links(record, matter)


def _add_links(record: WatchRun, matter: Matter) -> None:
    """The exact-match `Menetluse link`s the night found (ADR 0244); off unless switched on.

    Nothing here may fail the night: whatever goes wrong is written in the run's log.
    """
    from app.register_watch import auto_links

    if not auto_links.enabled() or not outbound.may_send(matter):
        return
    try:
        auto_links.apply(auto_links.proposals_for(matter))
    except Exception as error:
        logger.exception("register watch: links of %s", matter.display_reference)
        record.errors.append({"teema": matter.display_reference, "viga": _error_text(error)})


def run(
    matters: Iterable[Matter] | None = None,
    *,
    use_ai: bool = True,
    ai_client: Any = None,
    today: dt.date | None = None,
) -> WatchRun:
    """Check every watched Teema once and record the run.

    One run at a time (`ALREADY_RUNNING`). A failure on one Teema or source is
    recorded and the run continues; a failure of the run itself closes it as
    stopped (``katkes``) before it is raised, so the log never shows a stopped
    run as clean.
    """
    today = today or timezone.localdate()
    with _one_run_at_a_time():
        record = WatchRun.objects.create(started_at=timezone.now())
        usage = ai.Usage()
        again: list[_Failed] = []
        if use_ai and ai.enabled():
            usage.model = str(getattr(settings, "REGISTER_WATCH_AI_MODEL", ""))
        try:
            for matter in (
                matters
                if matters is not None
                else watched_matters()
                .select_related("classification_suggestion__sender")
                .prefetch_related("source_organisations")
                # The longest unasked first: a night that runs out of time leaves the
                # ones it asked last, and the next night begins with them.
                .annotate(
                    asked_at=Min("watch_targets__updated_at", filter=Q(watch_targets__active=True))
                )
                .order_by(F("asked_at").asc(nulls_first=True), "reference_year", "reference_number")
            ):
                if http.out_of_time():
                    record.errors.append(_stopped_at_the_deadline())
                    break
                _watch_matter(
                    record,
                    matter,
                    use_ai=use_ai,
                    ai_client=ai_client,
                    usage=usage,
                    today=today,
                    again=again,
                )
                _add_links(record, matter)
            _second_try(record, again, use_ai=use_ai, ai_client=ai_client, usage=usage, today=today)
        except BaseException as error:
            record.errors.append({"viga": f"Kontroll katkes: {_error_text(error)}", "katkes": True})
            _close(record, usage)
            raise
        _close(record, usage)
    return record


def _stopped_at_the_deadline() -> dict[str, Any]:
    """The run's one line when its time ran out (ADR 0231): not a stop (``katkes``)
    — what was read is kept and recorded — but not a whole night either."""
    return {"viga": f"Kontroll peatus: {http.OUT_OF_TIME}", "ajapiir": True}


def _close(record: WatchRun, usage: Any) -> None:
    record.ai_calls = usage.calls
    record.ai_input_tokens = usage.input_tokens
    record.ai_output_tokens = usage.output_tokens
    record.ai_model = usage.model[:80]
    record.ai_judged = usage.judged
    record.ai_failures = usage.failures
    if usage.failures:
        record.errors.append(
            {
                "allikas": "Claude",
                "viga": f"{usage.failures} päringut ebaõnnestus: {usage.last_failure}",
            }
        )
    record.finished_at = timezone.now()
    record.save()


# -- is it working ------------------------------------------------------------------

#: The nightly run is due every 24 hours; a finished run older than this is missed.
STALE_AFTER = dt.timedelta(hours=30)


@dataclass(frozen=True)
class Health:
    ok: bool
    #: For `production_status`: counts, in English like its other rows.
    detail: str = ""
    #: For Haldus: what is wrong, in the page's words; empty when nothing is.
    problem: str = ""


def _plural(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def run_summary(errors: list[Any], ai_failures: int) -> str:
    """A finished run's problems for a green `production_status` row, by kind.

    A partly read source (``osaline``), a stop at the step's time limit
    (``ajapiir``) and a source that could not be read at all are different
    things: the row stays green for each (the run finished and read something),
    and the nightly cycle's row says whether the night was PARTIAL. Before
    TQ-D1-02 all of them were «N errors», so a partly read Kliima register read
    as a source failure on a green row beside a red nightly row.
    """
    partial = sum(1 for e in errors if isinstance(e, dict) and e.get("osaline"))
    out_of_time = any(isinstance(e, dict) and e.get("ajapiir") for e in errors)
    failed = len(errors) - partial - int(out_of_time)
    parts = []
    if failed:
        parts.append(_plural(failed, "error", "errors"))
    if partial:
        parts.append(_plural(partial, "source partly read", "sources partly read"))
    if out_of_time:
        parts.append("stopped at its time limit")
    if ai_failures:
        parts.append(_plural(ai_failures, "AI failure", "AI failures"))
    return ", ".join(parts)


#: The watch is a step of the nightly cycle (ADR 0229, `app.core.nightly_schedule`):
#: the first run is due in the first cycle at or after the moment the watch was
#: switched on, and missed once that cycle's finish-by for the watch has passed.


class WatchSwitchError(ValueError):
    """``JURISTID_REGISTER_WATCH_ENABLED_AT`` is set but unusable: not a moment,
    or a moment still to come (a typo there would hide a missing schedule)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def watch_switched_on_at(now: dt.datetime | None = None) -> dt.datetime | None:
    """When the watch was switched on here: the later of the release that applied
    `register_watch` 0001 and ``REGISTER_WATCH_ENABLED_AT`` (the operator's
    record of turning ``JURISTID_REGISTER_WATCH_FETCH`` on, when that happened
    after the release; the switch is on by default, so normally it is not set)."""
    from django.db.migrations.recorder import MigrationRecorder

    row = (
        MigrationRecorder.Migration.objects.filter(app="register_watch", name="0001_initial")
        .only("applied")
        .first()
    )
    moments = [row.applied] if row is not None else []
    declared = (getattr(settings, "REGISTER_WATCH_ENABLED_AT", "") or "").strip()
    if declared:
        try:
            moment = dt.datetime.fromisoformat(declared.replace("Z", "+00:00"))
        except ValueError as error:
            raise WatchSwitchError("is not a date and time") from error
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=dt.UTC)
        if moment > (now or timezone.now()):
            raise WatchSwitchError("is in the future")
        moments.append(moment)
    return max(moments) if moments else None


def first_run_due(switched_on: dt.datetime) -> dt.datetime:
    """The moment the first scheduled run counts as missed: the finish-by of the
    register watch in the first nightly cycle (00:00 Tallinn) at or after
    ``switched_on`` (`nightly_schedule.step_due`)."""
    from app.core import nightly_schedule

    return nightly_schedule.step_due("register-watch", switched_on)


def watch_health(now: dt.datetime | None = None) -> Health:
    """Did the register watch run, finish and read anything? For `production_status`.

    Counts only, never a Teema or a register's words. Fetching switched off
    (tests, CI, a recovery rehearsal) is green ``off``. With fetching on and no
    run yet, it is green ``not run yet`` until the first scheduled run was due
    (`first_run_due` from `watch_switched_on_at`), then red ``never run``: a
    schedule that was never installed must not stay green for ever, and a watch
    switched on yesterday evening is not late before tonight's run (coordinator
    QA 2026-11-20, QA-NEW-05).
    """
    if not getattr(settings, "REGISTER_WATCH_FETCH", False):
        return Health(True, "off")
    now = now or timezone.now()
    latest = WatchRun.objects.order_by("-started_at").first()
    if latest is not None and latest.aborted:
        return Health(False, "last run stopped before its end", "Viimane kontroll katkes.")
    finished = WatchRun.objects.filter(finished_at__isnull=False).order_by("-finished_at").first()
    if finished is None:
        # No run has finished yet: the first one is not late before it was due —
        # whether it has not started or is still running (review of #659).
        try:
            switched_on = watch_switched_on_at(now)
        except WatchSwitchError as error:
            return Health(
                False,
                f"JURISTID_REGISTER_WATCH_ENABLED_AT {error.reason}",
                "Registrite jälgimise sisselülitamise aeg on vigaselt seadistatud.",
            )
        if switched_on is not None and now < first_run_due(switched_on):
            return Health(True, "first run in progress" if latest else "not run yet")
        return Health(
            False,
            "never run" if latest is None else "no finished run in 30 h",
            "Registrite jälgimine on sisse lülitatud, kuid ükski kontroll pole veel käinud."
            if latest is None
            else "Üle 30 tunni pole ükski kontroll lõpuni jõudnud.",
        )
    if finished.finished_at is None or finished.finished_at < now - STALE_AFTER:
        return Health(
            False, "no finished run in 30 h", "Üle 30 tunni pole ükski kontroll lõpuni jõudnud."
        )
    if finished.targets_checked == 0 and finished.errors:
        return Health(
            False,
            f"last run read no source ({len(finished.errors)} errors)",
            "Viimane kontroll ei saanud lugeda ühtki registrit.",
        )
    return Health(True, run_summary(list(finished.errors or []), int(finished.ai_failures or 0)))


# -- the lawyer's side -------------------------------------------------------------


def pending_for(user: Any) -> QuerySet[WatchFinding]:
    """Findings waiting on Teemad the reader may see, newest first."""
    return (
        WatchFinding.objects.filter(
            status=FindingStatus.PENDING,
            matter__in=Matter.objects.visible_to(user).filter(
                is_open=True, deleted_at__isnull=True
            ),
        )
        .select_related("matter", "target", "matter__owner")
        .order_by("-occurred_on", "matter__reference_year", "matter__reference_number", "pk")
    )


def own_pending(user: Any, pk: Any) -> WatchFinding | None:
    return pending_for(user).filter(pk=pk).first()


def with_comment(comment: str, provenance: str) -> str:
    """The lawyer's comment, then where the document came from."""
    comment = (comment or "").strip()
    return f"{comment}\n\n{provenance}" if comment else provenance


def _one_line(value: Any) -> str:
    """A file name as one plain line: control characters and line breaks become spaces."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(value or ""))
    return " ".join(text.split())[:200]


def _register_url(url: str) -> bool:
    """An address written into a note: https, on one of the register door's own hosts."""
    from urllib.parse import urlsplit

    from app.register_watch.sources.http import ALLOWED_HOSTS

    if any(ch.isspace() or not ch.isprintable() for ch in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and parts.netloc in ALLOWED_HOSTS


def _provenance(finding: WatchFinding, missed_links: Any = ()) -> str:
    parts = [finding.target.get_source_display()]
    if finding.detail:
        parts.append(finding.detail)
    line = " · ".join(parts)
    text = f"{line}\n{finding.url}" if finding.url else line
    links = []
    for one in missed_links:
        if not isinstance(one, dict):
            continue
        name = _one_line(one.get("name"))
        url = str(one.get("url") or "")
        if name and _register_url(url):
            links.append(f"{name}: {url}")
    if links:
        text += "\n\nRegistri failid, mida ei saanud lisada:\n" + "\n".join(links)
    return text


@transaction.atomic
def add_to_teema(
    finding: WatchFinding,
    *,
    actor: Any,
    comment: str = "",
    uploads: Any = (),
    missed_links: Any = (),
) -> WatchFinding:
    """Record the finding on its Teema as a `Menetluse areng`, through `+ Märge`'s use case.

    ``comment`` is the lawyer's own words, put first in the note, and
    ``uploads`` the register's own files (`register_files.fetch`), attached to
    it as `+ Märge` attaches a person's (owner, 2026-11-22). ``missed_links``
    (``[{name, url}]``) are the register files that did not come — refused,
    too slow or past the time budget (HR-04) — written under the source so the
    note still leads to them. Nothing is fetched here: the caller fetches
    before this transaction takes its row lock.
    """
    from app.matters.workspace import add_procedural_development

    locked = (
        WatchFinding.objects.select_for_update()
        .select_related("target", "matter")
        .get(pk=finding.pk)
    )
    if locked.status != FindingStatus.PENDING:
        raise DomainError(ALREADY_DECIDED)
    result = add_procedural_development(
        matter=locked.matter,
        author=actor,
        title=locked.title,
        occurred_on=locked.occurred_on,
        note=with_comment(comment, _provenance(locked, missed_links)),
        uploads=list(uploads),
    )
    locked.status = FindingStatus.ADDED
    locked.decided_by = actor
    locked.decided_at = timezone.now()
    locked.development = result.record
    locked.save(update_fields=["status", "decided_by", "decided_at", "development", "updated_at"])
    return locked


@transaction.atomic
def dismiss(finding: WatchFinding, *, actor: Any) -> WatchFinding:
    locked = WatchFinding.objects.select_for_update().get(pk=finding.pk)
    if locked.status != FindingStatus.PENDING:
        raise DomainError(ALREADY_DECIDED)
    locked.status = FindingStatus.DISMISSED
    locked.decided_by = actor
    locked.decided_at = timezone.now()
    locked.save(update_fields=["status", "decided_by", "decided_at", "updated_at"])
    return locked


# -- the search phrase -------------------------------------------------------------

PHRASE_MAX = 80


@transaction.atomic
def set_phrase(matter: Any, *, source: str, text: str) -> WatchTarget | None:
    """A lawyer's words for one register, or none at all (the search off).

    The words replace whatever the Teema was searched by in that register; the
    title is never read for it again. Words used before are taken up again with
    what they had already found, so nothing is offered twice.
    """
    if source not in PHRASED:
        raise DomainError("Tundmatu register.")
    clean = " ".join((text or "").split())[:PHRASE_MAX]
    now = timezone.now()
    WatchTarget.objects.filter(
        matter=matter, source=source, origin__in=PHRASE_ORIGINS, active=True
    ).update(active=False, updated_at=now)
    if not clean:
        if not WatchTarget.objects.filter(
            matter=matter, source=source, origin__in=PHRASE_ORIGINS
        ).exists():
            # Remember "off", so the title is not searched in this register again.
            WatchTarget.objects.create(
                matter=matter,
                source=source,
                identifier="",
                origin=TargetOrigin.PERSON,
                active=False,
            )
        return None
    target, created = WatchTarget.objects.get_or_create(
        matter=matter,
        source=source,
        identifier=clean,
        defaults={"label": clean, "origin": TargetOrigin.PERSON},
    )
    if not created:
        target.active = True
        target.origin = TargetOrigin.PERSON
        target.label = clean
        target.save(update_fields=["active", "origin", "label", "updated_at"])
    return target
