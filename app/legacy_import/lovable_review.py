"""What changed in Lovable from one night to the next (docs/adr/0192 §11).

Read-only. The page `Uuendused → Lovable` asks two different questions of the
records the nightly synchronisation already keeps, and this module keeps them
apart:

1. **What changed in Lovable?** One night's stored snapshot against the snapshot
   of the nightly run before it — source against source, through the same
   canonical extractors the reconciliation uses (`SOURCE_FIELDS`), so a
   re-spaced sentence or a re-written date is not a change. A held change that
   stays pending for five nights changed in Lovable once, and is shown once.
2. **What did Juristid do with it?** The run's own `LovableSyncDecision` rows.
   "Uuendatud" is said only where an `APPLIED` decision exists: that row is
   written in the same transaction as the write it records, and a Teema whose
   write failed is rolled back whole, row included (§6). "Juristides juba sama"
   is said only where the reconciliation recorded that Juristid converged
   (`ALREADY_CONVERGED`); an operator's resolution is "Lahendatud käsitsi". A
   field the night never compared — its topic was re-numbered or missing, or
   the run stopped before it recorded anything — is "Ei võrreldud", never
   "sama" (audit 2026-10-28 B-01, C-08). A night whose run failed is never the
   baseline the next night is compared with.

Only scheduled runs are nights. A manual run and a `Kontrolli muudatusi` check
are not on this page (Haldus shows them); a manual run's write is still found
and named when it carried a change the next night shows. Nothing here reaches
Lovable, writes a row, or reads a field ADR 0192 excludes: the snapshot never
held `markmed` or `mitteametlik_arvamus`, and only `SOURCE_FIELDS` are compared.

A Teema whose cohort was enrolled after the night it is compared with
(docs/adr/0202 §6) is not a Lovable change: it is shown as entering the
comparison (``ENROLLED``), never as a field edit, a new topic or one back in
the reading.

Every Teema passes `Matter.objects.visible_to(reader)`. One that does not is
neither named nor linked nor counted on its own: the night says only how many
it held back. A deleted (tombstoned) Teema is left out entirely, as every other
list leaves it (docs/adr/0096).
"""

from __future__ import annotations

import datetime as dt
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from django.db.models import Q
from django.utils import timezone

from app.legacy_import.lovable_review_models import LovableNightDerivation
from app.legacy_import.lovable_source import SourceError, verify_snapshot
from app.legacy_import.lovable_sync import (
    RESOLVED_PREFIX,
    SNAPSHOT_RETENTION_DAYS,
    SOURCE_FIELDS,
    TALLINN,
    VERIFY_MISMATCH,
    VERIFY_STOPPED,
    is_baseline_run,
    name_key,
    run_reconciled,
)
from app.legacy_import.lovable_sync_labels import LOVABLE_FIELD_LABELS, LOVABLE_REASONS
from app.legacy_import.lovable_sync_models import (
    LovableSyncBaselineArchive,
    LovableSyncCohort,
    LovableSyncDecision,
    LovableSyncRun,
    LovableSyncSnapshot,
    LovableSyncState,
    SyncMode,
    SyncOutcome,
    SyncRunStatus,
    SyncTrigger,
)

#: Nights shown before «Näita vanemaid».
DEFAULT_NIGHTS = 7

#: The order a Teema's changed fields are listed in: how a lawyer reads a row.
FIELD_ORDER = (
    "title",
    "owner",
    "stage",
    "next_action_text",
    "next_action_date",
    "opinion_deadline",
    "received",
    "sent",
    "sent_date",
    "addressee",
    "legal_act",
    "koda_initiative",
    "operational_scope",
    "commencements",
    "onenote_link",
)

#: A topic that entered the comparison because its cohort was enrolled after
#: the previous night (docs/adr/0202 §6): nothing changed in Lovable.
ENROLLED = "ENROLLED"

#: What Juristid did with a change, in the page's words.
APPLIED = "APPLIED"
NOT_APPLIED = "NOT_APPLIED"
REVIEW = "REVIEW"
CONFLICT = "CONFLICT"
SAME = "SAME"
RESOLVED = "RESOLVED"
NOT_COMPARED = "NOT_COMPARED"
LOCAL = "LOCAL"
FAILED = "FAILED"
UNKNOWN = "UNKNOWN"

RESULT_LABELS = {
    APPLIED: "Uuendatud",
    NOT_APPLIED: "Rakendamata",
    REVIEW: "Vajab ülevaatamist",
    CONFLICT: "Vastuolu",
    SAME: "Juristides juba sama",
    RESOLVED: "Lahendatud käsitsi",
    NOT_COMPARED: "Ei võrreldud",
    LOCAL: "Juristides muudetud",
    FAILED: "Viga",
    UNKNOWN: "Teadmata",
}

