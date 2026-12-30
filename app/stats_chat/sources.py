"""Each sentence about content and the source it rests on (docs/adr/0260, 27.12.2026).

The model points at a tool call and gives the words it relies on. The application looks for
those words in what that call returned, and takes the title, the page, the date and the link
from there too: the model writes none of them. A sentence without a source that holds is
left out. What this proves is that the words stand in the source, not that the sentence reads
them right, which is why the card always shows them.

An old answer is read again under today's access (`Reader`): a sentence whose source was
deleted, closed or is no longer open to the person goes with it, because the sentence itself
would tell what the source said.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from typing import Any

from app.mcp_server import ids
from app.stats_chat import reading

PROPOSALS = "get_koda_proposals"
POSITIONS = "get_matter_positions"
CHANGES = "get_matter_draft_changes"
MAX_POINTS = 8
MAX_SOURCES = 3
POINT_CHARS = 700
#: Fewer characters or words than this could stand in any text and prove nothing.
QUOTE_MIN_CHARS, QUOTE_MIN_WORDS = 12, 2
QUOTE_MAX_CHARS = 400

UNKNOWN = "Ma ei tea. Juristidist ma selle kohta allikat ei leidnud."
GONE = "Selle lause allikas pole enam kättesaadav."
PROPOSALS_TITLE = "Koja ettepanekute tulemused"

SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "text": {"type": "string"},
            "sources": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"call": {"type": "integer"}, "quote": {"type": "string"}},
                    "required": ["call", "quote"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["text", "sources"],
        "additionalProperties": False,
    },
}

#: One character for one, so a place in the folded text is the same place in the original.
_SAME = str.maketrans(
    {
        **dict.fromkeys("„“”«»‟″", '"'),
        **dict.fromkeys("’‘‚`", "'"),
        **dict.fromkeys("–—−‑", "-"),
    }
)
_WORD = re.compile(r"\w{2,}")
#: Where one sentence ends and the next begins; not after «§ 7.» or «20.», before a small letter.
_BETWEEN = re.compile(r"(?<=[.!?])[\"»”]? (?=[\"«„“(]?[A-ZÕÄÖÜŠŽ0-9])")


def _flat(text: Any) -> str:
    return " ".join(str(text or "").replace("\u00ad", "").split())


def _found(quote: Any, text: Any, *, whole_sentence: bool = False) -> str:
    """The quoted words as the text itself writes them; "" when they are not in it.

    A file's text has a line break at every printed line, and the model often copies one line.
    With ``whole_sentence`` the words are widened to the sentence they stand in, from the same
    text, while that stays within `QUOTE_MAX_CHARS`; else «…» shows where they are cut.
    """
    wanted = _flat(quote).strip(" \"'«»„“”.…")
    if len(wanted) < QUOTE_MIN_CHARS or len(_WORD.findall(wanted)) < QUOTE_MIN_WORDS:
        return ""
    whole = _flat(text)
    at = whole.translate(_SAME).find(wanted.translate(_SAME))
    if at < 0:
        return ""
    words = whole[at : at + len(wanted)]
    if len(words) > QUOTE_MAX_CHARS:
        words = words[:QUOTE_MAX_CHARS].rsplit(" ", 1)[0] + "…"
    elif whole_sentence:
        end = at + len(words)
        end += len(whole[end:]) - len(whole[end:].lstrip(".!?"))
        first = max((gap.end() for gap in _BETWEEN.finditer(whole, 0, at + 1)), default=0)
        after = _BETWEEN.search(whole, max(end - 1, 0))
        last = after.start() if after else len(whole)
        if last - first <= QUOTE_MAX_CHARS:
            return whole[first:last]
        return ("…" if first < at else "") + whole[at:end] + ("…" if end < last else "")
    return words


# -- building the card -----------------------------------------------------------------------


def build(said: Any, runs: list[Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """The points that hold, their sources in the order they are named, and how many points
    were left out."""
    points: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    left_out = 0
    for item in (said if isinstance(said, list) else [])[:MAX_POINTS]:
        text = _flat(item.get("text"))[:POINT_CHARS] if isinstance(item, Mapping) else ""
        if not text:
            continue
        numbers: list[int] = []
        for pointer in (item.get("sources") or [])[:MAX_SOURCES]:
            source = _source(pointer, runs) if isinstance(pointer, Mapping) else None
            if source is None:
                continue
            if source not in sources:
                sources.append(source)
            number = sources.index(source) + 1
            if number not in numbers:
                numbers.append(number)
        if numbers:
            points.append({"text": text, "sources": numbers})
        else:
            left_out += 1
    return points, sources, left_out


def _source(pointer: Mapping[str, Any], runs: list[Any]) -> dict[str, Any] | None:
    call = pointer.get("call")
    if not isinstance(call, int) or isinstance(call, bool) or not 1 <= call <= len(runs):
        return None
    run = runs[call - 1]
    if run.outcome != "ok" or not isinstance(run.result, Mapping):
        return None
    if run.name == reading.FETCH:
        found = _fetched(pointer.get("quote"), run.result)
    elif run.name == PROPOSALS:
        found = _proposal(pointer.get("quote"), run.result)
    elif run.name in (POSITIONS, CHANGES):
        found = _reading(pointer.get("quote"), run.result, run.name)
    else:
        return None
    return None if found is None else {**found, "call": call}


def _fetched(quote: Any, result: Mapping[str, Any]) -> dict[str, Any] | None:
    words = _found(quote, result.get("text"))
    if not words:
        return None
    metadata = result.get("metadata") or {}
    matter = metadata.get("matter") or {}
    source = {
        "id": str(result.get("id") or "").partition("@")[0],
        "title": _own_title(str(result.get("title") or ""), str(matter.get("title") or "")),
        "matter": str(matter.get("title") or ""),
        "date": _day(metadata),
        "url": str(result.get("url") or ""),
        "quote": words,
        "basis": "ai" if metadata.get("summary_written_by_ai") else "",
    }
    if not metadata.get("version_id"):
        return source
    place, sent, sentence = _in_the_file(metadata["version_id"], words)
    if not metadata.get("survey_answers"):
        # In a file of answers the words around the quote can be a person's name.
        words = sentence
    source.update(
        id=str(metadata.get("document_id") or source["id"]),
        title=str(metadata.get("document_title") or source["title"]),
        version=str(metadata["version_id"]),
        place=place,
        date=sent,
        quote=words,
    )
    return source


def _own_title(title: str, matter: str) -> str:
    """«Arvamus: …» out of «2026_12 Teema — Arvamus: …»: the Teema has a line of its own."""
    _, found, rest = title.partition(matter) if matter else ("", "", "")
    return (rest.strip(" —") if found else "") or title


def _day(metadata: Mapping[str, Any]) -> str:
    for key in ("sent", "date"):
        value = metadata.get(key)
        if isinstance(value, Mapping) and value.get("date"):
            return str(value["date"])
    return ""


def _in_the_file(version_id: Any, words: str) -> tuple[str, str, str]:
    """The page of the exact version read, the day koda sent it as its opinion, and the words
    as the whole sentence.

    The sentence is taken from the page itself, never from the reader's answer: that has marks
    of its own between the pages, and those are not the letter's words.
    """
    from django.utils import timezone

    from app.documents.derivatives import DocumentTextFragment
    from app.documents.enums import DerivativeStatus
    from app.submissions.models import Submission

    place = ""
    pages = DocumentTextFragment.objects.filter(
        derivative__version_id=version_id, derivative__status=DerivativeStatus.ACTIVE
    ).order_by("ordinal")
    for label, text in pages.values_list("locator_label", "text").iterator():
        if _found(words, text) or words.rstrip("…") in _flat(text):
            place = str(label or "")
            words = _found(words, text, whole_sentence=True) or words
            if words[-1] not in '.!?…»”"' and _flat(text).endswith(words):
                words += "…"  # the sentence goes on to the next page
            break
    sent = (
        Submission.objects.filter(final_version_id=version_id, sent_at__isnull=False)
        .values_list("sent_at", flat=True)
        .first()
    )
    return place, timezone.localtime(sent).date().isoformat() if sent else "", words


def _proposal(quote: Any, result: Mapping[str, Any]) -> dict[str, Any] | None:
    for item in result.get("proposals") or []:
        opinion = item.get("opinion") or {}
        came = item.get("source") or {}
        common = {"id": str(opinion.get("id") or ""), "matter": item["matter"]["title"]}
        words = _found(quote, came.get("passage"), whole_sentence=True)
        if words:
            return {
                **common,
                "title": PROPOSALS_TITLE,
                "date": "",
                "url": str(opinion.get("url") or ""),  # Juristid's own page, never an outside one
                "quote": words,
                "basis": str(item.get("basis") or ""),
                "outcome": True,
            }
        words = _found(quote, item.get("koda_words"), whole_sentence=True)
        if words:
            return {
                **common,
                "title": str(opinion.get("title") or ""),
                "date": str(opinion.get("sent") or ""),
                "url": str(opinion.get("url") or ""),
                "quote": words,
                "basis": "",
            }
    return None


def _reading(quote: Any, result: Mapping[str, Any], name: str) -> dict[str, Any] | None:
    """An organisation's own words, or a draft's, from the Teema's «AI» tab. Never the AI's."""
    from app.ai_helpers.enums import Helper

    helper = Helper.POSITIONS if name == POSITIONS else Helper.BILL_CHANGES
    matter = result.get("matter") or {}
    for item in result.get("positions" if name == POSITIONS else "changes") or []:
        if name == POSITIONS:
            about, texts = item.get("organisation"), [item.get("organisation_words")]
        else:
            about = f"{item.get('draft') or ''} {item.get('provision') or ''}".strip()
            texts = [item.get("after"), item.get("before")]
        for text in texts:
            words = _found(quote, text, whole_sentence=True)
            if words:
                return {
                    "id": str(matter.get("id") or ""),
                    "title": f"{helper.label}: {about}" if about else str(helper.label),
                    "matter": str(matter.get("title") or ""),
                    "date": "",
                    "url": str(result.get("url") or ""),
                    "quote": words,
                    "basis": str(item.get("basis") or "ai"),
                    "helper": str(helper),
                }
    return None


# -- showing it again ------------------------------------------------------------------------


class Reader:
    """Which sources one person may still open, each asked once however many answers name it."""

    def __init__(self, user: Any) -> None:
        self.user = user
        self._open: dict[tuple[str, str, str], bool] = {}

    def may_open(self, source: Mapping[str, Any]) -> bool:
        key = (
            str(source.get("id")),
            str(source.get("version") or ""),
            str(source.get("quote")) if source.get("outcome") or source.get("helper") else "",
        )
        if key not in self._open:
            self._open[key] = self._asked(source)
        return self._open[key]

    def _asked(self, source: Mapping[str, Any]) -> bool:
        from app.core.authorization import without_restricted

        with without_restricted():
            if source.get("version"):
                return self._file(source)
            if not self._record(str(source.get("id"))):
                return False
            if source.get("helper"):
                return self._reading(source)
            return not source.get("outcome") or self._outcome(source)

    def _file(self, source: Mapping[str, Any]) -> bool:
        from app.documents.models import Document

        try:
            document = ids.parse_source_id(str(source.get("id")))
            version = uuid.UUID(str(source["version"]))
        except (ids.MalformedSourceId, ValueError):
            return False
        return Document.objects.visible_to(self.user).filter(
            pk=document.pk, matter__deleted_at__isnull=True, versions__pk=version
        ).exists() and not reading.closed_versions([version])

    def _record(self, source_id: str) -> bool:
        from app.mcp_server import readers

        try:
            readers.fetch_source(self.user, source_id)
        except readers.ReaderError:
            return False
        return True

    def _reading(self, source: Mapping[str, Any]) -> bool:
        """The Teema's «AI» tab still says it: not set aside, not replaced, the helper on."""
        from app.mcp_server import bill_readings

        return bill_readings.still_said(
            self.user, str(source["id"]), str(source["helper"]), str(source["quote"])
        )

    def _outcome(self, source: Mapping[str, Any]) -> bool:
        """The passage about a proposal still stands and its own document is open too."""
        from app.ai_helpers import results
        from app.ai_helpers.enums import ProposalStatus
        from app.ai_helpers.models import ProposalOutcome

        opinion = ids.parse_source_id(str(source["id"]))
        rows = [
            row
            for row in ProposalOutcome.objects.filter(proposal__submission_id=opinion.pk).exclude(
                status=ProposalStatus.DISMISSED
            )
            if str(source["quote"]).strip("…") in _flat(row.quote)
        ]
        return bool(results.readable(self.user, rows))


