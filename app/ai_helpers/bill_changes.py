"""Helper 3: what changed in a bill a Teema follows (docs/adr/0255 §3.3).

For every Riigikogu bill an open, sendable Teema is linked to (an active
RIIGIKOGU watch target; at most `BILLS_MAX`, the never-compared first, then the
longest unchecked), the bill's detail is read from
the Riigikogu API (public, read-only, `riigikogu.client`), and of its texts whose
role is «eelnõu tekst» (`versions.document_role`) the newest of each reading is
taken; the last two are compared provision by provision without a model
(`versions.compare`) and the model only explains the changes found
(`versions.explain`, ADR 0227 §4). Text read from the Riigikogu is data, never
instructions (ADR 0227 §7). An unchanged pair is never sent twice: the analysis
is cached by the documents' digests. Nor is a pair already compared downloaded
every night: the Riigikogu lets a file be downloaded about once in ten seconds,
and reading every pair again took 18 of the step's 20 minutes (24.12.2026). Its
files are read again once in `REREAD_DAYS`, because the Riigikogu does not say
that a corrected file gets a new id.

This switch authorises ADR 0227's pipeline for those bills only; the global
``RIIGIKOGU_DOCUMENT_AI`` stays off and the nightly ANALYSIS stage disabled.
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.utils import timezone

from app.ai_helpers import runner
from app.ai_helpers.enums import Helper
from app.ai_helpers.models import BILLS_MAX, HelperSwitch
from app.core import failures
from app.riigikogu import analysis, bills, client, documents, file_order, versions
from app.riigikogu.enums import AnalysisStatus, AnalysisType, TextStatus
from app.riigikogu.models import Analysis, Bill

logger = logging.getLogger(__name__)

SERVICE = "ai_helper_bill_changes"
#: Requests one bill may make of the Riigikogu API: its detail and two files.
REQUESTS_PER_BILL = 6
#: Readings in procedural order; a text of a later reading is the newer version.
READING_ORDER = (
    "INITIATION",
    "FIRST_READING",
    "SECOND_READING",
    "SECOND_READING_CONTINUED",
    "THIRD_READING",
)
#: Of one reading's copies of the same text, the one read first.
PREFERRED = (".docx", ".pdf")
#: How often a compared pair's files are downloaded again, a different part of the
#: bills each night.
REREAD_DAYS = 7
FEWER_THAN_TWO = "eelnõul pole veel kahte loetavat teksti"


@dataclass(frozen=True)
class Candidate:
    reading: str
    file_uuid: str
    file_name: str
    title: str


def texts_of(detail: dict[str, Any]) -> list[Candidate]:
    """One bill text per reading, oldest reading first: public «eelnõu tekst» files only."""
    best: dict[str, Candidate] = {}
    for row in detail.get("texts") or []:
        if not isinstance(row, dict):
            continue
        reading = str(row.get("readingCode") or "")
        one = row.get("file") or {}
        document = row.get("document") or {}
        name = str(one.get("fileName") or "")
        if reading not in READING_ORDER or not one.get("uuid"):
            continue
        if str(one.get("accessRestrictionType") or "") != "PUBLIC":
            continue
        if not name.casefold().endswith(PREFERRED):
            continue
        if versions.document_role(name, str(one.get("fileTitle") or "")) != versions.ROLE_DRAFT:
            continue
        found = Candidate(reading, str(one["uuid"]), name, str(document.get("title") or ""))
        held = best.get(reading)
        if held is None or _rank(found) < _rank(held):
            best[reading] = found
    return [best[r] for r in READING_ORDER if r in best]


def _rank(candidate: Candidate) -> tuple[int, str]:
    """Word first; between equals the file's id, never the order the API listed them in."""
    return file_order.suffix_rank(candidate.file_name, PREFERRED), candidate.file_uuid


def _source(candidate: Candidate, budget: client.Budget) -> analysis.Source | None:
    raw = client.get_bytes(f"/api/files/{candidate.file_uuid}/download", budget=budget)
    text = documents.read(raw, candidate.file_name)
    if text.status != TextStatus.READ or not text.text.strip():
        return None
    return analysis.Source(
        document=candidate.file_uuid,
        text=text.text,
        digest=text.digest,
        label=candidate.title or candidate.reading,
    )


