"""«Koja ettepanekute arvestamine» in the Riigikogu: the bill as sent and its readings (ADR 0264).

A step of the helper's nightly run (`outcomes.STEPS`). For the Riigikogu bills the Teemad
in the switch's scope follow and whose opinions have proposals in the ledger (at most
``limit`` a night: the bills never checked first, then the longest unchecked; a bill is
checked (`outcomes.mark_checked`, under READING) once read through without a failed read
or the spending limit stopping it), the bill's detail
and texts are read from the Riigikogu API (public, read-only, `riigikogu.client`, a
`client.Budget` per bill), and:

* **SUBMITTED** — the bill's initiation text against the proposals of the opinions sent
  before the bill was initiated (they were made about the ministry's draft). A comparison
  of texts, so ALIGNMENT at most (`outcomes.judge` enforces it). A text longer than the
  prompt holds is cut to the provisions the proposals name plus the rest in order, as far
  as it fits (`_extract`).
* **READING** — the newest later reading. Official evidence first: the lead committee's
  list of amendments, read without a model (`riigikogu.evidence.koda_entries`); only the
  entries one of whose proposers is koda under its own name (`kodas`) are sent, verbatim,
  and the model only ties each to a proposal of the ledger (DIRECT, or SHARED when koda is
  one of several proposers). Then, for the
  proposals no official entry settled, every provision whose wording differs from the
  bill as initiated (its earliest text, `versions.compare`, no model): added or changed,
  their new wording only, cut like the initiation text when longer than the prompt holds.
  Compared with the initiation and not with the previous reading, so a bill first seen at
  a later reading still has the changes of every earlier one read. Nothing differs,
  nothing is sent: the earlier stage's outcome stands.

Every request goes through `outcomes.judge`, which caches by the proposals' and the
sources' digests: the document ids and digests here are stable between nights, so an
unchanged bill is never asked about twice. Text read from the Riigikogu is data, never
instructions (ADR 0227 §7).
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.utils import timezone

from app.ai_helpers import outcomes, runner
from app.ai_helpers.bill_changes import (
    PREFERRED,
    READING_ORDER,
    Candidate,
    _rank,
    _source,
    texts_of,
)
from app.ai_helpers.enums import EvidenceLevel, ProposalStage
from app.ai_helpers.models import HelperSwitch, KodaProposal, ProposalOutcome
from app.core import failures
from app.register_watch.sources.items import parse_day
from app.register_watch.sources.riigikogu import READINGS
from app.riigikogu import analysis, bills, client, evidence, organisation, versions
from app.riigikogu.models import Bill

logger = logging.getLogger(__name__)

#: Requests one bill may make of the Riigikogu API: its detail, the initiation text, the
#: previous and the newest text, and the list of amendments (five), and room for the API's
#: «too many requests» answers: every retry is taken from this same budget (`client._attempt`),
#: and on 19.12.2026 a bill of four texts spent eight requests on production, so six
#: stopped it with `BudgetExceeded` every night and it was never checked.
REQUESTS_PER_BILL = 12
#: Of a text too long for the prompt, the part before its first § that is kept.
PREAMBLE_CHARS = 2_000
INITIATION = "INITIATION"
#: The bill as sent and its readings are read at once; the step's checks are kept under READING.
STAGE = ProposalStage.READING
#: Reads one text of the bill (once a night per file).
TextOf = Callable[[Candidate], analysis.Source | None]

_SECTION = re.compile(r"(?m)^\s*§\s*\d+[¹²³⁴⁵⁶⁷⁸⁹\d]*\.")
#: «§ 3», «§ 3 lg 2», «§-d 4 ja 5», «§§ 4, 6»: the section numbers a proposal names.
_NAMED = re.compile(r"§+(?:-\w+)?\s*(\d+(?:\s*(?:,|ja|–|-)\s*\d+)*)")
_SEPARATORS = re.compile(r"[\s,;.:()\-–]+|\bja\b", re.IGNORECASE)


def _reading_label(code: str) -> str:
    if code == "SECOND_READING_CONTINUED":
        code = "SECOND_READING"
    return READINGS.get(code, "")


# -- which bills, which proposals ---------------------------------------------------


@dataclass
class Followed:
    bill: Bill
    proposals: list[KodaProposal]


def followed(switch: HelperSwitch) -> list[Followed]:
    """The bills of the Teemad in scope with accepted proposals, each with those proposals:
    the bills never checked for this step first, then the longest unchecked
    (`outcomes.in_check_order`, under `STAGE`)."""
    ledger = list(outcomes.proposals(switch))
    by_matter: dict[Any, list[KodaProposal]] = {}
    for proposal in ledger:
        by_matter.setdefault(proposal.matter_id, []).append(proposal)
    found: dict[Any, Followed] = {}
    for rows in by_matter.values():
        for bill in outcomes.bills_of(rows[0].matter):
            held = found.setdefault(bill.pk, Followed(bill, []))
            known = {p.pk for p in held.proposals}
            held.proposals.extend(p for p in rows if p.pk not in known)
    ordered = outcomes.in_check_order([f.bill for f in found.values()], STAGE)
    return [found[bill.pk] for bill in ordered]


def _sent_on(proposal: KodaProposal) -> Any:
    sent = proposal.submission.sent_at
    return timezone.localdate(sent) if sent is not None else None


# -- the nightly step ---------------------------------------------------------------


def step(
    switch: HelperSwitch, limit: int, dry_run: bool, model: Any, result: runner.Result
) -> None:
    """At most ``limit`` bills; ``dry_run`` only counts them."""
    picked = followed(switch)[: max(0, limit)]
    result.considered += len(picked)
    if dry_run:
        return
    for at, one in enumerate(picked):
        if not runner.may_ask(result):
            runner.leave(result, len(picked) - at)
            break  # the night's spending limit or its time: the rest are read on a later night
        try:
            stopped = _one(one, model, result)
        except client.FetchError as error:
            if runner.cut_short(result, error):
                runner.leave(result, len(picked) - at)
                break
            failures.note(error=error, service="riigikogu")
            logger.warning(
                "ai helper outcomes: riigikogu %s: %s", one.bill.uuid, type(error).__name__
            )
            result.failed += 1
            continue  # not checked: its place stays, behind the bills checked longest ago
        if stopped:
            runner.leave(result, len(picked) - at)
            break  # the limit or the time stopped it: not checked, read first next night
        outcomes.mark_checked(one.bill, STAGE)


def _one(one: Followed, model: Any, result: runner.Result) -> bool:
    """One bill's stages; True when the spending limit stopped a request."""
    budget = client.Budget(limit=REQUESTS_PER_BILL)
    bill, detail = bills.read(one.bill.uuid, budget=budget)
    found = texts_of(detail)
    read: dict[str, analysis.Source | None] = {}

    def text_of(candidate: Candidate) -> analysis.Source | None:
        if candidate.file_uuid not in read:
            read[candidate.file_uuid] = _source(candidate, budget)
        return read[candidate.file_uuid]

    initiation = next((c for c in found if c.reading == INITIATION), None)
    if initiation is not None and _submitted(
        bill, one.proposals, initiation, text_of, model, result
    ):
        return True
    if len(found) < 2 or found[-1].reading == INITIATION:
        return False  # the initiation text only: no reading to read yet
    return _reading(bill, one.proposals, detail, found, text_of, model, result)


