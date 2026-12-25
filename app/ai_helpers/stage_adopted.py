"""«Koja ettepanekute arvestamine», the last stage: is koda's proposal in the adopted act?

docs/adr/0264 §2–§4. For a Riigikogu bill a Teema in the switch's scope follows, that
has accepted proposals in the ledger and that the app's own data says was adopted
(`Bill.stage` «VASTU_VOETUD», or at the third reading and so perhaps adopted since it
was last read), the bill's detail is read from the Riigikogu API (public, read-only,
`riigikogu.client`, a `client.Budget` per bill). The adopted act is the detail's
``texts[]`` row of document type «lopptekst» (a plain ``.docx`` or ``.pdf``, or the
signed container «Vastuvõetud_seadus.asice», opened as `register_drafts` opens one),
never the cover letter to the President. The text sent on to Riigi Teataja
(«EFFECTUATION») comes before the third reading's, a plain file before a container,
the newest copy first. Nothing is read from riigiteataja.ee; a bill whose adopted
text the API does not give readably is skipped and named in the night's notes.

**Carried forward without a model.** A proposal whose current SUBMITTED or READING
outcome rests on a passage still in the adopted text word for word
(`analysis.quote_in`) takes the same outcome at this stage, with the same passage and
the adopted text as its source. A text match is alignment at most, and the adopted act
is not an official statement about koda (`outcomes.level_of(..., official=False)`).
An earlier outcome a person set aside, or one that found nothing, is not carried.

**Asked about.** The rest go to `outcomes.judge` against the adopted text, cut to fit
the model's input with the provisions the proposals name first. A proposal found
reflected earlier whose passage is gone is what REVERSED is for: the task names those
proposals, so the model may answer REVERSED with the passage that replaced it.

The same adopted text is not read again for the same proposals: a bill is skipped
when each of its proposals has a current ADOPTED outcome from that text, or the rest
were asked about against it already (and none changed since).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from django.db.models import Q

from app.ai_helpers import outcomes, register_drafts, runner
from app.ai_helpers.enums import Outcome, ProposalStage, ProposalStatus
from app.ai_helpers.models import HelperSwitch, KodaProposal, ProposalOutcome
from app.core import failures
from app.riigikogu import analysis, bills, client, documents
from app.riigikogu.enums import AnalysisStatus, AnalysisType, TextStatus
from app.riigikogu.models import Analysis, Bill

logger = logging.getLogger(__name__)

#: `Bill.stage` of an adopted bill, and of one that may have been adopted since last read.
ADOPTED_STAGES = ("VASTU_VOETUD",)
MAYBE_STAGES = ("KOLMAS_LUGEMINE",)
#: The Riigikogu's document type of the adopted act's text.
FINAL_TEXT = "lopptekst"
#: The reading of the text sent on to Riigi Teataja (read before the third reading's).
EFFECTUATION = "EFFECTUATION"
PLAIN = (".docx", ".pdf")
CONTAINERS = (".asice", ".bdoc")
#: Never the adopted act, though filed with it.
NOT_THE_ACT = ("kaaskiri",)
#: Adopted-text files one bill may try; with its detail, its requests, each with a spare for a
#: retry.
#: A retry after a «too many requests» answer comes out of the same budget
#: (`client._attempt`); the Riigikogu step stopped at six where eight were needed (19.12.2026).
MAX_TRIES = 3
REQUESTS_PER_BILL = 2 * (1 + MAX_TRIES)
#: The night's note for a bill whose adopted text could not be read (bill_changes' words).
NO_TEXT = "teksti ei õnnestunud lugeda"
#: What an earlier stage found that, still in the act, the act carries forward.
CARRIED_STAGES = (ProposalStage.SUBMITTED, ProposalStage.READING)
#: The stage this step reads, and under which its bills' checks are kept (`StageCheck`).
STAGE = ProposalStage.ADOPTED
REVERSED_CONTEXT = (
    "Proposals {numbers} were found reflected in an earlier text of this act. If the "
    "adopted text no longer contains what reflected such a proposal, answer REVERSED and "
    "quote the passage of the adopted text that replaced it."
)
_HEADING = re.compile(r"(?m)^[ \t]*§[ \t]*(\d+)[¹²³⁴⁵⁶⁷⁸⁹\d]*\.")
_NAMED = re.compile(r"(?:§|paragrahv\w*)\s*(\d+)", re.IGNORECASE)


# -- which bills --------------------------------------------------------------------


def candidates(switch: HelperSwitch) -> list[tuple[Bill, list[KodaProposal]]]:
    """The bills to read, each with the ledger's proposals of the Teemad that follow it.

    Bills of a Teema in scope with accepted proposals, adopted or at the third reading;
    the never checked first (adopted before third-reading), then the longest unchecked
    (`outcomes.in_check_order`).
    """
    held: dict[Any, tuple[Bill, dict[Any, KodaProposal]]] = {}
    by_matter: dict[Any, list[KodaProposal]] = {}
    for proposal in outcomes.proposals(switch):
        by_matter.setdefault(proposal.matter_id, []).append(proposal)
    for rows in by_matter.values():
        for bill in outcomes.bills_of(rows[0].matter):
            if bill.stage not in ADOPTED_STAGES + MAYBE_STAGES:
                continue
            _, mine = held.setdefault(bill.pk, (bill, {}))
            mine.update({p.pk: p for p in rows})
    if not held:
        return []
    ordered = outcomes.in_check_order(
        [bill for bill, _ in held.values()],
        STAGE,
        first=lambda bill: bill.stage not in ADOPTED_STAGES,
    )
    return [(bill, list(held[bill.pk][1].values())) for bill in ordered]


# -- where the adopted text is ------------------------------------------------------


@dataclass(frozen=True)
class Act:
    """One file of the bill's detail that holds the adopted act."""

    reading: str
    file_uuid: str
    file_name: str
    title: str
    created: str = ""

    @property
    def container(self) -> bool:
        return self.file_name.casefold().endswith(CONTAINERS)


