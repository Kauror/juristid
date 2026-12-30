"""«Koja ettepanekute arvestamine»: koda's proposals and what became of them (docs/adr/0264).

The ledger is `KodaProposal`: every concrete proposal of a sent opinion, one row each,
listed by the model and kept only with a passage of the opinion found word for word
(`proposal_listing`). What became of a proposal is a `ProposalOutcome` per stage
(`ProposalStage`): the ministry's answer, the bill as sent to the Riigikogu, a reading,
the adopted act. Every outcome is read from one source and rests on that source's own
passage; this module is the one way such a reading is made and stored:

* `judge` asks the model about a set of proposals against one stage's sources through
  ADR 0227's pipeline (`riigikogu.analysis.run`): source text is data, the answer is
  JSON by schema, and a row whose quote is not in its source is dropped.
* `record` stores a reading. An official document that names koda's proposal and the
  decision is DIRECT (or SHARED); a comparison of texts is at most ALIGNMENT and
  never says koda caused a change (ADR 0227 §6).
* `decide` is a person's «Kinnita» or «Jäta kõrvale»; `counted` is what Statistika
  may count (owner, 19.12.2026).

The helper's nightly run is its steps in order (`STEPS`), each a module of this package
with a ``step(switch, limit, dry_run, model, result)`` function. A step that is not
there is skipped; one that fails is its own failure.

This switch authorises ADR 0227's pipeline for koda's own sent opinions and the public
documents of the Teemad in its scope only (ADR 0264); the global
``RIIGIKOGU_DOCUMENT_AI`` stays off.
"""

from __future__ import annotations

import hashlib
import importlib
import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from app.ai_helpers import runner, switches
from app.ai_helpers.enums import (
    CHECK_CHOICES,
    STAGE_ORDER,
    EvidenceLevel,
    Helper,
    Outcome,
    ProposalStage,
    ProposalStatus,
)
from app.ai_helpers.models import HelperSwitch, KodaProposal, ProposalOutcome, StageCheck
from app.core import failures
from app.core.errors import DomainError
from app.riigikogu import analysis
from app.riigikogu.enums import AnalysisStatus, AnalysisType
from app.riigikogu.models import Analysis, Bill

logger = logging.getLogger(__name__)

#: The ledger service of every stage's reading; the listing has its own
#: (``ai_helper_proposals``).
SERVICE = "ai_helper_outcomes"
#: Owner, 19.12.2026: the opinions sent in 2026 and later, nothing earlier for now.
SINCE_YEAR = 2026
#: The helper's steps, in the order a night runs them.
STEPS = ("proposal_listing", "stage_ministry", "stage_riigikogu", "stage_adopted")
#: The document id of the numbered list of proposals inside a prompt. Never evidence:
#: a row that quotes it is dropped.
PROPOSALS_DOCUMENT = "koja-ettepanekud"
ALREADY = "See tulemus on juba otsustatud."
STEP_FAILED = "samm ebaõnnestus"

OFFICIAL_TASK = (
    "The first source lists the proposals of the Estonian Chamber of Commerce and Industry "
    "(koda), numbered. The other sources are official documents: a ministry's table of the "
    "comments it received with its answers, or a committee's list of amendments. For each "
    "numbered proposal that such a document answers as koda's own, give the outcome the "
    "document records: REFLECTED (accepted in full or in substance), PARTIAL (accepted in "
    "part), NOT_REFLECTED (not accepted) or INSUFFICIENT (the answer does not say). Set "
    "`proposal` to the proposal's number only. Quote verbatim the document's own passage that "
    "records the decision on koda's proposal, and set `document` to that source's document "
    "id. A table often answers a block of comments at once (one answer such as «Arvestatud» "
    "or «Selgitatud» for several comments): give that answer's outcome only to a proposal whose "
    "own ask the answer's words address; for a proposal of the block the answer does not "
    "address, give INSUFFICIENT. In `explanation` give ONE short sentence in Estonian: what the "
    "answer says about this proposal's ask, or that the block's answer does not address it. "
    "Leave out a proposal the documents do not answer. Do not claim that koda caused a change."
)
TEXT_TASK = (
    "The first source lists the proposals of the Estonian Chamber of Commerce and Industry "
    "(koda), numbered. The other sources are a later text of the draft act the proposals were "
    "made about. For each numbered proposal the later text settles, compare: REFLECTED, "
    "PARTIAL, NOT_REFLECTED, REVERSED or INSUFFICIENT. Set `proposal` to the proposal's number "
    "only. Quote verbatim the passage of the later text that shows it, and set `document` to "
    "that source's document id. When the provision a proposal concerns is no longer in the "
    "later text, quote the passage that now stands in its place and begin `explanation` with "
    "«Sätet hilisemas tekstis ei ole.» In `explanation` give ONE short sentence in Estonian: "
    "what the passage changed compared with what koda proposed. Leave out a proposal the text "
    "says nothing about. Do not claim that koda caused a change."
)