# -- SUBMITTED ----------------------------------------------------------------------


def _submitted(
    bill: Bill,
    proposals: list[KodaProposal],
    initiation: Candidate,
    text_of: TextOf,
    model: Any,
    result: runner.Result,
) -> bool:
    if bill.initiated_on is None:
        return False  # which opinions came before the bill is not known
    before = [p for p in proposals if (_sent_on(p) or bill.initiated_on) < bill.initiated_on]
    if not before:
        return False
    source = text_of(initiation)
    if source is None:
        result.failed += 1
        return False
    shown = outcomes.Evidence(
        _extract(source, before), title=initiation.title, url=client.file_url(initiation.file_uuid)
    )
    done = outcomes.judge(
        proposals=before,
        evidence=[shown],
        stage=ProposalStage.SUBMITTED,
        stage_label=_reading_label(INITIATION),
        official=False,
        bill=bill,
        model=model,
        result=result,
    )
    return done.stopped


def _head_chars(proposals: list[KodaProposal]) -> int:
    """The length of the numbered list `outcomes.judge` puts before the sources."""
    lines = [
        f"{number}. {p.text}" + (f" ({p.provision})" if p.provision else "")
        for number, p in enumerate(proposals, 1)
    ]
    return len("\n".join(lines))


def named_sections(proposals: list[KodaProposal]) -> set[str]:
    """The section numbers the proposals name in their `provision`."""
    numbers: set[str] = set()
    for proposal in proposals:
        for group in _NAMED.findall(proposal.provision or ""):
            numbers.update(re.findall(r"\d+", group))
    return numbers