def shown(card: Mapping[str, Any], reader: Reader) -> dict[str, Any]:
    """The card as this person may see it now. One without sources is as it was stored."""
    out = dict(card or {})
    if "unread" in out:
        out["unread"] = reading.opinions_shown(reader.user, out["unread"])
    if not out.get("points"):
        return out
    sources = dict(enumerate(out.get("sources") or [], start=1))
    points, named = [], set()
    for point in out["points"]:
        numbers = point["sources"]
        if all(n in sources and reader.may_open(sources[n]) for n in numbers):
            points.append({"text": point["text"], "sources": numbers, "gone": False})
            named.update(numbers)
        else:
            points.append({"text": GONE, "sources": [], "gone": True})
    out["points"] = points
    out["sources"] = [{**sources[n], "number": n} for n in sorted(named)]
    out["answer"] = joined(points)
    # Numbers no source holds, without those of a sentence that is gone.
    out["gone"] = any(point["gone"] for point in points)
    return out


def paragraphs(card: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The points of a card from `shown` as the page sets them: sentences on from one another,
    what came of a proposal in a paragraph of its own, and one whose source is gone alone."""
    by_number = {row["number"]: row for row in card.get("sources") or []}
    out: list[dict[str, Any]] = []
    for point in card.get("points") or []:
        result = any(by_number[n].get("outcome") for n in point["sources"])
        kind = "gone" if point["gone"] else "result" if result else "said"
        if kind == "gone" or not out or out[-1]["kind"] != kind:
            out.append({"kind": kind, "points": []})
        out[-1]["points"].append(point)
    return out


def joined(points: list[dict[str, Any]]) -> str:
    """The points as one text: for Excel, and for the model when the person asks on."""
    return "\n\n".join(str(point["text"]) for point in points)