# -- what the helper may read -------------------------------------------------------


def scoped(switch: HelperSwitch) -> QuerySet[Any]:
    """The Teemad whose opinions and documents this switch may send: sendable, in scope."""
    from app.register_watch import outbound

    return switches.scoped_matters(switch, outbound.sendable_matters())


def opinions(switch: HelperSwitch) -> QuerySet[Any]:
    """The sent opinions whose proposals belong in the ledger.

    SENT `Koja arvamus` of a Teema in scope, neither itself nor its sent file «Piiratud»,
    sent in `SINCE_YEAR` or later. Newest first.
    """
    from app.core.enums import Visibility
    from app.submissions.enums import NOT_AN_OPINION_KINDS, SubmissionStatus
    from app.submissions.models import Submission

    return (
        Submission.objects.filter(
            status=SubmissionStatus.SENT,
            matter__in=scoped(switch),
            final_version__isnull=False,
            sent_at__year__gte=SINCE_YEAR,
        )
        .exclude(kind__in=NOT_AN_OPINION_KINDS)
        .exclude(visibility_override=Visibility.RESTRICTED)
        .exclude(final_version__document__visibility_override=Visibility.RESTRICTED)
        .select_related("matter", "final_version")
        .order_by("-sent_at", "-created_at")
    )


def proposals(switch: HelperSwitch, *, matter: Any = None) -> QuerySet[KodaProposal]:
    """The ledger's proposals a stage may ask about: ACCEPTED, of an opinion `opinions`
    still allows (so one that became «Piiratud» is never sent again)."""
    rows = KodaProposal.objects.filter(
        status=ProposalStatus.ACCEPTED, submission__in=opinions(switch)
    ).select_related("submission", "matter")
    if matter is not None:
        rows = rows.filter(matter=matter)
    return rows.order_by("submission_id", "position")


def bills_of(matter: Any) -> list[Bill]:
    """The Riigikogu bills a Teema follows (its active ties, whichever origin)."""
    from app.riigikogu import bills as bill_service

    followed = bill_service.linked_targets(matter).values_list("identifier", flat=True)
    return list(Bill.objects.filter(uuid__in=[str(i) for i in followed]))


def mark_checked(bill: Bill, stage: str) -> None:
    """Remember that ``bill`` was read through for ``stage`` now (`StageCheck`): a
    `ProposalStage`, or `POSITIONS_CHECK` for «Teiste seisukohad».

    A step calls it once it finished a bill without a failed read and without the night's
    spending limit stopping it, also when it found nothing to ask."""
    if stage not in dict(CHECK_CHOICES):
        raise ValueError(f"unknown stage: {stage!r}")
    StageCheck.objects.update_or_create(
        bill=bill, stage=stage, defaults={"checked_at": timezone.now()}
    )


def in_check_order(
    bills: Iterable[Bill], stage: str, *, first: Callable[[Bill], Any] | None = None
) -> list[Bill]:
    """``bills`` in the order a night reads them for ``stage``: those never checked first
    (``first`` orders them, then the uuid), then the longest unchecked."""
    rows = list(bills)
    checked = dict(
        StageCheck.objects.filter(stage=stage, bill__in=rows).values_list("bill_id", "checked_at")
    )
    never = sorted(
        (b for b in rows if b.pk not in checked),
        key=lambda b: (first(b) if first is not None else 0, str(b.uuid)),
    )
    seen = sorted((b for b in rows if b.pk in checked), key=lambda b: (checked[b.pk], str(b.uuid)))
    return never + seen