def _is_act(document: dict[str, Any], one: dict[str, Any]) -> bool:
    """The document type says so; without one, the file's own name or title does."""
    kind = str(document.get("documentType") or "")
    if kind:
        return kind == FINAL_TEXT
    named = f"{one.get('fileName') or ''} {one.get('fileTitle') or ''}".casefold()
    return "vastuvõetud" in named or "vastuvoetud" in named or "lõpptekst" in named


def acts_of(detail: dict[str, Any]) -> list[Act]:
    """The adopted act's public files, the one to read first first."""
    found: dict[str, Act] = {}
    for row in detail.get("texts") or []:
        if not isinstance(row, dict):
            continue
        one = row.get("file") or {}
        document = row.get("document") or {}
        if not isinstance(one, dict) or not isinstance(document, dict):
            continue
        name = str(one.get("fileName") or "")
        folded = f"{name} {one.get('fileTitle') or ''}".casefold()
        if not one.get("uuid") or str(one.get("accessRestrictionType") or "") != "PUBLIC":
            continue
        if not name.casefold().endswith(PLAIN + CONTAINERS):
            continue
        if any(word in folded for word in NOT_THE_ACT) or not _is_act(document, one):
            continue
        title = str(one.get("fileTitle") or document.get("title") or name)
        act = Act(
            reading=str(row.get("readingCode") or ""),
            file_uuid=str(one["uuid"]),
            file_name=name,
            title=title,
            created=str(one.get("created") or ""),
        )
        found.setdefault(act.file_uuid, act)
    newest = sorted(found.values(), key=lambda a: (a.created, a.file_uuid), reverse=True)
    return sorted(
        newest,
        key=lambda a: (
            a.reading != EFFECTUATION,
            a.container,
            not a.file_name.casefold().endswith(".docx"),
        ),
    )


