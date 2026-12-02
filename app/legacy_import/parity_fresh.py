"""Operator-triggered, fresh-read parity (r98 final, ADR 0238 §fresh).

The stored-snapshot verification (`parity.verifier`) is the default and adds no Lovable
traffic. This module is the explicit second mode: it takes **one new consistent reading** of
Lovable through the same read-only, allowlisted, bounded access the nightly synchronisation
uses (`lovable_source`: GET only, the service login with no staff rights, a fixed table and
column allowlist, a response cap, whole-or-nothing paging, an index-cohort-index-cohort
consistency check retried a bounded number of times) and compares it with Juristid using the
independent oracle. It never calls the synchronisation planner, writes no Teema and nothing to
Lovable, and is **only ever started by a person** (`manage.py lovable_parity --fresh`): no
page load, no schedule, no hook calls it.

* **Snapshot parity vs current-source parity.** The report says which it is
  (`LovableParityReport.source`). A fresh reading is compared with the reading the last
  synchronisation stored, so a Teema edited in Lovable *since* is reported as a legitimate
  source change (CHANGED_SINCE_SYNC, new, gone, reopened, closed), not as a defect.
* **A reading that cannot be made consistent** (Lovable kept changing, an HTTP refusal, a
  gateway error that did not clear) leaves the comparison UNVERIFIED with a code; it is never
  stitched together from parts and never shown as a match.
* **A synchronisation running or finishing during the comparison** changes Juristid under it:
  the comparison is then UNVERIFIED (`SYNC_DURING_COMPARISON`).
* **The reading is cross-checked by a second, minimal path** (INTA-07 (3)). The reading itself
  comes from the synchronisation's own reader, so a reader defect (a lost child row, a dropped
  topic) would reach the night and this comparison alike. After the reading, `_raw_counts` asks
  the source again (through the transport alone, never through `lovable_source`'s reader)
  for the key columns only, and counts the rows per table and per Teema. A count that differs
  from the reading compared makes the comparisons that table reaches UNVERIFIED (never MATCH),
  named in `Report.count_drift` and in the log; a whole-table difference (the topic index) makes
  the whole comparison UNVERIFIED (`ROW_COUNT_DRIFT`). It is one more bounded set of GETs over
  the transport this mode is already given: no new access, no new credentials.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Callable
from typing import Any
from zoneinfo import ZoneInfo

from django.db.models import Count, Max

from app.legacy_import import lovable_source
from app.legacy_import.lovable_sync_models import (
    SYNC_TRIGGERS,
    LovableParityReport,
    LovableSyncRun,
    LovableSyncSnapshot,
    LovableSyncState,
    run_lock_held,
)
from app.legacy_import.parity import verifier

TALLINN = ZoneInfo("Europe/Tallinn")
MAPPING_VERSION = "parity-fresh"
#: The most Teemad one fresh comparison may read: a bound on requests, not a business rule.
MAX_TEEMAD = 5000

_ERROR_CODE = re.compile(r"^[A-Z0-9_]{1,40}$")

logger = logging.getLogger(__name__)

# -- the raw cross-check (INTA-07 (3)) ------------------------------------------------------
#: The tables a reading holds rows of, in report order, with the key columns the second path
#: asks for (never a value column: the count is what is checked). Restated here, not taken from
#: the reader, so the reader's own selection cannot lend the check its answer.
RAW_TOPIC = ("id",)
RAW_CHILDREN = {
    "topic_commencement": ("id", "topic_id"),
    "topic_responsible_change": ("id", "topic_id"),
}
RAW_LINK = ("prev_topic_id", "next_topic_id")
RAW_TABLES = ("topic", *RAW_CHILDREN, "topic_stage_link")
#: How many ids one filtered GET names (a URL-length bound, not a business rule).
RAW_CHUNK = 50
#: The reference a whole-table difference is reported under.
WHOLE_TABLE = "*"
#: Which child of a reading each child table is, in `verifier.FIELD_INPUTS`' words.
_CHILD = {"topic_commencement": "commencements", "topic_stage_link": "links"}


def _fingerprint() -> tuple[Any, ...]:
    """What a synchronisation changing Juristid underneath the comparison would move.

    The last element is whether a synchronisation is running NOW: the engine's run lock,
    read from `pg_locks` (`lovable_sync_models.run_lock_held`), not a RUNNING status — a run whose
    process was killed stays RUNNING in the ledger and would otherwise refuse every fresh
    comparison for good (INTA-06)."""
    runs = LovableSyncRun.objects.aggregate(n=Count("id"), last=Max("updated_at"))
    states = LovableSyncState.objects.aggregate(n=Count("id"), last=Max("updated_at"))
    return (
        runs["n"],
        runs["last"],
        states["n"],
        states["last"],
        run_lock_held(),
    )


def stored_reading() -> tuple[LovableSyncRun, verifier.SourceView] | None:
    """The newest reading a synchronisation stored, nightly or manual (`SYNC_TRIGGERS`, QA-01),
    of a run the engine accepts as a baseline (`BASELINE_STATUSES`, QA-04): what «changed
    since the sync» is measured from. A failed or unfinished run's reading is kept as
    evidence of what it read, never as the state Juristid was compared with."""
    from app.legacy_import.lovable_sync_models import BASELINE_STATUSES

    run = (
        LovableSyncRun.objects.filter(
            trigger__in=SYNC_TRIGGERS, snapshot__isnull=False, status__in=BASELINE_STATUSES
        )
        .order_by("-started_at")
        .first()
    )
    snapshot = LovableSyncSnapshot.objects.filter(run=run).first() if run else None
    if run is None or snapshot is None:
        return None
    return run, verifier.view_from_snapshot(snapshot.document, snapshot.taken_at, snapshot.sha256)


def _failed(
    code: str, *, mode: str, today: dt.date, eligible: int, sample: int | None, seed: str
) -> verifier.Report:
    """A comparison that could not be made: everything it would have compared is UNVERIFIED."""
    counts = dict.fromkeys(verifier.CLASSES, 0)
    counts[verifier.UNVERIFIED] = eligible
    return verifier.Report(
        mode=mode,
        today=today,
        taken_at=None,
        sha256="",
        teemad=0,
        counts=counts,
        mismatches=[],
        held=[],
        unverified=[],
        explained=[],
        source="fresh",
        eligible=eligible,
        sample_size=sample,
        seed=seed,
        error=code,
    )


def run_fresh(
    transport: Any,
    *,
    now: Callable[[], dt.datetime],
    sample: int = 0,
    seed: str = "juristid",
    record: bool = True,
    pause: Callable[[float], None] | None = None,
) -> verifier.Report:
    """One fresh-read verification. Reads Lovable (GET only) and Juristid; writes only the
    report row (`record=True`): counts and (reference, field) pairs, never a value."""
    import time

    moment = now()
    today = moment.astimezone(TALLINN).date()
    known = stored_reading()
    stored_run, stored_view = known if known else (None, None)
    states = {str(s.source_id): s.reference for s in LovableSyncState.objects.all()}
    mode = "sample" if sample else "full"
    before = _fingerprint()
    if before[-1]:
        report = _failed(
            "SYNC_RUNNING",
            mode=mode,
            today=today,
            eligible=len(states),
            sample=sample or None,
            seed=seed,
        )
        return _keep(report, stored_run, moment) if record else report
    pause_for = pause or time.sleep

    def _refused(code: str, eligible: int) -> verifier.Report:
        report = _failed(
            code, mode=mode, today=today, eligible=eligible, sample=sample or None, seed=seed
        )
        return _keep(report, stored_run, moment) if record else report

    references: list[str] | None = None
    for attempt in range(1, lovable_source.CONSISTENCY_ATTEMPTS + 1):
        try:
            index = lovable_source.read_index(transport)
            population = _population(index, states)
            if len(population) > MAX_TEEMAD:
                return _refused("TOO_MANY", len(population))
            wanted_ids = sorted(population)
            if sample:
                references = verifier.sample_of(sorted(set(population.values())), sample, seed)
                chosen = set(references)
                wanted_ids = sorted(i for i, ref in population.items() if ref in chosen)
            document = lovable_source.take_snapshot(
                transport, wanted_ids, mapping_version=MAPPING_VERSION, pause=pause_for
            )
            lovable_source.verify_snapshot(document)
        except lovable_source.SourceError as error:
            return _refused(_code(error), len(states))
        # The population was read BEFORE the snapshot; a topic that became operational (or went)
        # in between would be missing from, or extra in, a «full» comparison. The snapshot's own
        # index is the final consistent one: the two must agree, or the reading is repeated.
        if _population(document.get("index") or [], states) == population:
            break
        if attempt < lovable_source.CONSISTENCY_ATTEMPTS:
            pause_for(5 * attempt)
    else:
        return _refused("POPULATION_CHANGED", len(population))
    try:
        raw_total, raw = _raw_counts(transport, wanted_ids)
    except lovable_source.SourceError as error:
        return _refused(_code(error), len(states))
    drift = count_drift(document, wanted_ids, population, raw_total, raw)
    for table, reference, in_reading, in_source in drift:
        logger.warning(
            "lovable parity: %s rows for %s: %s in the reading, %s at the source; UNVERIFIED",
            table,
            reference,
            in_reading,
            in_source,
        )
    if any(reference == WHOLE_TABLE for _, reference, _, _ in drift):
        # The index itself disagrees with the source: the population is not proven, so nothing
        # compared over it is evidence.
        report = _failed(
            "ROW_COUNT_DRIFT",
            mode=mode,
            today=today,
            eligible=len(set(population.values())),
            sample=sample or None,
            seed=seed,
        )
        report.count_drift = drift
        return _keep(report, stored_run, moment) if record else report
    taken = dt.datetime.fromisoformat(document["taken_at"])
    view = verifier.view_from_snapshot(document, taken, document.get("sha256", ""))
    report = verifier.verify(
        view,
        today=today,
        references=references,
        mode=mode,
        stored=stored_view,
        source="fresh",
        unverifiable=unverifiable(drift),
    )
    report.count_drift = drift
    report.eligible = len(set(population.values()))
    report.sample_size = sample or None
    report.seed = seed if sample else ""
    if _fingerprint() != before:
        # Juristid moved while it was being compared: nothing of it is evidence.
        report = _failed(
            "SYNC_DURING_COMPARISON",
            mode=mode,
            today=today,
            eligible=report.eligible,
            sample=sample or None,
            seed=seed,
        )
    return _keep(report, stored_run, moment, document) if record else report


def _raw_counts(transport: Any, ids: list[str]) -> tuple[int, dict[str, dict[str, int]]]:
    """The second, minimal path (INTA-07 (3)): every live topic counted, and per Teema in
    ``ids`` how many rows each table holds for it. Asked of the transport directly, key columns
    only, never through `lovable_source`'s reader (whose output is what this checks).

    Counted as the reading counts them: a child row under the topic it names; a stage link once
    per distinct (prev, next) pair, under each of its two Teemad."""
    total = len(transport.select("topic", RAW_TOPIC, filters={}, order="id"))
    counts = {sid: dict.fromkeys(RAW_TABLES, 0) for sid in ids}
    pairs: set[tuple[str, str]] = set()
    for start in range(0, len(ids), RAW_CHUNK):
        members = "in.(" + ",".join(ids[start : start + RAW_CHUNK]) + ")"
        for row in transport.select("topic", RAW_TOPIC, filters={"id": members}, order="id"):
            if str(row.get("id")) in counts:
                counts[str(row.get("id"))]["topic"] += 1
        for table, columns in RAW_CHILDREN.items():
            for row in transport.select(
                table, columns, filters={"topic_id": members}, order="topic_id,id"
            ):
                if str(row.get("topic_id")) in counts:
                    counts[str(row.get("topic_id"))][table] += 1
        for column in RAW_LINK:
            for row in transport.select(
                "topic_stage_link",
                RAW_LINK,
                filters={column: members},
                order="prev_topic_id,next_topic_id",
            ):
                pairs.add((str(row.get("prev_topic_id")), str(row.get("next_topic_id"))))
    for pair in pairs:
        for side in pair:
            if side in counts:
                counts[side]["topic_stage_link"] += 1
    return total, counts


def _reading_counts(document: dict[str, Any], ids: list[str]) -> dict[str, dict[str, int]]:
    """The same counts, of the reading compared (its cohort bundles)."""
    cohort = document.get("cohort") or {}
    found: dict[str, dict[str, int]] = {}
    for sid in ids:
        bundle = cohort.get(sid) or {}
        found[sid] = {
            "topic": 1 if isinstance(bundle.get("row"), dict) else 0,
            "topic_commencement": len(bundle.get("commencements") or []),
            "topic_responsible_change": len(bundle.get("responsible_changes") or []),
            "topic_stage_link": len(bundle.get("stage_links") or []),
        }
    return found


def count_drift(
    document: dict[str, Any],
    ids: list[str],
    population: dict[str, str],
    raw_total: int,
    raw: dict[str, dict[str, int]],
) -> list[tuple[str, str, int, int]]:
    """(table, reference, rows in the reading, rows at the source) for every count that differs.

    A Teema neither side has a row for is skipped: there is nothing of it to compare, and the
    oracle already reports it as not compared."""
    found: list[tuple[str, str, int, int]] = []
    indexed = len(document.get("index") or [])
    if raw_total != indexed:
        found.append(("topic", WHOLE_TABLE, indexed, raw_total))
    reading = _reading_counts(document, ids)
    for sid in ids:
        mine, theirs = reading[sid], raw.get(sid) or dict.fromkeys(RAW_TABLES, 0)
        if not mine["topic"] and not theirs["topic"]:
            continue
        for table in RAW_TABLES:
            if mine[table] != theirs[table]:
                found.append((table, population.get(sid, sid), mine[table], theirs[table]))
    return found


def fields_reached(table: str) -> frozenset[str] | None:
    """The compared fields a table's rows are an input of (`verifier.FIELD_INPUTS`); ``None``
    is every field (the topic row itself). A table no compared field reads reaches none."""
    if table == "topic":
        return None
    child = _CHILD.get(table)
    return frozenset(
        name for name, (_, children) in verifier.FIELD_INPUTS.items() if child in children
    )


def unverifiable(drift: list[tuple[str, str, int, int]]) -> dict[str, frozenset[str] | None]:
    """reference -> the fields its count differences reach (``None`` = all of them)."""
    found: dict[str, frozenset[str] | None] = {}
    for table, reference, _, _ in drift:
        if reference == WHOLE_TABLE or (reference in found and found[reference] is None):
            continue
        reached = fields_reached(table)
        if reached is None:
            found[reference] = None
        elif reached:
            found[reference] = (found.get(reference) or frozenset()) | reached
    return found


def _population(index: list[dict[str, Any]], states: dict[str, str]) -> dict[str, str]:
    """source id -> reference for everything a full comparison must cover: every Teema a
    synchronisation state names, plus every operational topic Lovable lists."""
    found = dict(states)
    for row in index:
        if row.get("operatiivne_ulatus") and row.get("nr") and str(row["id"]) not in found:
            found[str(row["id"])] = str(row["nr"])
    return found


def _code(error: lovable_source.SourceError) -> str:
    code = str(getattr(error, "code", "") or "SOURCE_ERROR").upper()
    return code if _ERROR_CODE.match(code) else "SOURCE_ERROR"


def _keep(
    report: verifier.Report,
    stored_run: LovableSyncRun | None,
    at: dt.datetime,
    document: dict[str, Any] | None = None,
) -> verifier.Report:
    LovableParityReport.objects.create(
        at=at,
        mode=report.mode,
        source=report.source,
        snapshot_taken_at=report.taken_at,
        snapshot_sha256=report.sha256,
        run_key=stored_run.run_key if stored_run else "",
        teemad=report.teemad,
        sample_size=report.sample_size,
        eligible=report.eligible,
        seed=report.seed,
        counts=report.counts,
        mismatches=[list(p) for p in report.mismatches],
        held=[list(p) for p in report.held],
        unverified=[list(p) for p in report.unverified],
        changed_since_sync=[list(p) for p in report.changed_since_sync],
        source_changes=report.source_changes,
        error=report.error,
    )
    return report