# -- reading one stage --------------------------------------------------------------


@dataclass(frozen=True)
class Evidence:
    """One source of a stage: its text for the model, and what a reader is shown of it."""

    source: analysis.Source
    title: str = ""
    url: str = ""


@dataclass
class Judged:
    """What one `judge` call did."""

    #: The model was asked (False: answered from the cache, or nothing to ask).
    asked: bool = False
    #: The night's spending limit refused the request.
    stopped: bool = False
    analysis: Analysis | None = None
    #: The outcome rows this reading wrote or carried forward.
    outcomes: list[ProposalOutcome] = field(default_factory=list)
    #: New or changed outcome rows among them.
    new: int = 0
    #: The model's rows that named no proposal of the list, or quoted the list itself.
    dropped: int = 0


def fingerprint(document: str, quote: str) -> str:
    """A finding's identity across re-analyses: its source document and quoted passage."""
    normal = re.sub(r"\s+", " ", quote or "").strip().casefold()
    return hashlib.sha256(f"{document}\n{normal}".encode()).hexdigest()


def _listed(rows: Iterable[KodaProposal]) -> list[KodaProposal]:
    return sorted(rows, key=lambda p: (str(p.submission_id), p.position, str(p.pk)))


def _head(listed: list[KodaProposal]) -> analysis.Source:
    lines = [
        f"{number}. {p.text}" + (f" ({p.provision})" if p.provision else "")
        for number, p in enumerate(listed, 1)
    ]
    identity = "\n".join(f"{p.pk}:{p.text}:{p.provision}" for p in listed)
    return analysis.Source(
        document=PROPOSALS_DOCUMENT,
        text="\n".join(lines),
        digest=hashlib.sha256(identity.encode()).hexdigest(),
        label="Koja ettepanekud",
    )


def _number(value: Any) -> int | None:
    found = re.search(r"\d+", str(value or ""))
    return int(found.group()) if found else None


def level_of(outcome: str, *, official: bool, shared: bool = False) -> str:
    """The evidence level a reading may claim (ADR 0227 §6): inference is never more
    than alignment, and «not enough evidence» is never evidence."""
    if outcome == Outcome.INSUFFICIENT:
        return EvidenceLevel.INSUFFICIENT
    if official:
        return EvidenceLevel.SHARED if shared else EvidenceLevel.DIRECT
    if outcome in (Outcome.REFLECTED, Outcome.PARTIAL):
        return EvidenceLevel.ALIGNMENT
    return EvidenceLevel.INSUFFICIENT