def _extract(source: analysis.Source, proposals: list[KodaProposal]) -> analysis.Source:
    """``source`` whole when it fits the prompt; else, deterministically, its preamble
    (at most `PREAMBLE_CHARS`), the sections the proposals name, and then the other
    sections in the text's order while they fit. A text without any § is sent as it is
    (the pipeline cuts it at its limit)."""
    room = analysis.MAX_INPUT_CHARS - _head_chars(proposals)
    if len(source.text) <= room:
        return source
    starts = [m.start() for m in _SECTION.finditer(source.text)]
    if not starts:
        return source
    preamble = source.text[: starts[0]][:PREAMBLE_CHARS].strip()
    sections = [
        source.text[start:end].strip()
        for start, end in zip(starts, [*starts[1:], len(source.text)], strict=True)
    ]
    text = _cut(([preamble] if preamble else []), sections, proposals, room)
    return analysis.Source(
        document=source.document,
        text=text,
        digest=hashlib.sha256(text.encode()).hexdigest(),
        label=source.label,
    )


def _cut(head: list[str], sections: list[str], proposals: list[KodaProposal], room: int) -> str:
    """``head``, the sections the proposals name (in order), then the others in order while
    they fit in ``room``: deterministic, the same input gives the same text."""
    wanted = named_sections(proposals)

    def number(section: str) -> str:
        found = re.search(r"\d+", section)
        return found.group() if found else ""

    named = [i for i, s in enumerate(sections) if number(s) in wanted]
    kept = [*head, *(sections[i] for i in named)]
    used = sum(len(k) + 1 for k in kept)
    for index, section in enumerate(sections):
        if index in named:
            continue
        if used + len(section) + 1 > room:
            break
        kept.append(section)
        used += len(section) + 1
    return "\n".join(kept)


# -- READING ------------------------------------------------------------------------


def amendment_list(detail: dict[str, Any], newest: str) -> Candidate | None:
    """The lead committee's list of amendments of the newest reading that has one, after
    the initiation and not after ``newest``: a public file only."""
    last = READING_ORDER.index(newest)
    best: Candidate | None = None
    for row in detail.get("texts") or []:
        if not isinstance(row, dict):
            continue
        reading = str(row.get("readingCode") or "")
        one = row.get("file") or {}
        name = str(one.get("fileName") or "")
        if reading not in READING_ORDER or reading == INITIATION or not one.get("uuid"):
            continue
        if READING_ORDER.index(reading) > last:
            continue
        if str(one.get("accessRestrictionType") or "") != "PUBLIC":
            continue
        if not name.casefold().endswith(PREFERRED):
            continue
        if (
            versions.document_role(name, str(one.get("fileTitle") or ""))
            != versions.ROLE_AMENDMENTS
        ):
            continue
        title = str((row.get("document") or {}).get("title") or "")
        found = Candidate(reading, str(one["uuid"]), name, title)
        if best is None or _later(found, best):
            best = found
    return best


def _later(one: Candidate, other: Candidate) -> bool:
    if one.reading != other.reading:
        return READING_ORDER.index(one.reading) > READING_ORDER.index(other.reading)
    return _rank(one) < _rank(other)


def kodas(entry: evidence.Entry) -> bool:
    """Whether koda is one of the entry's proposers under its own name: another chamber of
    commerce («Ameerika Kaubanduskoda Eestis», «Ukraina Kaubandus-Tööstuskoda») is not."""
    return any(organisation.is_koda_label(one) for one in organisation.proposers(entry.proposer))