_FROM_OUTCOME = {
    SyncOutcome.ELIGIBLE: NOT_APPLIED,
    SyncOutcome.REVIEW_REQUIRED: REVIEW,
    SyncOutcome.CONFLICT: CONFLICT,
    SyncOutcome.ALREADY_CONVERGED: SAME,
    SyncOutcome.LOCAL_TEST_CHANGE: LOCAL,
    SyncOutcome.FAILED: FAILED,
}

STATUS_LABELS = {
    SyncRunStatus.SUCCEEDED: "Õnnestus",
    SyncRunStatus.REVIEW_ONLY: "Peatatud: eelnõude töölauale ei kirjutatud",
    SyncRunStatus.FAILED: "Ebaõnnestus",
    SyncRunStatus.RUNNING: "Käib",
}

#: Why an eligible change was not written, by the run's own record.
_HELD_BY_RUN = {
    "CIRCUIT_BREAKER": "Liiga palju muudatusi korraga; öö jäi kirjutamata.",
    "NO_VERIFIED_BACKUP": "Värsket kontrollitud varukoopiat polnud; öö jäi kirjutamata.",
}
COMPARE_ONLY_NOTE = "Võrdlusrežiim: eelnõude töölauale ei kirjutata."
VERIFY_STOPPED_NOTE = (
    "Jäi kirjutamata: selle öö varasema teema tagasilugemine ebaõnnestus ja öö peatati."
)
VERIFY_FAILED_NOTE = "Kirjutati, kuid tagasilugemine ei vastanud kirjutatule; vaata teema üle."
WRITE_FAILED_NOTE = "Teema kirjutamine ebaõnnestus; eelnõude töölaual ei muudetud midagi."
#: Why a field was not compared, by the topic's own recorded `*` decision.
NOT_COMPARED_NOTES = {
    "IDENTIFIER_CHANGED": "Teema number muutus Lovable'is; välju ei võrreldud.",
    "SOURCE_MISSING": "Teemat polnud Lovable'i lugemises; välju ei võrreldud.",
}
NOT_RECONCILED_NOTE = "Öö katkes enne eelnõude töölauaga võrdlemist ({code})."
NOT_RECONCILED = (
    "Sünkroonimine katkes pärast Lovable'i lugemist: muudatusi ei võrreldud eelnõude töölauaga "
    "ja seda lugemist ei kasutata järgmise öö võrdluses."
)
VERIFY_STOPPED_NIGHT = (
    "Öö peatati: kirjutatud teema tagasilugemine ei vastanud kirjutatule, järgmisi teemasid "
    "ei kirjutatud. Seda lugemist ei kasutata järgmise öö võrdluses."
)
UNEXPLAINED_NOTE = "Selle öö võrdlus ei salvestanud selle välja kohta otsust."
REBASED_NOTE = (
    "Lovable'i registri ümberehitus viis teema selle lugemise seisu; "
    "uus lähtekoht ja eelnõude töölaud on kooskõlas."
)

NO_CHANGES = "Lovable'is ei tuvastatud muudatusi."
GONE_NOTE = (
    "{n} muudatust teemadel, mida eelnõude töölaual enam ei sünkroonita (asendatud või "
    "kustutatud); "
    "neid siin ei näidata."
)
FIRST_READING = "Esimene öine lugemine: see on lähtepunkt. Muudatusi näeb alates järgmisest ööst."
NOT_READ = "Sel ööl Lovable'i andmeid ei loetud, seega ei saa öelda, kas midagi muutus."
EXPIRED = "Eelmise öö andmeid enam ei hoita, seega võrdlust ei saa näidata."
NOT_VERIFIABLE = "Öö salvestatud andmed ei läbinud kontrolli, seega võrdlust ei saa näidata."
#: A night whose derived comparison its step has not stored (audit PERF-03).
NOT_STORED = "NOT_STORED"
NOT_STORED_NOTE = (
    "Selle öö võrdlus puudub: öine töö pole seda veel salvestanud. "
    "Võrdlus ilmub pärast järgmist öist sünkroonimist."
)


# ---------------------------------------------------------------------------
# Values as a reader sees them
# ---------------------------------------------------------------------------


def _day(value: str) -> str:
    try:
        return dt.date.fromisoformat(value).strftime("%d.%m.%Y")
    except ValueError:
        return value


def shown(name: str, value: Any) -> str:
    """One canonical source value as text. Never markup: the template escapes it."""
    if value is None or value == "" or value == []:
        return "—"
    if isinstance(value, bool):
        return "Jah" if value else "Ei"
    if name == "commencements":
        parts = []
        for kind, day, note in value:
            text = " ".join(p for p in (kind, _day(day) if day else "") if p) or "—"
            parts.append(f"{text} ({note})" if note else text)
        return "; ".join(parts)
    text = str(value)
    if text.startswith("?"):
        return text[1:]
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return _day(text)
    return text