def _read(act: Act, budget: client.Budget) -> analysis.Source | None:
    """The act's text: the file itself, or of a container's files the one with the most
    provisions (`register_drafts` keeps the memo and the cover letter out)."""
    raw = client.get_bytes(f"/api/files/{act.file_uuid}/download", budget=budget)
    inner = register_drafts._inner_files(raw) if act.container else [(act.file_name, raw)]
    best: tuple[int, int, Any] | None = None
    for name, content in inner:
        text = documents.read(content, name)
        if text.status != TextStatus.READ or not text.text.strip():
            continue
        rank = (register_drafts._provisions(text.text), int(name.casefold().endswith(".docx")))
        if best is None or rank > best[:2]:
            best = (*rank, text)
    if best is None:
        return None
    text = best[2]
    return analysis.Source(
        document=act.file_uuid, text=text.text, digest=text.digest, label=act.title
    )


# -- one bill -----------------------------------------------------------------------


def step(
    switch: HelperSwitch, limit: int, dry_run: bool, model: Any, result: runner.Result
) -> None:
    """The adopted-act stage of a night (`outcomes.STEPS`): at most ``limit`` bills."""
    picked = candidates(switch)[:limit] if switch.pk is not None else []
    result.considered += len(picked)
    if dry_run:
        return
    for at, (bill, rows) in enumerate(picked):
        if result.stopped or result.out_of_time:
            runner.leave(result, len(picked) - at)
            break  # the night's spending limit or its time: the rest are read on a later night
        try:
            if _one(bill, rows, model, result):
                runner.leave(result, len(picked) - at)
                break  # the limit or the time stopped it: not checked, read first next night
        except client.FetchError as error:
            if runner.cut_short(result, error):
                runner.leave(result, len(picked) - at)
                break
            failures.note(error=error, service="riigikogu")
            logger.warning("ai helper outcomes: adopted %s: %s", bill.uuid, type(error).__name__)
            result.failed += 1
            continue  # not checked: its place stays, behind the bills checked longest ago
        outcomes.mark_checked(bill, STAGE)


def _one(bill: Bill, rows: list[KodaProposal], model: Any, result: runner.Result) -> bool:
    """One bill's adopted act; ``True`` when the spending limit stopped a request."""
    budget = client.Budget(limit=REQUESTS_PER_BILL)
    bill, detail = bills.read(bill.uuid, budget=budget)
    found = acts_of(detail)
    if not found:
        if bill.stage in ADOPTED_STAGES:
            result.notes.append(f"{bill.label or bill.uuid}: {NO_TEXT}")
        return False
    source: analysis.Source | None = None
    act = found[0]
    for act in found[:MAX_TRIES]:
        if _done(bill, rows, act.file_uuid):
            return False
        source = _read(act, budget)
        if source is not None:
            break
    if source is None:
        result.notes.append(f"{bill.label or bill.uuid}: {NO_TEXT}")
        return False
    evidence = outcomes.Evidence(source, title=act.title, url=client.file_url(act.file_uuid))
    covered = _covered(bill, rows, act.file_uuid)
    earlier = _earlier(rows)
    rest: list[KodaProposal] = []
    for proposal in rows:
        if proposal.pk in covered:
            continue
        before = earlier.get(proposal.pk)
        if before is not None and analysis.quote_in(before.quote, [source], source.document):
            _, new = outcomes.record(
                proposal,
                stage=ProposalStage.ADOPTED,
                outcome=before.outcome,
                evidence_level=outcomes.level_of(before.outcome, official=False),
                official=False,
                quote=before.quote,
                evidence=evidence,
                bill=bill,
                model=before.model,
                mocked=before.mocked,
            )
            result.kept += int(new)
        else:
            rest.append(proposal)
    if not rest:
        return False
    listed = outcomes._listed(rest)  # the numbering `judge` gives them
    reflected = [
        str(number)
        for number, p in enumerate(listed, 1)
        if p.pk in earlier and earlier[p.pk].outcome in (Outcome.REFLECTED, Outcome.PARTIAL)
    ]
    done = outcomes.judge(
        proposals=listed,
        evidence=[outcomes.Evidence(fit(source, listed), title=evidence.title, url=evidence.url)],
        stage=ProposalStage.ADOPTED,
        stage_label="",
        official=False,
        bill=bill,
        model=model,
        result=result,
        context=REVERSED_CONTEXT.format(numbers=", ".join(reflected)) if reflected else "",
    )
    return done.stopped


