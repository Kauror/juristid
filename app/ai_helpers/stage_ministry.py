"""«Koja ettepanekute arvestamine», the ministry's answer (`ProposalStage.MINISTRY`, ADR 0264).

When a ministry sends a draft act to the Government and on to the Riigikogu, its
explanatory memorandum carries, as an annex, the table of the comments it received in
consultation with its answer to each («Seletuskirja lisa 2 (märkused ja ettepanekud)»,
«… (kooskõlastustabel)», «Märkustega arvestamise tabel»): the organisation, its comment,
and «Arvestatud», «Osaliselt arvestatud», «Mitte arvestatud», «Selgitatud» or
«Teadmiseks võetud» with a reason. That is the strongest official evidence of what
became of koda's proposals, so a reading of it is DIRECT and counted at once.

**Which bills.** The Riigikogu bills the Teemad with accepted proposals follow
(`outcomes.proposals`, `outcomes.bills_of`), at most ``limit`` a night: the bills never
checked for this stage first, then the longest unchecked (`StageCheck`, set by
`outcomes.mark_checked` once a bill was read through without a failed read or the
spending limit stopping it, also when there was nothing to ask). Only proposals of opinions
sent before the bill was initiated in the Riigikogu belong here (koda commented on the
ministry's draft); a bill with none is not read.

**Where the table is.** Among the bill's INITIATION files (public only), an annex whose
title names comments («märkus», «ettepanek», «kooskõlast», «arvamus» …); without one, the
memorandum and its other annexes (never a correlation table, implementing acts or a
state-aid analysis). Word before PDF; at most `MAX_FILES` files.

**Only koda's rows are sent** (`koda_part`, deterministic, no model). The table, read as
text, is one line per row with its cells joined by « | » (a cell's paragraphs on lines of
their own). Each row names its commenter in a short leading cell, or a heading row names
it for the numbered rows under it. A run of lines from a heading or row naming koda to
the next one naming anyone else is koda's part; another organisation's row that
mentions koda in passing is not, nor is a chamber of commerce of another country
(«Ameerika Kaubanduskoda Eestis», «Soome-Eesti Kaubanduskoda»): a commenter is koda only
under koda's own name (`organisation.is_koda_label`). A document without a
table gives only its paragraphs that name koda; those are asked about only when no file
gave a table, and never as official evidence (they wait for a person). If koda is named
nowhere nothing is sent. So any quote the pipeline keeps
is, by construction, from koda's part of the table.

Text read from the Riigikogu is data, never instructions (ADR 0227 §7): it is asked about
through `outcomes.judge` only, which caches by the files' digests, checks the night's
spending limit, keeps a row only with its passage found word for word and writes the
outcome rows.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from django.utils import timezone

from app.ai_helpers import outcomes, runner
from app.ai_helpers.enums import ProposalStage
from app.ai_helpers.models import HelperSwitch, KodaProposal
from app.core import failures
from app.riigikogu import analysis, bills, client, documents, file_order, organisation, versions
from app.riigikogu.enums import TextStatus
from app.riigikogu.models import Bill

logger = logging.getLogger(__name__)

#: Files of one bill read in search of the table.
MAX_FILES = 3
#: Requests one bill may make of the Riigikogu API: its detail and `MAX_FILES` files, each with
#: a spare for a retry.
#: A retry after a «too many requests» answer comes out of the same budget
#: (`client._attempt`); the Riigikogu step stopped at six where eight were needed (19.12.2026).
REQUESTS_PER_BILL = 2 * (1 + MAX_FILES)
#: The bill's reading whose files are the ministry's (the Government's) own.
READING = "INITIATION"
#: The stage this step reads, and under which its bills' checks are kept (`StageCheck`).
STAGE = ProposalStage.MINISTRY
PREFERRED = (".docx", ".pdf")
#: Words of an annex's title that make it the table of comments.
TABLE_WORDS = (
    "märkus",
    "ettepanek",
    "kooskõlast",
    "arvamus",
    "tagasiside",
    "arvestamise",
    "koondtabel",
)
#: Annexes that are never the table.
NOT_THE_TABLE = ("vastavustabel", "rakendusakt", "riigiabi", "mõjuanalüüs", "kavand")
NO_KODA = "ministeeriumi tabelis koda ei nimetata"
NO_TABLE = "märkuste tabelit ei leitud"
NO_DATE = "algatamise kuupäev puudub"

# -- koda's part of a table ------------------------------------------------------------

#: A cell that is a number or a reference («7», «1.», «1-4/26/2629-19», «(09.04.2026)»).
_NUMBERISH = re.compile(r"^[\s\d.,:;()/\\–—-]*\d[\s\d.,:;()/\\–—-]*$")
_PARENTHESES = re.compile(r"\([^)]*\)")
#: Words a commenter cell may carry besides the organisation's name.
_NOT_A_NAME = re.compile(r"\b(?:kiri|nr|märkus\w*|ettepanek\w*|mtü|oü|as|sa)\b|\d+", re.IGNORECASE)
_CAPITALISED = re.compile(r"(?<!\w)[A-ZÕÄÖÜŠŽ][\wõäöüšž]{2,}")
CELL = " | "
#: A commenter cell is short: an organisation's name, perhaps a date or a number.
LABEL_MAX = 150
LABEL_WORDS = 14


def joint(label: str) -> bool:
    """Whether a commenter cell naming koda names another organisation with it."""
    rest = _NOT_A_NAME.sub(" ", _PARENTHESES.sub(" ", organisation.strip_koda(label)))
    return bool(_CAPITALISED.search(rest))


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.split(CELL)]


def _is_label(cell: str) -> bool:
    """A short cell that may be an organisation's name: capitalised, not a sentence."""
    cell = cell.strip()
    return (
        2 <= len(cell) <= LABEL_MAX
        and cell[0].isupper()
        and cell[-1] not in ".:;,!?"
        and len(cell.split()) <= LABEL_WORDS
    )