def _key(name: str, value: Any) -> Any:
    """What two values are compared as: the reconciliation's canonical form, and
    for a name Lovable's own `raw_norm` (case and diacritics are not a change)."""
    if name == "owner":
        return name_key(value)
    return value


def canonical(bundle: dict[str, Any]) -> dict[str, Any]:
    return {name: SOURCE_FIELDS[name](bundle) for name in FIELD_ORDER}


# ---------------------------------------------------------------------------
# The page's shapes
# ---------------------------------------------------------------------------


@dataclass
class FieldChange:
    name: str
    label: str
    before: str
    after: str
    result: str
    result_label: str
    note: str = ""


@dataclass
class TopicChange:
    reference: str
    title: str
    matter_id: Any
    #: CHANGED (fields moved), MISSING (gone from the reading), BACK (in it
    #: again), ENROLLED (its cohort joined the comparison since the last night).
    kind: str = "CHANGED"
    fields: list[FieldChange] = field(default_factory=list)
    #: Lovable's `nr` before → after, when the topic was re-numbered there.
    renumbered: tuple[str, str] | None = None


@dataclass
class Night:
    run: LovableSyncRun
    started_local: str
    status_label: str
    failed: bool
    mode_note: str
    #: BASELINE, COMPARED, NO_SNAPSHOT (this night read nothing), UNAVAILABLE
    #: (the earlier snapshot is gone or does not verify), NOT_STORED (the
    #: night's comparison was never stored: «puudub», audit PERF-03).
    comparison: str
    message: str = ""
    #: Said above the changes when the run did not reconcile (`run_reconciled`).
    warning: str = ""
    baseline_local: str = ""
    topics: list[TopicChange] = field(default_factory=list)
    hidden: int = 0
    #: Teemad that entered the comparison this night (`ENROLLED`), shown or
    #: not; never counted as changed or hidden changes.
    enrolled: int = 0
    #: Source changes this night on topics whose state that night no longer
    #: exists (a replaced or deleted Teema, docs/adr/0203): counted, not shown.
    gone: int = 0

    @property
    def changed_topics(self) -> int:
        return sum(1 for t in self.topics if t.kind != ENROLLED)

    @property
    def changed_fields(self) -> int:
        return sum(len(t.fields) for t in self.topics)

    @property
    def applied(self) -> int:
        return sum(1 for t in self.topics for f in t.fields if f.result == APPLIED)

    @property
    def attention(self) -> int:
        return sum(
            1 for t in self.topics for f in t.fields if f.result in (REVIEW, CONFLICT, FAILED)
        ) + sum(1 for t in self.topics if t.kind not in ("CHANGED", ENROLLED) or t.renumbered)


@dataclass
class History:
    nights: list[Night]
    older: int
    showing_all: bool
    retention_days: int = SNAPSHOT_RETENTION_DAYS


# ---------------------------------------------------------------------------
# Building it
# ---------------------------------------------------------------------------


def _local(moment: dt.datetime | None) -> str:
    if moment is None:
        return ""
    return moment.astimezone(TALLINN).strftime("%d.%m.%Y kell %H.%M")


# A finished night never changes (quality audit QA26-PERF-02): a stored
# snapshot is written once and only ever deleted by retention, so whether it
# verifies, and what changed between two of them, is worked out once — by the
# scheduled night itself (`persist_night_derivations`, audit PERF-03) — and the
# pages read that row (`LovableNightDerivation`). A worker keeps the parsed
# answer of the rows it read as a second level only.


@dataclass(frozen=True)
class TopicDelta:
    """One topic's difference between two readings: present in each, a new
    number, and the fields whose compared value changed ``(name, was, now)``."""

    old_present: bool
    new_present: bool
    renumbered: tuple[str, str] | None
    fields: tuple[tuple[str, Any, Any], ...]


@dataclass(frozen=True)
class NightDelta:
    #: Only the topics that differ (an unchanged topic is in neither list).
    changes: dict[str, TopicDelta]
    #: Every topic the later reading holds.
    after_ids: frozenset[str]


_CACHE_SIZE = 128
_DELTAS: OrderedDict[str, NightDelta] = OrderedDict()


def _remember(cache: OrderedDict, key: Any, value: Any) -> Any:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > _CACHE_SIZE:
        cache.popitem(last=False)
    return value


def derivation_key(stored: LovableSyncSnapshot, before: LovableSyncSnapshot | None) -> str:
    """Both readings by primary key and digest: another baseline, or a reading
    stored again, is another key."""
    tail = f"{before.pk}:{before.sha256}" if before is not None else "-"
    return f"{stored.pk}:{stored.sha256}|{tail}"


def delta_as_json(delta: NightDelta) -> tuple[dict[str, Any], list[str]]:
    changes = {
        source_id: [
            change.old_present,
            change.new_present,
            list(change.renumbered) if change.renumbered is not None else None,
            [[name, was, now] for name, was, now in change.fields],
        ]
        for source_id, change in delta.changes.items()
    }
    return changes, sorted(delta.after_ids)