def _covered(bill: Bill, rows: Iterable[KodaProposal], document: str) -> set[Any]:
    """The proposals with a current ADOPTED outcome read from this text, or one of this
    bill's that a person already decided (the same reading from a newer copy keeps it)."""
    return set(
        ProposalOutcome.objects.filter(
            proposal__in=list(rows), stage=ProposalStage.ADOPTED, current=True
        )
        .filter(Q(source_document=document) | (~Q(status=ProposalStatus.PENDING) & Q(bill=bill)))
        .values_list("proposal_id", flat=True)
    )


def _done(bill: Bill, rows: list[KodaProposal], document: str) -> bool:
    """Whether this text was already read for these proposals: each has an outcome from
    it, or the rest were asked about against it (answered, or out of attempts) since
    they last changed."""
    covered = _covered(bill, rows, document)
    left = [p for p in rows if p.pk not in covered]
    if not left:
        return True
    newest = max(p.updated_at for p in left)
    return (
        Analysis.objects.filter(
            analysis_type=AnalysisType.PROPOSAL_OUTCOMES,
            result__stage=ProposalStage.ADOPTED,
            result__bill=str(bill.uuid),
            sources__contains=[{"document": document}],
            updated_at__gte=newest,
        )
        .filter(Q(status=AnalysisStatus.DONE) | Q(attempts__gte=analysis.MAX_ATTEMPTS))
        .exists()
    )


def _earlier(rows: Iterable[KodaProposal]) -> dict[Any, ProposalOutcome]:
    """Each proposal's latest current outcome of the stages the act may carry forward:
    one that found something and that no person set aside."""
    held: dict[Any, ProposalOutcome] = {}
    order = {str(stage): place for place, stage in enumerate(CARRIED_STAGES)}
    found = (
        ProposalOutcome.objects.filter(
            proposal__in=list(rows), current=True, stage__in=CARRIED_STAGES
        )
        .exclude(status=ProposalStatus.DISMISSED)
        .exclude(outcome=Outcome.INSUFFICIENT)
        .exclude(quote="")
    )
    for row in sorted(found, key=lambda r: order[str(r.stage)]):
        held[row.proposal_id] = row
    return held


# -- what the model is given --------------------------------------------------------


def _head_size(listed: list[KodaProposal]) -> int:
    """At least the length of the numbered list `judge` puts before the act."""
    return sum(
        len(f"{n}. {p.text}") + (len(p.provision) + 3 if p.provision else 0) + 1
        for n, p in enumerate(listed, 1)
    )


def fit(source: analysis.Source, listed: list[KodaProposal]) -> analysis.Source:
    """The act cut to fit the model's input with the list of proposals: whole as it is
    when it fits, else its title, the sections the proposals name, then the others, in
    order, up to the limit. Deterministic, so the same act and list are asked once."""
    room = max(0, analysis.MAX_INPUT_CHARS - _head_size(listed))
    if len(source.text) <= room:
        return source
    named = {
        int(n) for p in listed for n in _NAMED.findall(f"{p.provision} {p.text}") if n.isdigit()
    }
    marks = list(_HEADING.finditer(source.text))
    if not marks:
        text = source.text[:room]
    else:
        title = source.text[: marks[0].start()]
        pieces = [
            (
                int(m.group(1)),
                source.text[
                    m.start() : (marks[i + 1].start() if i + 1 < len(marks) else len(source.text))
                ],
            )
            for i, m in enumerate(marks)
        ]

        def mentions(number: int, piece: str) -> bool:
            return number in named or any(int(n) in named for n in _NAMED.findall(piece))

        first = [piece for number, piece in pieces if mentions(number, piece)]
        others = [piece for number, piece in pieces if not mentions(number, piece)]
        text = (title + "".join(first) + "".join(others))[:room]
    # The adopted text's own digest: the cut follows from it and the list, which `judge`
    # keys its question by as well.
    return analysis.Source(
        document=source.document, text=text, digest=source.digest, label=source.label
    )