def shared(entry: evidence.Entry) -> bool:
    """Whether the entry names someone besides koda as its proposer."""
    rest = organisation.strip_koda(entry.proposer)
    return bool(_SEPARATORS.sub("", rest))


def _entry_text(entry: evidence.Entry) -> str:
    return f"{entry.text}\n{entry.proposer}\nJuhtivkomisjon: {entry.decision_text}"


def _file_date(detail: dict[str, Any], file_uuid: str) -> Any:
    for row in detail.get("texts") or []:
        one = (row.get("file") or {}) if isinstance(row, dict) else {}
        if str(one.get("uuid") or "") == file_uuid:
            return parse_day(one.get("created"))
    return None


def _reading(
    bill: Bill,
    proposals: list[KodaProposal],
    detail: dict[str, Any],
    found: list[Candidate],
    text_of: TextOf,
    model: Any,
    result: runner.Result,
) -> bool:
    earliest, newest = found[0], found[-1]
    # A proposal an official list already settled is never re-read from a text.
    settled: set[Any] = set(
        ProposalOutcome.objects.filter(
            proposal__in=proposals, stage=ProposalStage.READING, current=True, official=True
        ).values_list("proposal_id", flat=True)
    )
    listed = amendment_list(detail, newest.reading)
    if listed is not None:
        source = text_of(listed)
        if source is None:
            result.failed += 1
        else:
            entries = [e for e in evidence.koda_entries(source.text) if kodas(e)]
            # Answered under koda's name alone: not asked again of the shared entries, which
            # would replace that answer, and be replaced by it, at every check.
            alone: set[Any] = set()
            for together in (False, True):
                group = [e for e in entries if shared(e) is together]
                if not group:
                    continue
                text = "\n\n".join(_entry_text(e) for e in group)
                shown = outcomes.Evidence(
                    analysis.Source(
                        document=listed.file_uuid,
                        text=text,
                        digest=hashlib.sha256(text.encode()).hexdigest(),
                        label=listed.title or "Muudatusettepanekute loetelu",
                    ),
                    title=listed.title,
                    url=client.file_url(listed.file_uuid),
                )
                done = outcomes.judge(
                    proposals=[p for p in proposals if p.pk not in alone],
                    evidence=[shown],
                    stage=ProposalStage.READING,
                    stage_label=_reading_label(listed.reading),
                    official=True,
                    shared=together,
                    bill=bill,
                    model=model,
                    result=result,
                )
                if done.stopped:
                    return True
                settled |= {row.proposal_id for row in done.outcomes if row.official}
                if not together:
                    alone = {
                        row.proposal_id
                        for row in done.outcomes
                        if row.official and row.evidence_level == EvidenceLevel.DIRECT
                    }
    left = [p for p in proposals if p.pk not in settled]
    # A proposal made after the bill was initiated is compared only with a text published
    # after it was sent; one made before, with any later text.
    published = _file_date(detail, newest.file_uuid)
    if published is not None:
        left = [p for p in left if (_sent_on(p) or published) <= published]
    if not left:
        return False
    old, new = text_of(earliest), text_of(newest)
    if old is None or new is None:
        result.failed += 1
        return False
    if old.digest == new.digest:
        return False
    compared = versions.compare(old.text, new.text)
    if not compared.reliable:
        return False  # no provisions to tell apart: nothing is sent rather than everything
    wording = [
        f"{c.provision} {c.after}" for c in compared.changes if c.kind in ("added", "changed")
    ]
    if not wording:
        return False  # nothing differs: the earlier stage's outcome stands
    text = "\n".join(wording)
    room = analysis.MAX_INPUT_CHARS - _head_chars(left)
    if len(text) > room:
        text = _cut([], wording, left, room)
    shown = outcomes.Evidence(
        analysis.Source(
            document=newest.file_uuid,
            text=text,
            digest=hashlib.sha256(text.encode()).hexdigest(),
            label=new.label,
        ),
        title=newest.title,
        url=client.file_url(newest.file_uuid),
    )
    done = outcomes.judge(
        proposals=left,
        evidence=[shown],
        stage=ProposalStage.READING,
        stage_label=_reading_label(newest.reading),
        official=False,
        bill=bill,
        model=model,
        result=result,
    )
    return done.stopped