def delta_from_json(changes: dict[str, Any], after_ids: list[str]) -> NightDelta:
    return NightDelta(
        changes={
            source_id: TopicDelta(
                bool(old_present),
                bool(new_present),
                (str(renumbered[0]), str(renumbered[1])) if renumbered else None,
                tuple((name, was, now) for name, was, now in fields),
            )
            for source_id, (old_present, new_present, renumbered, fields) in changes.items()
        },
        after_ids=frozenset(after_ids),
    )


def _verifies(document: dict[str, Any]) -> bool:
    try:
        verify_snapshot(document)
    except SourceError:
        return False
    return True


def _stored_delta(key: str) -> NightDelta | None:
    """The stored comparison under ``key``, or None when it is gone (retention
    between the page's two reads)."""
    if key in _DELTAS:
        _DELTAS.move_to_end(key)
        return _DELTAS[key]
    found = (
        LovableNightDerivation.objects.filter(key=key).values_list("changes", "after_ids").first()
    )
    if found is None:
        return None
    changes, after_ids = found
    return _remember(_DELTAS, key, delta_from_json(changes or {}, after_ids or []))


def night_delta(before: dict[str, Any], after: dict[str, Any]) -> NightDelta:
    """What differs between two readings' cohorts, topic by topic."""
    changes: dict[str, TopicDelta] = {}
    for source_id in set(before) | set(after):
        old, new = before.get(source_id), after.get(source_id)
        if old is None or new is None:
            changes[source_id] = TopicDelta(old is not None, new is not None, None, ())
            continue
        old_nr, new_nr = str(old["row"].get("nr") or ""), str(new["row"].get("nr") or "")
        was, now = canonical(old), canonical(new)
        fields = tuple(
            (name, was[name], now[name])
            for name in FIELD_ORDER
            if _key(name, was[name]) != _key(name, now[name])
        )
        renumbered = (old_nr, new_nr) if old_nr != new_nr else None
        if fields or renumbered is not None:
            changes[source_id] = TopicDelta(True, True, renumbered, fields)
    return NightDelta(changes=changes, after_ids=frozenset(after))


def _elsewhere(run: LovableSyncRun, night: LovableSyncRun) -> str:
    """Where a write or a convergence happened, when not in the night itself."""
    if run.pk == night.pk:
        return ""
    if run.trigger == SyncTrigger.MANUAL:
        return f"Käsitsi käivitusel {_local(run.started_at)}."
    return f"Käivitusel {_local(run.started_at)}."


def _result(
    name: str,
    after: Any,
    *,
    decision: LovableSyncDecision | None,
    topic: LovableSyncDecision | None,
    applied_in: LovableSyncRun | None,
    converged_in: LovableSyncRun | None,
    resolved_at: dt.datetime | None,
    night: LovableSyncRun,
    reconciled: bool,
    rebased: bool = False,
) -> tuple[str, str]:
    """One changed field's answer, from recorded evidence only.

    ``topic`` is the Teema's own ``*`` decision that night (SOURCE_MISSING,
    IDENTIFIER_CHANGED, FAILED), ``reconciled`` whether the run recorded its
    reconciliation at all. With no evidence the answer is never «sama»."""
    topic_outcome = topic.outcome if topic is not None else ""
    if applied_in is not None:
        if topic is not None and topic.reason == VERIFY_MISMATCH:
            return FAILED, VERIFY_FAILED_NOTE
        return APPLIED, _elsewhere(applied_in, night)
    if resolved_at is not None:
        return RESOLVED, f"Lahendati {_local(resolved_at)}; eelnõude töölaual jäi oma väärtus."
    if topic_outcome in NOT_COMPARED_NOTES:
        return NOT_COMPARED, NOT_COMPARED_NOTES[topic_outcome]
    if not reconciled:
        code = (night.error or "").split(":")[0] or night.status
        return NOT_COMPARED, NOT_RECONCILED_NOTE.format(code=code)
    if decision is None:
        if converged_in is not None:
            return SAME, _elsewhere(converged_in, night)
        if rebased:
            # The rebuild re-seeded this Teema's baseline from a reading that
            # already held the value (docs/adr/0202 §6), and the night found
            # nothing to record: Lovable, the baseline and Juristid agree.
            return SAME, REBASED_NOTE
        # Not recorded, with no write, convergence or resolution to explain it:
        # the night gives no evidence either way, so it is not said to be «sama».
        return UNKNOWN, UNEXPLAINED_NOTE
    outcome = SyncOutcome(decision.outcome)
    if outcome == SyncOutcome.ELIGIBLE and topic_outcome == SyncOutcome.FAILED:
        return FAILED, WRITE_FAILED_NOTE
    result = _FROM_OUTCOME.get(outcome, UNKNOWN)
    if result == NOT_APPLIED:
        if decision.reason == VERIFY_STOPPED:
            return result, VERIFY_STOPPED_NOTE
        if night.mode == SyncMode.COMPARE:
            return result, COMPARE_ONLY_NOTE
        held = _HELD_BY_RUN.get((night.error or "").split(":")[0])
        return result, held or ""
    return result, LOVABLE_REASONS.get(decision.reason, "")