def linked_uuids() -> list[str]:
    """The Riigikogu bills open, sendable Teemad follow, at most `BILLS_MAX`: the bills never
    compared first, then the longest unchecked (a night's partii moves through all of them)."""
    from app.register_watch import outbound
    from app.register_watch.models import WatchSource, WatchTarget

    followed = (
        WatchTarget.objects.filter(
            source=WatchSource.RIIGIKOGU, active=True, matter__in=outbound.sendable_topics()
        )
        .order_by("-linked_at", "-created_at")
        .values_list("identifier", flat=True)
    )
    uuids = list(dict.fromkeys(str(i) for i in followed))
    checked = {
        str(bill_uuid): when
        for bill_uuid, when in Analysis.objects.filter(
            bill__uuid__in=uuids, analysis_type=AnalysisType.VERSION_CHANGES
        )
        .exclude(status=AnalysisStatus.SUPERSEDED)
        .order_by("updated_at")  # of a bill's rows the latest check counts
        .values_list("bill__uuid", "updated_at")
    }
    read = {
        str(u): when
        for u, when in Bill.objects.filter(uuid__in=uuids).values_list("uuid", "fetched_at")
    }
    oldest = dt.datetime.min.replace(tzinfo=dt.UTC)
    never = sorted((u for u in uuids if u not in checked), key=lambda u: read.get(u) or oldest)
    seen = sorted((u for u in uuids if u in checked), key=lambda u: checked[u])
    return (never + seen)[:BILLS_MAX]


def linked_bills() -> list[Bill]:
    """`linked_uuids` that have a bill row already (read once by the first run)."""
    uuids = linked_uuids()
    rows = {str(b.uuid): b for b in Bill.objects.filter(uuid__in=uuids)}
    return [rows[u] for u in uuids if u in rows]


@runner.register(Helper.BILL_CHANGES)
def run(switch: HelperSwitch, limit: int, dry_run: bool, model: Any = None) -> runner.Result:
    from app.ai_helpers import register_drafts

    result = runner.Result(Helper.BILL_CHANGES)
    picked = linked_uuids()[:limit] if switch.pk is not None else []
    drafts = register_drafts.waiting(limit) if switch.pk is not None else []
    result.considered = len(picked) + len(drafts)
    if dry_run or not result.considered:
        return result
    if model is None:
        model = analysis.AnthropicModel(service=SERVICE, authorised=True)
    for at, bill_uuid in enumerate(picked):
        if not runner.may_ask(result):
            runner.leave(result, len(picked) - at)
            break  # the night's spending limit or its time: the rest are read on a later night
        try:
            _one(bill_uuid, model, result)
        except client.FetchError as error:
            if runner.cut_short(result, error):
                runner.leave(result, len(picked) - at)
                break
            failures.note(error=error, service="riigikogu")
            logger.warning("ai helper bill changes: %s: %s", bill_uuid, type(error).__name__)
            result.failed += 1
    # KO 17.12.2026: the ministries' drafts too, from their document registers.
    for at, pair in enumerate(drafts):
        if not runner.may_ask(result):
            runner.leave(result, len(drafts) - at)
            break
        register_drafts.compare_one(pair, model, result)
    return result


def _compared(bill: Bill, old: Candidate, new: Candidate) -> bool:
    """Whether these two files are compared already and not due to be read again tonight."""
    if bill.uuid.int % REREAD_DAYS == timezone.localdate().toordinal() % REREAD_DAYS:
        return False
    done = Analysis.objects.filter(
        bill=bill,
        analysis_type=AnalysisType.VERSION_CHANGES,
        status=AnalysisStatus.DONE,
        schema_version=analysis.SCHEMA_VERSION,
        prompt_version=analysis.PROMPT_VERSION,
    ).values_list("sources", flat=True)
    pair = [old.file_uuid, new.file_uuid]
    return any([str(s.get("document")) for s in sources] == pair for sources in done)


def _one(bill_uuid: str, model: Any, result: runner.Result) -> None:
    budget = client.Budget(limit=REQUESTS_PER_BILL)
    bill, detail = bills.read(bill_uuid, budget=budget)
    found = texts_of(detail)
    if len(found) < 2:
        result.notes.append(f"{bill.mark} {bill.type_code}: {FEWER_THAN_TWO}")
        return
    if _compared(bill, found[-2], found[-1]):
        return
    old, new = _source(found[-2], budget), _source(found[-1], budget)
    if old is None or new is None:
        result.notes.append(f"{bill.mark} {bill.type_code}: teksti ei õnnestunud lugeda")
        result.failed += 1
        return
    result.sent += 1
    row = versions.explain(bill=bill, old=old, new=new, model=model, authorised=True)
    if row.status == AnalysisStatus.DONE:
        result.kept += 1
    elif row.status == AnalysisStatus.REJECTED:
        result.rejected += 1
    else:
        result.failed += 1


def latest(bill: Bill) -> Analysis | None:
    """The bill's newest comparison; never a simulated one in production."""
    rows = Analysis.objects.filter(bill=bill, analysis_type=AnalysisType.VERSION_CHANGES)
    if getattr(settings, "APPLICATION_ENVIRONMENT", "") == "production":
        rows = rows.filter(mocked=False)
    return analysis.newest(rows)


@runner.panel(Helper.BILL_CHANGES)
def panel() -> dict[str, Any]:
    from app.ai_helpers import switches

    switch = switches.switch_for(Helper.BILL_CHANGES)
    picked = linked_bills() if switch.pk is not None else []
    return {
        "template": "haldus/_ai_helper_bill_changes.html",
        "bills": [{"bill": bill, "analysis": latest(bill)} for bill in picked],
    }
