"""What changed between two versions of a bill's text — established without a model (ADR 0227 §4).

Step 1 is **which documents to compare**: a bill's ``texts[]`` mixes the draft,
its explanatory memorandum, annexes, signed containers and the second reading's
list of amendments. `document_role` names each by its file name and title, and
only two documents of the role «eelnõu tekst» are ever compared.

Step 2 is a **structural comparison**: the text is cut into provisions
(«§ 3.», a numbered point «12)», a subsection «(2)») and the provisions are
matched by their label, so a renumbering is not reported as a rewrite of every
section after it when the wording moved unchanged. What a model may later do is
*explain* the changes found here; it never decides whether something changed.
Where the cutting is unreliable (no § found in either text) the comparison says so.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

ROLE_DRAFT = "eelnõu tekst"
ROLE_MEMO = "seletuskiri"
ROLE_AMENDMENTS = "muudatusettepanekute loetelu"
ROLE_ANNEX = "lisa"
ROLE_CONTAINER = "allkirjastatud konteiner"
ROLE_OTHER = "muu"

_SECTION = re.compile(r"(?m)^\s*(§\s*\d+[¹²³⁴⁵⁶⁷⁸⁹\d]*\.)")


def document_role(file_name: str, title: str = "") -> str:
    """What a bill text document is, from its name. Unknown is «muu», never «eelnõu tekst»."""
    name = f"{file_name} {title}".casefold()
    if name.endswith((".asice", ".bdoc", ".ddoc")) or ".asice" in name:
        return ROLE_CONTAINER
    if "mede_loetelu" in name or "muudatusettepanekute loetelu" in name:
        return ROLE_AMENDMENTS
    if "lisa" in name and ("sk_lisa" in name or "seletuskirja_lisa" in name or "lisa_" in name):
        return ROLE_ANNEX
    if "seletuskiri" in name or "_sk." in name or "_sk_" in name or name.endswith("sk.docx"):
        return ROLE_MEMO
    if "eelnõu" in name or "eelnou" in name or "seaduseelnõu" in name:
        return ROLE_DRAFT
    return ROLE_OTHER


@dataclass(frozen=True)
class Change:
    provision: str
    #: ``added``, ``removed``, ``changed`` or ``moved``.
    kind: str
    before: str
    after: str


@dataclass(frozen=True)
class Comparison:
    reliable: bool
    changes: tuple[Change, ...]
    note: str = ""


def _provisions(text: str) -> list[tuple[str, str]]:
    """``[(«§ 3.», body), …]`` in order; a text without any § is one unlabelled piece."""
    parts = _SECTION.split(text or "")
    if len(parts) < 3:
        return []
    found = []
    for index in range(1, len(parts) - 1, 2):
        label = " ".join(parts[index].split())
        found.append((label, " ".join(parts[index + 1].split())))
    return found


def compare(old: str, new: str) -> Comparison:
    before, after = _provisions(old), _provisions(new)
    if not before or not after:
        return Comparison(
            False, (), "Teksti ei õnnestunud sätete kaupa jaotada; võrdlus pole usaldusväärne."
        )
    pairs = _pairs(before, after)
    changes: list[Change] = []
    for index, (label, body) in enumerate(after):
        if index not in pairs:
            changes.append(Change(label, "added", "", body))
            continue
        was, earlier = before[pairs[index]]
        if _bare(earlier) != _bare(body):
            changes.append(Change(label, "changed", earlier, body))
        elif was != label:
            changes.append(Change(label, "moved", was, label))
    kept = set(pairs.values())
    for index, (label, body) in enumerate(before):
        if index not in kept:
            changes.append(Change(label, "removed", body, ""))
    return Comparison(True, tuple(changes))


#: Two provisions with this share of their words in common are one, reworded.
_ALIKE = 0.6
#: Words compared at most (about two seconds): past it the numbers alone pair what is
#: not word for word the same.
_MOST_WORK = 60_000_000


def _pairs(before: list[tuple[str, str]], after: list[tuple[str, str]]) -> dict[int, int]:
    """Which old provision each new one is (indexes): the same wording first, then a
    reworded one, then the same number. A new section shifts the numbers of all
    that follow it, so the number alone says it last."""
    pairs: dict[int, int] = {}
    old_left, new_left = list(range(len(before))), list(range(len(after)))

    def take(new: int, old: int) -> None:
        pairs[new] = old
        new_left.remove(new)
        old_left.remove(old)

    old_bare = [_bare(body) for _, body in before]
    new_bare = [_bare(body) for _, body in after]
    # The same number and the same wording, before the same wording elsewhere.
    for same_number in (True, False):
        for new in list(new_left):
            for old in old_left:
                if old_bare[old] == new_bare[new] and (
                    not same_number or before[old][0] == after[new][0]
                ):
                    take(new, old)
                    break
    old_words = {old: _word_set(before[old][1]) for old in old_left}
    new_words = {new: _word_set(after[new][1]) for new in new_left}
    likeness = []
    work = sum(map(len, old_words.values())) * len(new_left)
    for new in new_left if work <= _MOST_WORK else ():
        for old in old_left:
            one, other = old_words[old], new_words[new]
            total = len(one) + len(other)
            if not total or 2 * min(len(one), len(other)) < _ALIKE * total:
                continue
            share = 2 * len(one & other) / total
            if share >= _ALIKE:
                likeness.append((-share, before[old][0] != after[new][0], abs(new - old), new, old))
    for *_rank, new, old in sorted(likeness):
        if new in new_left and old in old_left:
            take(new, old)
    for new in list(new_left):
        same = next((old for old in old_left if before[old][0] == after[new][0]), None)
        if same is not None:
            take(new, same)
    return pairs


def _word_set(body: str) -> frozenset[tuple[str, int]]:
    """The words, a repeated one with its turn, so that two texts' common words count up."""
    seen: Counter[str] = Counter()
    words = []
    for word in body.casefold().split():
        words.append((word, seen[word]))
        seen[word] += 1
    return frozenset(words)