def _matching(
    rows: list[tuple[Any, Any]], name: str, value: Any, *, after: dt.datetime | None = None
) -> Any:
    """The first recorded (when, source) whose source is ``value``."""
    for when, source in rows:
        moment = when.started_at if isinstance(when, LovableSyncRun) else when
        if after is not None and moment < after:
            continue
        if _key(name, source) == _key(name, value):
            return when
    return None


def _compare(
    night: Night,
    delta: NightDelta,
    *,
    states: dict[str, LovableSyncState],
    visible: dict[Any, Any],
    live: set[Any],
    decisions: dict[tuple[Any, str], LovableSyncDecision],
    applied: dict[tuple[Any, str], list[tuple[LovableSyncRun, Any]]],
    converged: dict[tuple[Any, str], list[tuple[LovableSyncRun, Any]]],
    resolutions: dict[tuple[Any, str], list[tuple[dt.datetime, Any]]],
    baseline_started: dt.datetime | None = None,
    rebased: frozenset[Any] = frozenset(),
    late: frozenset[Any] = frozenset(),
    entering: frozenset[Any] = frozenset(),
) -> None:
    run = night.run
    reconciled = run_reconciled(run)
    # Only a topic that differs can say anything, and a Teema entering the
    # synchronisation whatever its topic did (unchanged topics are skipped
    # exactly as before: no field, no new number, not entering).
    entering_ids = {
        source_id
        for source_id, s in states.items()
        if s.pk in entering and source_id in delta.after_ids
    }
    for source_id in sorted(set(delta.changes) | entering_ids):
        change = delta.changes.get(source_id)
        old_present = change.old_present if change is not None else True
        new_present = change.new_present if change is not None else True
        state = states.get(source_id)
        if state is None or state.matter_id not in live or state.pk in late:
            # Not a synchronised Teema any more (deleted, or replaced by a later
            # cohort whose state did not exist when this night ran): its change
            # is counted, never attributed to whatever holds the topic now.
            if change is not None and (not old_present or not new_present or change.fields):
                night.gone += 1
            continue
        matter = visible.get(state.matter_id)
        topic = TopicChange(
            reference=state.reference,
            title=matter.title if matter is not None else "",
            matter_id=state.matter_id,
        )
        if new_present and (
            (not old_present and _enrolled_since(state, baseline_started)) or state.pk in entering
        ):
            # Not synchronised at the earlier reading — whether or not Lovable's
            # topic was in it under an earlier Teema (docs/adr/0203): it enters.
            topic.kind = ENROLLED
            night.enrolled += 1
            if matter is not None:
                night.topics.append(topic)
            continue
        if not old_present or not new_present:
            topic.kind = "MISSING" if not new_present else "BACK"
        else:
            if change is None:
                continue
            topic.renumbered = change.renumbered
            for name, was, now in change.fields:
                result, note = _result(
                    name,
                    now,
                    decision=decisions.get((state.pk, name)),
                    topic=decisions.get((state.pk, "*")),
                    applied_in=_matching(applied.get((state.pk, name), []), name, now),
                    converged_in=_matching(converged.get((state.pk, name), []), name, now),
                    resolved_at=_matching(
                        resolutions.get((state.pk, name), []),
                        name,
                        now,
                        after=run.started_at,
                    ),
                    night=run,
                    reconciled=reconciled,
                    rebased=state.pk in rebased,
                )
                topic.fields.append(
                    FieldChange(
                        name=name,
                        label=LOVABLE_FIELD_LABELS.get(name, name),
                        before=shown(name, was),
                        after=shown(name, now),
                        result=result,
                        result_label=RESULT_LABELS[result],
                        note=note,
                    )
                )
            if not topic.fields and topic.renumbered is None:
                continue
        if matter is None:
            night.hidden += 1
            continue
        night.topics.append(topic)
    night.topics.sort(key=lambda t: _reference_order(t.reference))


@dataclass(frozen=True)
class _Evidence:
    """One recorded write or convergence: its run (pk, start, trigger only), the
    Teema's state, the field and the source value it matched."""

    run: LovableSyncRun
    state_id: Any
    field: str
    source: Any


def _evidence_rows(decisions: Any) -> list[_Evidence]:
    """The decisions as `_Evidence`, reading four columns and each run once."""
    rows = list(decisions.values_list("run_id", "state_id", "field", "source"))
    runs = {
        r.pk: r
        for r in LovableSyncRun.objects.filter(pk__in={run_id for run_id, *_ in rows}).only(
            "pk", "started_at", "trigger"
        )
    }
    return [
        _Evidence(runs[run_id], state_id, name, source) for run_id, state_id, name, source in rows
    ]


