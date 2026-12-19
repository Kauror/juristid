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
checked for this stage first, then the longest unchecked. Only proposals of opinions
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
(«Ameerika Kaubanduskoda Eestis», «Soome-Eesti Kaubanduskoda»). A document without a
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

from django.core.cache import cache
from django.utils import timezone

from app.ai_helpers import outcomes, runner
from app.ai_helpers.enums import ProposalStage
from app.ai_helpers.models import HelperSwitch, KodaProposal
from app.riigikogu import analysis, bills, client, documents, organisation, versions
from app.riigikogu.enums import AnalysisType, TextStatus
from app.riigikogu.models import Analysis, Bill

logger = logging.getLogger(__name__)

#: Files of one bill read in search of the table.
MAX_FILES = 3
#: Requests one bill may make of the Riigikogu API: its detail and `MAX_FILES` files.
REQUESTS_PER_BILL = 1 + MAX_FILES
#: The bill's reading whose files are the ministry's (the Government's) own.
READING = "INITIATION"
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
#: Where the last check of a bill is remembered (no migration: a lost marker only means
#: the bill is read again, and `outcomes.judge` never asks about an unchanged table twice).
CHECKED_KEY = "ai_helpers:stage_ministry:checked:{uuid}"

NO_KODA = "ministeeriumi tabelis koda ei nimetata"
NO_TABLE = "märkuste tabelit ei leitud"
NO_DATE = "algatamise kuupäev puudub"

# -- koda's part of a table ------------------------------------------------------------

#: Koda's names in a table's commenter cell: the full forms `organisation` knows, the bare
#: «Kaubanduskoda» and the abbreviation «EKTK».
_KODA_LABEL = re.compile(
    r"(?<![\w-])(?:eesti\s+)?kaubandus\s*[-‐‑–]\s*(?:ja\s+)?t[öo]{1,2}stusko(?:da|ja)\w*"
    r"|(?<![\w-])(?:eesti\s+)?kaubandusko(?:da|ja)\w*"
    r"|(?<!\w)EKTK(?!\w)",
    re.IGNORECASE,
)
#: The Eesti Põllumajandus-Kaubanduskoda is a different organisation.
_NOT_KODA = re.compile(r"p[õo]llumajandus\s*[-‐‑–]?\s*(?:ja\s+)?kaubandusko\w*", re.IGNORECASE)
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


#: Words that may stand right before koda's name without making it another organisation.
_JOINING = {"ja", "ning", "ega", "ka", "ehk", "või"}


def _own_name(text: str, match: re.Match[str]) -> bool:
    """Whether one match of a chamber's name is koda's own: not qualified by a word in front
    («Ameerika Kaubanduskoda», «Soome-Eesti Kaubanduskoda», «Rahvusvaheline Kaubanduskoda»)
    and not followed by «Eestis» («Rootsi Kaubanduskoda Eestis»)."""
    if match.group().upper() == "EKTK":
        return True
    before = text[: match.start()].split()
    word = before[-1] if before else ""
    if word and not (
        word[-1] in ",;/&(|"
        or word.casefold() in _JOINING
        or (word[0].islower() and not word.endswith("-"))
        or not any(ch.isalpha() for ch in word)
    ):
        return False
    after = text[match.end() :].split()
    return not (after and after[0].strip(",.;:()").casefold() == "eestis")


def names_koda(text: str) -> bool:
    """Whether ``text`` names koda itself: never the Põllumajandus-Kaubanduskoda, nor a
    chamber of commerce of another country or a foreign-qualified one."""
    rest = _NOT_KODA.sub(" ", text or "")
    if not (organisation.names_koda(rest) or _KODA_LABEL.search(rest)):
        return False
    return any(_own_name(rest, match) for match in _KODA_LABEL.finditer(rest))