def judge(
    *,
    proposals: Iterable[KodaProposal],
    evidence: list[Evidence],
    stage: str,
    stage_label: str = "",
    official: bool = False,
    shared: bool = False,
    bill: Bill | None = None,
    model: Any = None,
    result: runner.Result | None = None,
    context: str = "",
) -> Judged:
    """Ask once what ``evidence`` shows became of ``proposals`` at ``stage``, and store it.

    ``official``: the sources are official documents that answer koda's proposals by
    name (a ministry's comment table, the committee's list of amendments); otherwise
    they are a later text and a match is at most ALIGNMENT. ``shared``: the official
    document names koda among several proposers. ``context`` is added to the task.

    The same proposals against unchanged sources are never sent twice (the analysis is
    cached by the proposals' and the documents' digests); a cached answer is stored
    again, which changes nothing. ``result`` takes the run's counts and its spending
    limit: when the night's limit is reached nothing is sent and ``stopped`` is set.
    """
    listed = _listed(proposals)
    done = Judged()
    if not listed or not evidence:
        return done
    sources = [_head(listed)] + [e.source for e in evidence]
    held = Analysis.objects.filter(
        analysis_type=AnalysisType.PROPOSAL_OUTCOMES,
        source_key=analysis.source_key(AnalysisType.PROPOSAL_OUTCOMES, sources),
        schema_version=analysis.SCHEMA_VERSION,
        prompt_version=analysis.PROMPT_VERSION,
    ).first()
    done.asked = held is None or (
        held.status != AnalysisStatus.DONE and held.attempts < analysis.MAX_ATTEMPTS
    )
    if done.asked:
        if result is not None and not runner.may_ask(result):
            done.asked, done.stopped = False, True
            return done
        if model is None:
            model = analysis.AnthropicModel(service=SERVICE, authorised=True)
    task = OFFICIAL_TASK if official else TEXT_TASK
    # No ``bill``: a bill has one analysis per stage and source, and none supersedes another.
    row = analysis.run(
        AnalysisType.PROPOSAL_OUTCOMES,
        sources,
        context=f"{task} {context}".strip(),
        model=model if done.asked else analysis.MockModel(lambda prompt: {}),
        extra={"stage": stage, "bill": str(bill.uuid) if bill is not None else ""},
        authorised=True,
    )
    done.analysis = row
    if result is not None and done.asked:
        result.sent += 1
        result.rejected += len(row.rejected or [])
        if row.status != AnalysisStatus.DONE:
            result.failed += 1
    if row.status != AnalysisStatus.DONE:
        return done
    by_number = dict(enumerate(listed, 1))
    by_document = {e.source.document: e for e in evidence}
    seen: set[Any] = set()
    for item in row.result.get("proposals") or []:
        proposal = by_number.get(_number(item.get("proposal")) or 0)
        shown = by_document.get(str(item.get("document") or ""))
        if proposal is None or shown is None:
            done.dropped += 1
            continue
        if proposal.pk in seen:
            continue
        seen.add(proposal.pk)
        outcome = str(item.get("outcome"))
        stored, new = record(
            proposal,
            stage=stage,
            stage_label=stage_label,
            outcome=outcome,
            evidence_level=level_of(outcome, official=official, shared=shared),
            official=official and outcome != Outcome.INSUFFICIENT,
            quote=str(item.get("quote") or ""),
            explanation=str(item.get("explanation") or ""),
            evidence=shown,
            bill=bill,
            analysis_row=row,
        )
        done.outcomes.append(stored)
        done.new += int(new)
    if result is not None:
        result.kept += done.new
    return done


@transaction.atomic
def record(
    proposal: KodaProposal,
    *,
    stage: str,
    outcome: str,
    evidence_level: str,
    official: bool,
    quote: str,
    evidence: Evidence,
    stage_label: str = "",
    explanation: str = "",
    bill: Bill | None = None,
    analysis_row: Analysis | None = None,
    model: str = "",
    mocked: bool | None = None,
) -> tuple[ProposalOutcome, bool]:
    """Store what one source shows became of ``proposal`` at ``stage``; ``(row, new)``.

    The same reading as the stage's current row (outcome, level and officialness) carries
    forward: the row and any decision on it stay, and an undecided row takes the newer
    source and passage. A different reading replaces it as the current row, undecided.
    «Not enough evidence» never replaces a reading that found something.
    """
    if stage not in ProposalStage.values or outcome not in Outcome.values:
        raise ValueError(f"unknown stage or outcome: {stage!r} {outcome!r}")
    if evidence_level not in EvidenceLevel.values:
        raise ValueError(f"unknown evidence level: {evidence_level!r}")
    fields: dict[str, Any] = {
        "stage_label": stage_label[:120],
        "quote": quote,
        "explanation": explanation[:1000],
        "source_title": evidence.title[:500],
        "source_url": evidence.url[:1000],
        "source_document": evidence.source.document[:120],
        "source_digest": evidence.source.digest[:64],
        "bill": bill,
        "analysis": analysis_row,
        "model": (model or getattr(analysis_row, "model", ""))[:80],
        "mocked": bool(getattr(analysis_row, "mocked", False)) if mocked is None else mocked,
    }
    KodaProposal.objects.select_for_update(no_key=True).get(pk=proposal.pk)
    current = (
        ProposalOutcome.objects.select_for_update()
        .filter(proposal=proposal, stage=stage, current=True)
        .first()
    )
    if current is not None:
        same = (current.outcome, current.evidence_level, current.official) == (
            outcome,
            evidence_level,
            official,
        )
        weaker = outcome == Outcome.INSUFFICIENT and current.outcome != Outcome.INSUFFICIENT
        if same or weaker:
            if same and current.status == ProposalStatus.PENDING:
                if current.explanation_edited:
                    fields.pop("explanation")  # a person reworded it (ADR 0283 §3)
                for name, value in fields.items():
                    setattr(current, name, value)
                current.save()
            return current, False
        current.current = False
        current.save(update_fields=["current", "updated_at"])
    row = ProposalOutcome.objects.create(
        proposal=proposal,
        stage=stage,
        outcome=outcome,
        evidence_level=evidence_level,
        official=official,
        **fields,
    )
    return row, True