def _enrolled_since(state: LovableSyncState, moment: dt.datetime | None) -> bool:
    """Whether the state was enrolled after the earlier reading was taken (its
    snapshot moment: a run seeds its states before it reads)."""
    return moment is not None and state.created_at > moment


def _reference_order(reference: str) -> tuple[int, int, str]:
    year, _, number = reference.partition("_")
    if year.isdigit() and number.isdigit():
        return (-int(year), -int(number), reference)
    return (0, 0, reference)


def nightly_history(
    user: Any, *, show_all: bool = False, now: dt.datetime | None = None
) -> History:
    """The scheduled nights, newest first, each compared with the night before it."""
    from app.matters.models import Matter

    moment = now or timezone.now()
    window = moment - dt.timedelta(days=SNAPSHOT_RETENTION_DAYS)
    scheduled = list(
        LovableSyncRun.objects.filter(trigger=SyncTrigger.SCHEDULED)
        .defer("left_out")
        .order_by("-started_at")
    )
    in_window = [r for r in scheduled if r.started_at >= window]
    shown_runs = in_window if show_all else in_window[:DEFAULT_NIGHTS]
    older = len(in_window) - len(shown_runs)
    if not shown_runs:
        return History(nights=[], older=0, showing_all=show_all)

    baseline_of = _baselines_of(scheduled, shown_runs)
    snapshots = _snapshots_of(shown_runs, baseline_of)
    # The night's derived comparison, as the night stored it (audit PERF-03):
    # the readings themselves are never loaded here. Flags only; a shown
    # comparison's topics are read below, one row at a time.
    keys = {}
    for run in shown_runs:
        if run.pk in snapshots:
            baseline = baseline_of.get(run.pk)
            before = snapshots.get(baseline.pk) if baseline is not None else None
            keys[run.pk] = derivation_key(snapshots[run.pk], before)
    derived = {
        key: (verified, baseline_verified)
        for key, verified, baseline_verified in LovableNightDerivation.objects.filter(
            key__in=keys.values()
        ).values_list("key", "verified", "baseline_verified")
    }

    # Only the columns the comparison reads (quality audit QA26-PERF-02, after
    # r77): every decision row's three JSON values and its run's counts were
    # decoded on every view — 54,000 JSON documents for one page.
    states = {
        str(s.source_id): s
        for s in LovableSyncState.objects.only(
            "pk", "source_id", "matter_id", "reference", "cohort", "created_at"
        )
    }
    matter_ids = {s.matter_id for s in states.values()}
    live = set(Matter.objects.filter(pk__in=matter_ids).values_list("pk", flat=True))
    visible = {m.pk: m for m in Matter.objects.visible_to(user).filter(pk__in=matter_ids)}
    decisions: dict[Any, dict[tuple[Any, str], LovableSyncDecision]] = {
        r.pk: {} for r in shown_runs
    }
    for d in (
        LovableSyncDecision.objects.filter(run__in=shown_runs)
        .exclude(outcome=SyncOutcome.APPLIED)
        .exclude(reason__startswith=RESOLVED_PREFIX)
        .only("pk", "run_id", "state_id", "field", "outcome", "reason")
    ):
        decisions[d.run_id][(d.state_id, d.field)] = d
    # An operator's resolution (`lovable_sync resolve`) is recorded on whichever
    # run last observed the field; it answers for the night the change appeared.
    resolutions: dict[tuple[Any, str], list[tuple[dt.datetime, Any]]] = {}
    for state_id, name, created, source in (
        LovableSyncDecision.objects.filter(
            outcome=SyncOutcome.ALREADY_CONVERGED, reason__startswith=RESOLVED_PREFIX
        )
        .order_by("created_at")
        .values_list("state_id", "field", "created_at", "source")
    ):
        resolutions.setdefault((state_id, name), []).append((created, source))
    oldest = min(
        [b.started_at for b in baseline_of.values() if b is not None]
        + [r.started_at for r in shown_runs]
    )
    applied_rows = _evidence_rows(
        LovableSyncDecision.objects.filter(outcome=SyncOutcome.APPLIED, run__started_at__gt=oldest)
        .exclude(run__trigger=SyncTrigger.CHECK)
        .order_by("run__started_at")
    )
    converged_rows = _evidence_rows(
        LovableSyncDecision.objects.filter(
            outcome=SyncOutcome.ALREADY_CONVERGED, run__started_at__gt=oldest
        )
        .exclude(run__trigger=SyncTrigger.CHECK)
        .exclude(reason__startswith=RESOLVED_PREFIX)
        .order_by("run__started_at")
    )

    # When each rebased Teema's baseline was re-seeded (docs/adr/0202 §6).
    archives = list(LovableSyncBaselineArchive.objects.values_list("state_id", "archived_at"))
    # A state whose cohort was enrolled after a night read Lovable — and that a
    # rebuild did not carry over in place — did not exist that night: the topic
    # then belonged to a Teema since replaced (docs/adr/0203).
    archived = {state_id for state_id, _ in archives}
    enrolled = dict(LovableSyncCohort.objects.values_list("key", "enrolled_at"))
    state_cohorts = [(s.pk, s.cohort) for s in states.values()]

    def _joined_after(moment: dt.datetime) -> frozenset[Any]:
        return frozenset(
            pk
            for pk, cohort in state_cohorts
            if pk not in archived and enrolled.get(cohort) is not None and enrolled[cohort] > moment
        )

    nights = []
    for run in shown_runs:
        night = Night(
            run=run,
            started_local=_local(run.started_at),
            status_label=STATUS_LABELS.get(SyncRunStatus(run.status), run.status),
            failed=run.status == SyncRunStatus.FAILED,
            mode_note=COMPARE_ONLY_NOTE if run.mode == SyncMode.COMPARE else "",
            comparison="COMPARED",
        )
        nights.append(night)
        stored = snapshots.get(run.pk)
        if stored is None:
            night.comparison = "NO_SNAPSHOT"
            night.message = NOT_READ
            continue
        flags = derived.get(keys[run.pk])
        if flags is None:
            # The night's comparison was never stored (the night's step has not
            # run since, or failed): said so, never computed here, never zero.
            night.comparison = NOT_STORED
            night.message = NOT_STORED_NOTE
            continue
        verified, baseline_verified = flags
        if not verified:
            night.comparison = "NO_SNAPSHOT"
            night.message = NOT_VERIFIABLE
            continue
        baseline = baseline_of.get(run.pk)
        if baseline is None:
            earlier = [r for r in scheduled if r.started_at < run.started_at]
            if any(r.started_at < window for r in earlier):
                # An earlier night existed beyond the retention: its reading is gone.
                night.comparison = "UNAVAILABLE"
                night.message = EXPIRED
            else:
                # No earlier night ever read Lovable: this one is the starting point.
                night.comparison = "BASELINE"
                night.message = FIRST_READING
            continue
        night.baseline_local = _local(baseline.started_at)
        if not baseline_verified:
            night.comparison = "UNAVAILABLE"
            night.message = NOT_VERIFIABLE
            continue
        window_applied: dict[tuple[Any, str], list[tuple[LovableSyncRun, Any]]] = {}
        for row in applied_rows:
            if baseline.started_at < row.run.started_at <= run.started_at:
                window_applied.setdefault((row.state_id, row.field), []).append(
                    (row.run, row.source)
                )
        window_converged: dict[tuple[Any, str], list[tuple[LovableSyncRun, Any]]] = {}
        for row in converged_rows:
            if baseline.started_at < row.run.started_at <= run.started_at:
                window_converged.setdefault((row.state_id, row.field), []).append(
                    (row.run, row.source)
                )
        delta = _stored_delta(keys[run.pk])
        if delta is None:
            night.comparison = NOT_STORED
            night.message = NOT_STORED_NOTE
            continue
        if not run_reconciled(run):
            night.warning = NOT_RECONCILED
        elif (run.error or "").startswith("VERIFY"):
            night.warning = VERIFY_STOPPED_NIGHT
        _compare(
            night,
            delta,
            states=states,
            visible=visible,
            live=live,
            decisions=decisions[run.pk],
            applied=window_applied,
            converged=window_converged,
            resolutions=resolutions,
            baseline_started=baseline.snapshot_taken_at or baseline.started_at,
            late=_joined_after(run.snapshot_taken_at or run.started_at),
            entering=_joined_after(baseline.snapshot_taken_at or baseline.started_at),
            rebased=frozenset(
                state_id
                for state_id, at in archives
                if (baseline.snapshot_taken_at or baseline.started_at)
                < at
                <= (run.snapshot_taken_at or run.started_at)
            ),
        )
        if not night.changed_topics and not night.hidden:
            night.message = NO_CHANGES
        if night.gone:
            kept = "" if night.message == NO_CHANGES else night.message
            night.message = " ".join(p for p in (kept, GONE_NOTE.format(n=night.gone)) if p)
    return History(nights=nights, older=older, showing_all=show_all)