def _bare(body: str) -> str:
    """The wording without spaces and quotation marks: only formatting differs in them."""
    return re.sub(r"[\s„“”\"«»]", "", body)


#: More changed provisions than this are explained in parts of this size: one answer
#: for all of them is cut off at the model's output limit (Pakendiseadus, 17.12.2026).
PART_SIZE = 15
#: And more text than this (before and after, all changes together): Pakendiseadus had
#: 15 changes, but of 90 000 characters, and its one answer was still cut off.
PART_CHARS = 20_000

_ASK = (
    "The provisions below changed between the first and the second source "
    "(established by comparing the texts). Explain each one in Estonian: what "
    "changed in substance and why it may matter to businesses. Mark uncertainty.\n"
)


def _size(changes: Any) -> int:
    return sum(len(c.before) + len(c.after) for c in changes)


def _chunks(changes: list[Change]) -> list[list[Change]]:
    """Changes in order, at most `PART_SIZE` and `PART_CHARS` a part; a change larger
    than `PART_CHARS` is a part of its own."""
    found: list[list[Change]] = []
    for change in changes:
        last = found[-1] if found else None
        if (
            last is not None
            and len(last) < PART_SIZE
            and _size(last) + _size([change]) <= PART_CHARS
        ):
            last.append(change)
        else:
            found.append([change])
    return found


def _listed(changes: Any) -> str:
    return "\n".join(f"- {c.provision}: {c.kind}" for c in changes)


def explain(*, bill: Any, old: Any, new: Any, model: Any = None, authorised: bool = False) -> Any:
    """The deterministic comparison, with the model's explanations attached to it.

    The model is told which provisions changed and asked only to explain them; an
    explanation for a provision the comparison did not find is dropped, so the
    model cannot add a change (ADR 0227 §4). More than `PART_SIZE` changes are
    explained in parts (`_explain_in_parts`), each part cached on its own; so is
    more than `PART_CHARS` of changed text.
    """
    from app.riigikogu import analysis
    from app.riigikogu.enums import AnalysisType

    found = compare(old.text, new.text)
    if len(found.changes) > PART_SIZE or _size(found.changes) > PART_CHARS:
        row = _explain_in_parts(bill, old, new, found, model, authorised)
    else:
        row = analysis.run(
            AnalysisType.VERSION_CHANGES,
            [old, new],
            bill=bill,
            context=_ASK + _listed(found.changes),
            model=model,
            authorised=authorised,
        )
    if row.status == "DONE" and "reliable" not in row.result:
        notes = {
            c.get("provision"): c for c in row.result.get("changes", []) if isinstance(c, dict)
        }
        row.result = {
            "reliable": found.reliable,
            "note": found.note,
            "from_label": getattr(old, "label", ""),
            "to_label": getattr(new, "label", ""),
            "changes": [
                {
                    "provision": c.provision,
                    "kind": c.kind,
                    "before": c.before,
                    "after": c.after,
                    **_note_for(c.provision, notes),
                }
                for c in found.changes
            ],
            "dropped": [
                p for p in notes if not any(_explains(p, c.provision) for c in found.changes)
            ],
        }
        row.save(update_fields=["result", "updated_at"])
    return row