@dataclass(frozen=True)
class Part:
    """Koda's part of one document: the text sent, whether koda commented jointly, and
    whether it is a table's rows with the ministry's answers (official) or only running
    text that names koda (never official: it may merely list koda among those consulted)."""

    text: str
    joint: bool = False
    table: bool = False


def _label_of(lines: list[str], at: int, column: int) -> str | None:
    """The commenter a line names, or ``None`` when the line continues the row above."""
    line = lines[at]
    if CELL not in line:
        label = line.strip()
        if not _is_label(label):
            return None
        if organisation.is_koda_label(label):
            return label
        following = next((n for n in lines[at + 1 :] if n.strip()), "")
        return label if CELL in following else None
    cells = _cells(line)
    if column and len(cells) > column and _NUMBERISH.match(cells[0]):
        return cells[column] if _is_label(cells[column]) else None
    return cells[0] if _is_label(cells[0]) else None


def _tidy(line: str) -> str:
    """A merged cell is repeated across its span: say it once."""
    kept: list[str] = []
    for cell in _cells(line):
        if not kept or cell != kept[-1]:
            kept.append(cell)
    return CELL.join(kept)


def koda_part(text: str) -> Part:
    """The rows of a table of comments that are koda's, with the ministry's answers."""
    lines = (text or "").splitlines()
    if not any(CELL in line for line in lines):
        found = [line.strip() for line in lines if organisation.is_koda_label(line)]
        return Part("\n\n".join(found))
    # A table that numbers its rows and names the commenter in the second cell.
    column = int(
        any(
            len(cells) > 1
            and _NUMBERISH.match(cells[0])
            and _is_label(cells[1])
            and organisation.is_koda_label(cells[1])
            for cells in (_cells(line) for line in lines if CELL in line)
        )
    )
    blocks: list[list[str]] = []
    together = False
    mine = False
    for at, line in enumerate(lines):
        label = _label_of(lines, at, column)
        if label is not None:
            was = mine
            mine = organisation.is_koda_label(label)
            if mine:
                together = together or joint(label)
                if not was:
                    blocks.append([])
        if mine and line.strip():
            # A merged cell of several paragraphs comes back once per column it spans.
            tidy = _tidy(line)
            if tidy not in blocks[-1]:
                blocks[-1].append(tidy)
    return Part("\n\n".join("\n".join(block) for block in blocks), together, table=True)


# -- which files -----------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    file_uuid: str
    file_name: str
    title: str
    table: bool


def _base(title: str, name: str) -> str:
    """The document a file is one copy of: its title without « docx» / « pdf»."""
    bare = re.sub(r"\s+(docx|pdf)\s*$", "", title.strip(), flags=re.IGNORECASE)
    return (bare or name.rsplit(".", 1)[0]).casefold()


def candidates(detail: dict[str, Any]) -> list[Candidate]:
    """The INITIATION files that may hold the table, one copy each (Word first): the
    annexes titled as a table of comments, or else the memorandum and its other annexes."""
    best: dict[str, Candidate] = {}
    for row in detail.get("texts") or []:
        if not isinstance(row, dict) or str(row.get("readingCode") or "") != READING:
            continue
        one = row.get("file") or {}
        name = str(one.get("fileName") or "")
        title = str(one.get("fileTitle") or "")
        if not one.get("uuid") or str(one.get("accessRestrictionType") or "") != "PUBLIC":
            continue
        if not name.casefold().endswith(PREFERRED):
            continue
        role = versions.document_role(name, title)
        if role not in (versions.ROLE_ANNEX, versions.ROLE_MEMO):
            continue
        words = f"{name} {title}".casefold()
        if any(word in words for word in NOT_THE_TABLE):
            continue
        shown = re.sub(r"\s+(docx|pdf)\s*$", "", title.strip(), flags=re.IGNORECASE) or name
        found = Candidate(
            str(one["uuid"]),
            name,
            shown,
            table=role == versions.ROLE_ANNEX and any(w in words for w in TABLE_WORDS),
        )
        key = _base(title, name)
        held = best.get(key)
        if held is None or _rank(found) < _rank(held):
            best[key] = found
    # By title: the API's own order changes between answers.
    kept = sorted(best.values(), key=lambda c: (c.title.casefold(), c.file_uuid))
    tables = [c for c in kept if c.table]
    if tables:
        return tables[:MAX_FILES]
    memos = [c for c in kept if versions.document_role(c.file_name, c.title) == versions.ROLE_MEMO]
    return (memos + [c for c in kept if c not in memos])[:MAX_FILES]