def _baselines_of(
    scheduled: list[LovableSyncRun], runs: list[LovableSyncRun]
) -> dict[Any, LovableSyncRun | None]:
    """Each of ``runs``' baseline: the nearest earlier scheduled run that read
    Lovable *and did not fail* — a failed run's reading is shown for its own
    night, but is never what the next night is measured against.
    ``scheduled`` is every scheduled run, newest first."""
    with_snapshot = set(
        LovableSyncSnapshot.objects.filter(run__in=scheduled).values_list("run_id", flat=True)
    )
    snapshot_runs = {r.pk for r in scheduled if r.pk in with_snapshot and is_baseline_run(r)}
    wanted = {r.pk for r in runs}
    baseline_of: dict[Any, LovableSyncRun | None] = {}
    for position, run in enumerate(scheduled):
        if run.pk not in wanted:
            continue
        baseline_of[run.pk] = next(
            (r for r in scheduled[position + 1 :] if r.pk in snapshot_runs), None
        )
    return baseline_of


def _snapshots_of(
    runs: list[LovableSyncRun], baseline_of: dict[Any, LovableSyncRun | None]
) -> dict[Any, LovableSyncSnapshot]:
    """The stored readings of ``runs`` and of their baselines, by run, without
    their documents."""
    needed = {r.pk for r in runs} | {b.pk for b in baseline_of.values() if b is not None}
    return {
        s.run_id: s for s in LovableSyncSnapshot.objects.filter(run_id__in=needed).defer("document")
    }


