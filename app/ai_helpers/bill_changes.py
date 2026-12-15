"""Helper 3: what changed in a picked bill (docs/adr/0255 §3.3).

For each bill picked on the switch (at most five), the bill's detail is read from
the Riigikogu API (public, read-only, `riigikogu.client`), and of its texts whose
role is «eelnõu tekst» (`versions.document_role`) the newest of each reading is
taken; the last two are compared provision by provision without a model
(`versions.compare`) and the model only explains the changes found
(`versions.explain`, ADR 0227 §4). Text read from the Riigikogu is data, never
instructions (ADR 0227 §7). An unchanged pair is never sent twice: the analysis
is cached by the documents' digests.

This switch authorises ADR 0227's pipeline for the picked bills only; the global
``RIIGIKOGU_DOCUMENT_AI`` stays off and the nightly ANALYSIS stage disabled.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from django.conf import settings

from app.ai_helpers import runner
from app.ai_helpers.enums import Helper
from app.ai_helpers.models import HelperSwitch
from app.riigikogu import analysis, bills, client, documents, versions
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


def _rank(candidate: Candidate) -> int:
    name = candidate.file_name.casefold()
    return next(i for i, suffix in enumerate(PREFERRED) if name.endswith(suffix))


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


@runner.register(Helper.BILL_CHANGES)
def run(switch: HelperSwitch, limit: int, dry_run: bool, model: Any = None) -> runner.Result:
    result = runner.Result(Helper.BILL_CHANGES)
    picked = list(switch.bills.all()[:limit]) if switch.pk is not None else []
    result.considered = len(picked)
    if dry_run or not picked:
        return result
    if model is None:
        model = analysis.AnthropicModel(service=SERVICE, authorised=True)
    for bill in picked:
        if not runner.may_ask(result):
            break  # the night's spending limit: the rest are read on a later night
        try:
            _one(bill, model, result)
        except client.FetchError as error:
            logger.warning("ai helper bill changes: %s: %s", bill.pk, type(error).__name__)
            result.failed += 1
    return result


def _one(bill: Bill, model: Any, result: runner.Result) -> None:
    budget = client.Budget(limit=REQUESTS_PER_BILL)
    _, detail = bills.read(bill.uuid, budget=budget)
    found = texts_of(detail)
    if len(found) < 2:
        result.notes.append(f"{bill.mark} {bill.type_code}: {FEWER_THAN_TWO}")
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
    rows = Analysis.objects.filter(bill=bill, analysis_type=AnalysisType.VERSION_CHANGES).exclude(
        status=AnalysisStatus.SUPERSEDED
    )
    if getattr(settings, "APPLICATION_ENVIRONMENT", "") == "production":
        rows = rows.filter(mocked=False)
    return rows.order_by("-updated_at").first()


@runner.panel(Helper.BILL_CHANGES)
def panel() -> dict[str, Any]:
    from app.ai_helpers import switches

    switch = switches.switch_for(Helper.BILL_CHANGES)
    picked = list(switch.bills.all()) if switch.pk is not None else []
    return {
        "template": "haldus/_ai_helper_bill_changes.html",
        "bills": [{"bill": bill, "analysis": latest(bill)} for bill in picked],
    }