def _explains(note: Any, provision: str) -> bool:
    """Whether the model's label `note` is `provision` or one of its points: a long
    provision is often explained point by point («§ 1 p 65 (…)» for «§ 1.»)."""
    if not isinstance(note, str):
        return False
    if note == provision:
        return True
    head = provision.rstrip(".")
    return note == head or note.startswith((head + " ", head + ".", head + ","))


def _note_for(provision: str, notes: dict[Any, Any]) -> dict[str, Any]:
    """The explanation of `provision`: its own note, or its points' notes together,
    each led by the model's label for the point."""
    if provision in notes:
        found = [("", notes[provision])]
    else:
        found = [(str(label), n) for label, n in notes.items() if _explains(label, provision)]
    texts = []
    for label, note in found:
        text = str(note.get("explanation") or "").strip()
        if text:
            texts.append(f"{label}: {text}" if len(found) > 1 else text)
    relevance = (str(n.get("relevance") or "").strip() for _, n in found)
    return {
        "explanation": "\n\n".join(texts),
        "relevance": " ".join(dict.fromkeys(r for r in relevance if r)),
        "uncertain": any(bool(n.get("uncertain")) for _, n in found),
    }


def _explain_in_parts(
    bill: Any, old: Any, new: Any, found: Comparison, model: Any, authorised: bool
) -> Any:
    """One row for the whole pair, from one cached model answer per part (`_chunks`).

    A part's sources are only its provisions, before and after, so the model reads
    less and answers within its limit. A part row carries ``part`` in its result
    and no bill: it is never shown or taken for the pair's comparison. A failed
    part fails the pair; the next run asks again for that part only.
    """
    import hashlib

    from django.db import transaction

    from app.riigikogu import analysis
    from app.riigikogu.enums import AnalysisStatus, AnalysisType
    from app.riigikogu.models import Analysis

    def part_source(source: Any, index: int, text: str) -> Any:
        return analysis.Source(
            document=f"{source.document}@{index}",
            text=text,
            digest=hashlib.sha256(text.encode()).hexdigest(),
            label=getattr(source, "label", ""),
        )

    key = analysis.source_key(AnalysisType.VERSION_CHANGES, [old, new])
    with transaction.atomic():
        row, _ = Analysis.objects.get_or_create(
            analysis_type=AnalysisType.VERSION_CHANGES,
            source_key=key,
            schema_version=analysis.SCHEMA_VERSION,
            prompt_version=analysis.PROMPT_VERSION,
            defaults={
                "bill": bill,
                "sources": [{"document": s.document, "hash": s.digest} for s in (old, new)],
                "model": getattr(model, "name", ""),
                "mocked": isinstance(model, analysis.MockModel),
            },
        )
    if row.status == AnalysisStatus.DONE:
        return row  # done before: its parts are not asked again
    parts = []
    for index, chunk in enumerate(_chunks(list(found.changes))):
        before = "\n".join(f"{c.provision} {c.before}" for c in chunk if c.before)
        after = "\n".join(f"{c.provision} {c.after}" for c in chunk if c.after)
        parts.append(
            analysis.run(
                AnalysisType.VERSION_CHANGES,
                [part_source(old, index, before or "-"), part_source(new, index, after or "-")],
                bill=None,
                context=_ASK + _listed(chunk),
                model=model,
                extra={"part": index},
                authorised=authorised,
            )
        )
    row.input_tokens = sum(p.input_tokens for p in parts)
    row.output_tokens = sum(p.output_tokens for p in parts)
    row.attempts = max(p.attempts for p in parts)
    if analysis.done_meanwhile(row):
        return row
    failed = [i for i, p in enumerate(parts) if p.status != AnalysisStatus.DONE]
    if failed:
        row.status = AnalysisStatus.FAILED
        row.error = f"osad {', '.join(str(i + 1) for i in failed)} / {len(parts)}"[:300]
        row.save()
        return row
    if bill is not None:
        Analysis.objects.filter(
            bill=bill, analysis_type=AnalysisType.VERSION_CHANGES, status=AnalysisStatus.DONE
        ).exclude(pk=row.pk).update(status=AnalysisStatus.SUPERSEDED)
    row.result = {
        "changes": [c for p in parts for c in p.result.get("changes", []) if isinstance(c, dict)]
    }
    row.rejected = [r for p in parts for r in (p.rejected or [])]
    row.status = AnalysisStatus.DONE
    row.error = ""
    row.save()
    return row