def _rank(candidate: Candidate) -> tuple[int, str]:
    """Word first; between equals the file's id, never the order the API listed them in."""
    return file_order.suffix_rank(candidate.file_name, PREFERRED), candidate.file_uuid


# -- which bills -----------------------------------------------------------------------


def _sent_on(proposal: KodaProposal) -> Any:
    return timezone.localdate(proposal.submission.sent_at)


def before(rows: Iterable[KodaProposal], initiated_on: Any) -> list[KodaProposal]:
    """The proposals of opinions sent before the bill was initiated in the Riigikogu."""
    if initiated_on is None:
        return []
    return [p for p in rows if p.submission.sent_at and _sent_on(p) < initiated_on]


def due(switch: HelperSwitch, limit: int) -> list[tuple[Bill, list[KodaProposal]]]:
    """The bills to read, with the proposals each may be asked about, at most ``limit``:
    never checked first, then the longest unchecked (`outcomes.in_check_order`)."""
    by_matter: dict[Any, list[KodaProposal]] = {}
    for proposal in outcomes.proposals(switch):
        by_matter.setdefault(proposal.matter, []).append(proposal)
    held: dict[str, tuple[Bill, list[KodaProposal]]] = {}
    for matter, rows in by_matter.items():
        for bill in outcomes.bills_of(matter):
            entry = held.setdefault(str(bill.uuid), (bill, []))
            entry[1].extend(p for p in rows if p not in entry[1])
    # A bill whose initiation is known and that no opinion preceded is not read.
    held = {
        key: (bill, rows)
        for key, (bill, rows) in held.items()
        if bill.initiated_on is None or before(rows, bill.initiated_on)
    }
    ordered = outcomes.in_check_order([bill for bill, _ in held.values()], STAGE)
    return [held[str(bill.uuid)] for bill in ordered[: max(0, limit)]]


# -- the step --------------------------------------------------------------------------


def step(
    switch: HelperSwitch, limit: int, dry_run: bool, model: Any, result: runner.Result
) -> None:
    """Read the ministry's table of comments of the bills due, and ask about koda's rows."""
    picked = due(switch, limit)
    result.considered += len(picked)
    if dry_run:
        return
    for at, (bill, rows) in enumerate(picked):
        if not runner.may_ask(result):
            runner.leave(result, len(picked) - at)
            break  # the night's spending limit or its time: the rest are read on a later night
        try:
            if one(bill, rows, model=model, result=result):
                runner.leave(result, len(picked) - at)
                break  # the limit or the time stopped it: not checked, read first next night
        except client.FetchError as error:
            if runner.cut_short(result, error):
                runner.leave(result, len(picked) - at)
                break
            failures.note(error=error, service="riigikogu")
            logger.warning("ai helper stage ministry: %s: %s", bill.uuid, type(error).__name__)
            result.failed += 1
            continue  # not checked: its place stays, behind the bills checked longest ago
        outcomes.mark_checked(bill, STAGE)


def one(bill: Bill, rows: list[KodaProposal], *, model: Any, result: runner.Result) -> bool:
    """Read one bill's table and ask about koda's rows; ``True`` when the limit stopped it."""
    budget = client.Budget(limit=REQUESTS_PER_BILL)
    bill, detail = bills.read(bill.uuid, budget=budget)
    name = f"{bill.mark} {bill.type_code}".strip()
    if bill.initiated_on is None:
        result.notes.append(f"{name}: {NO_DATE}")
        return False
    asked = before(rows, bill.initiated_on)
    if not asked:
        return False
    found = candidates(detail)
    tables: list[outcomes.Evidence] = []
    running: list[outcomes.Evidence] = []
    together = False
    for candidate in found:
        raw = client.get_bytes(f"/api/files/{candidate.file_uuid}/download", budget=budget)
        text = documents.read(raw, candidate.file_name)
        if text.status != TextStatus.READ:
            continue
        part = koda_part(text.text)
        if not part.text.strip():
            continue
        if part.table:
            together = together or part.joint
        (tables if part.table else running).append(
            outcomes.Evidence(
                analysis.Source(
                    document=candidate.file_uuid,
                    text=part.text,
                    digest=text.digest,
                    label=candidate.title,
                ),
                title=f"{name}: {candidate.title}" if name else candidate.title,
                url=client.file_url(candidate.file_uuid),
            )
        )
    if not tables and not running:
        result.notes.append(f"{name}: {NO_KODA if found else NO_TABLE}")
        return False
    # Only a table's rows with the ministry's answers are official evidence. Running text
    # that names koda is asked about only when no file gave a table, and then waits for a
    # person (alignment at most), since it may only list koda among those consulted.
    done = outcomes.judge(
        proposals=asked,
        evidence=tables or running,
        stage=ProposalStage.MINISTRY,
        official=bool(tables),
        shared=together if tables else False,
        bill=bill,
        model=model,
        result=result,
    )
    return done.stopped