# -- a person's decision, and what counts -------------------------------------------


def waiting(rows: QuerySet[ProposalOutcome]) -> QuerySet[ProposalOutcome]:
    """The current outcomes a person has yet to decide: every one that found something."""
    return rows.filter(current=True, status=ProposalStatus.PENDING).exclude(
        outcome=Outcome.INSUFFICIENT
    )


@transaction.atomic
def decide(row: ProposalOutcome, *, actor: Any, accept: bool) -> ProposalOutcome:
    """«Kinnita» or «Jäta kõrvale» one outcome; a decided or replaced one is refused."""
    held = ProposalOutcome.objects.select_for_update().get(pk=row.pk)
    if held.status != ProposalStatus.PENDING or not held.current:
        raise DomainError(ALREADY)
    held.status = ProposalStatus.ACCEPTED if accept else ProposalStatus.DISMISSED
    held.decided_by = actor
    held.decided_at = timezone.now()
    held.save(update_fields=["status", "decided_by", "decided_at", "updated_at"])
    return held


def counted(rows: QuerySet[ProposalOutcome]) -> QuerySet[ProposalOutcome]:
    """The outcomes Statistika may count (owner, 19.12.2026): an official one at once,
    unless a person set it aside; any other only once a person confirmed it. Current rows
    of proposals still in the ledger, never a simulated one in production."""
    rows = rows.filter(current=True, proposal__status=ProposalStatus.ACCEPTED).filter(
        Q(official=True, status__in=[ProposalStatus.PENDING, ProposalStatus.ACCEPTED])
        | Q(official=False, status=ProposalStatus.ACCEPTED)
    )
    if getattr(settings, "APPLICATION_ENVIRONMENT", "") == "production":
        rows = rows.filter(mocked=False, proposal__mocked=False)
    return rows


def final(rows: Iterable[ProposalOutcome]) -> ProposalOutcome | None:
    """Of one proposal's outcomes, the one of the latest stage (`STAGE_ORDER`)."""
    order = {str(stage): place for place, stage in enumerate(STAGE_ORDER)}
    held = sorted(rows, key=lambda r: (order.get(str(r.stage), -1), r.created_at))
    return held[-1] if held else None


# -- the nightly run ----------------------------------------------------------------

Step = Callable[[HelperSwitch, int, bool, Any, runner.Result], None]


def _step(name: str) -> Step | None:
    try:
        module = importlib.import_module(f"app.ai_helpers.{name}")
    except ModuleNotFoundError as error:
        if error.name != f"app.ai_helpers.{name}":
            raise
        return None
    return getattr(module, "step", None)


@runner.register(Helper.OUTCOMES)
def run(switch: HelperSwitch, limit: int, dry_run: bool, model: Any = None) -> runner.Result:
    """Every step in order, each taking at most ``limit`` items; ``dry_run`` only counts."""
    result = runner.Result(Helper.OUTCOMES)
    if switch.pk is None:
        return result
    for name in STEPS:
        step = _step(name)
        if step is None:
            continue
        try:
            step(switch, limit, dry_run, model, result)
        except Exception as error:  # one step's failure is never the next step's
            logger.exception("ai helper outcomes: step %s failed", name)
            failures.note(error=error)
            result.failed += 1
            result.notes.append(f"{name}: {STEP_FAILED}")
    return result