def joint(label: str) -> bool:
    """Whether a commenter cell naming koda names another organisation with it."""
    rest = _KODA_LABEL.sub(" ", _NOT_KODA.sub(" ", label))
    rest = _NOT_A_NAME.sub(" ", _PARENTHESES.sub(" ", rest))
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
        if names_koda(label):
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
        found = [line.strip() for line in lines if names_koda(line)]
        return Part("\n\n".join(found))
    # A table that numbers its rows and names the commenter in the second cell.
    column = int(
        any(
            len(cells) > 1
            and _NUMBERISH.match(cells[0])
            and _is_label(cells[1])
            and names_koda(cells[1])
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
            mine = names_koda(label)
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
    kept = list(best.values())
    tables = [c for c in kept if c.table]
    if tables:
        return tables[:MAX_FILES]
    memos = [c for c in kept if versions.document_role(c.file_name, c.title) == versions.ROLE_MEMO]
    return (memos + [c for c in kept if c not in memos])[:MAX_FILES]


def _rank(candidate: Candidate) -> int:
    name = candidate.file_name.casefold()
    return next(i for i, suffix in enumerate(PREFERRED) if name.endswith(suffix))


# -- which bills -----------------------------------------------------------------------


def _sent_on(proposal: KodaProposal) -> Any:
    return timezone.localdate(proposal.submission.sent_at)


def before(rows: Iterable[KodaProposal], initiated_on: Any) -> list[KodaProposal]:
    """The proposals of opinions sent before the bill was initiated in the Riigikogu."""
    if initiated_on is None:
        return []
    return [p for p in rows if p.submission.sent_at and _sent_on(p) < initiated_on]


def last_checked(uuids: list[str]) -> dict[str, Any]:
    """When each bill was last checked for this stage, if ever."""
    found: dict[str, Any] = {}
    keys = {CHECKED_KEY.format(uuid=u): u for u in uuids}
    for key, when in cache.get_many(list(keys)).items():
        found[keys[key]] = when
    for row in Analysis.objects.filter(
        analysis_type=AnalysisType.PROPOSAL_OUTCOMES,
        result__stage=ProposalStage.MINISTRY,
        result__bill__in=uuids,
    ).values("result", "updated_at"):
        bill_uuid = str(row["result"].get("bill") or "")
        if bill_uuid and (bill_uuid not in found or found[bill_uuid] < row["updated_at"]):
            found[bill_uuid] = row["updated_at"]
    return found


def _remember(bill: Bill) -> None:
    cache.set(CHECKED_KEY.format(uuid=bill.uuid), timezone.now(), timeout=None)


def due(switch: HelperSwitch, limit: int) -> list[tuple[Bill, list[KodaProposal]]]:
    """The bills to read, with the proposals each may be asked about, at most ``limit``:
    never checked first, then the longest unchecked."""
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
    checked = last_checked(list(held))
    never = sorted(
        (k for k in held if k not in checked),
        key=lambda k: (-(held[k][0].initiated_on or timezone.localdate()).toordinal(), k),
    )
    seen = sorted((k for k in held if k in checked), key=lambda k: checked[k])
    return [held[k] for k in (never + seen)[: max(0, limit)]]


# -- the step --------------------------------------------------------------------------


def step(
    switch: HelperSwitch, limit: int, dry_run: bool, model: Any, result: runner.Result
) -> None:
    """Read the ministry's table of comments of the bills due, and ask about koda's rows."""
    picked = due(switch, limit)
    result.considered += len(picked)
    if dry_run:
        return
    for bill, rows in picked:
        if not runner.may_ask(result):
            break  # the night's spending limit: the rest are read on a later night
        try:
            if one(bill, rows, model=model, result=result):
                break
        except client.FetchError as error:
            logger.warning("ai helper stage ministry: %s: %s", bill.uuid, type(error).__name__)
            result.failed += 1


def one(bill: Bill, rows: list[KodaProposal], *, model: Any, result: runner.Result) -> bool:
    """Read one bill's table and ask about koda's rows; ``True`` when the limit stopped it."""
    budget = client.Budget(limit=REQUESTS_PER_BILL)
    bill, detail = bills.read(bill.uuid, budget=budget)
    name = f"{bill.mark} {bill.type_code}".strip()
    if bill.initiated_on is None:
        result.notes.append(f"{name}: {NO_DATE}")
        _remember(bill)
        return False
    asked = before(rows, bill.initiated_on)
    if not asked:
        _remember(bill)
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
        _remember(bill)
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
    if done.stopped:
        return True
    _remember(bill)
    return False