@dataclass(frozen=True)
class DerivationResult:
    """What one `persist_night_derivations` did, in counts."""

    written: int
    kept: int
    pruned: int

    def as_dict(self) -> dict[str, int]:
        return {"written": self.written, "kept": self.kept, "pruned": self.pruned}


def persist_night_derivations(*, now: dt.datetime | None = None) -> DerivationResult:
    """Store each scheduled night's derived comparison once (audit PERF-03).

    Called by the scheduled run's own step (`manage.py lovable_sync run
    --trigger scheduled`), after the run: every night in the retention window
    whose reading is stored and whose comparison is not yet, so the first night
    after a release fills the window and a night whose step failed is filled by
    the next. Idempotent: a stored night is never rewritten (its key names both
    readings), and a second call writes nothing. Rows whose reading is gone
    (retention) are deleted, so derived values never outlive the readings.

    Reads only Juristid's own tables; never reaches Lovable and never touches a
    decision, a state or a run."""
    moment = now or timezone.now()
    window = moment - dt.timedelta(days=SNAPSHOT_RETENTION_DAYS)
    scheduled = list(
        LovableSyncRun.objects.filter(trigger=SyncTrigger.SCHEDULED)
        .defer("left_out")
        .order_by("-started_at")
    )
    in_window = [r for r in scheduled if r.started_at >= window]
    baseline_of = _baselines_of(scheduled, in_window)
    snapshots = _snapshots_of(in_window, baseline_of)
    wanted: dict[str, tuple[LovableSyncSnapshot, LovableSyncSnapshot | None]] = {}
    for run in in_window:
        stored = snapshots.get(run.pk)
        if stored is None:
            continue
        baseline = baseline_of.get(run.pk)
        before = snapshots.get(baseline.pk) if baseline is not None else None
        wanted[derivation_key(stored, before)] = (stored, before)
    existing = set(
        LovableNightDerivation.objects.filter(key__in=wanted).values_list("key", flat=True)
    )
    documents: dict[Any, dict[str, Any]] = {}

    def document(snapshot: LovableSyncSnapshot) -> dict[str, Any]:
        if snapshot.pk not in documents:
            documents[snapshot.pk] = (
                LovableSyncSnapshot.objects.filter(pk=snapshot.pk)
                .values_list("document", flat=True)
                .get()
            )
        return documents[snapshot.pk]

    written = 0
    # Oldest first: a night's reading is the next night's baseline, read once;
    # at most two readings are held at a time.
    for key, (stored, before) in reversed(list(wanted.items())):
        if key in existing:
            continue
        for held in [pk for pk in documents if pk not in {stored.pk, getattr(before, "pk", None)}]:
            del documents[held]
        verified = _verifies(document(stored))
        baseline_verified = _verifies(document(before)) if before is not None else None
        changes: dict[str, Any] | None = None
        after_ids: list[str] | None = None
        if before is not None and verified and baseline_verified:
            changes, after_ids = delta_as_json(
                night_delta(
                    document(before).get("cohort") or {}, document(stored).get("cohort") or {}
                )
            )
        _row, created = LovableNightDerivation.objects.get_or_create(
            key=key,
            defaults={
                "snapshot_id": stored.pk,
                "snapshot_sha256": stored.sha256,
                "baseline_snapshot_id": before.pk if before is not None else None,
                "baseline_sha256": before.sha256 if before is not None else "",
                "verified": verified,
                "baseline_verified": baseline_verified,
                "changes": changes,
                "after_ids": after_ids,
                "derived_at": moment,
            },
        )
        written += int(created)
    live = LovableSyncSnapshot.objects.values("pk")
    pruned, _ = LovableNightDerivation.objects.filter(
        Q(~Q(snapshot_id__in=live))
        | Q(baseline_snapshot_id__isnull=False) & ~Q(baseline_snapshot_id__in=live)
    ).delete()
    return DerivationResult(written=written, kept=len(existing), pruned=pruned)
