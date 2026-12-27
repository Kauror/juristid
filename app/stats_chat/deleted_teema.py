"""What stored questions still say about a Teema that was deleted for good (docs/adr/0165 §5).

An answer keeps the rows it was made from, with the Teema's title in them. They name the Teema
by its id, so what is about it is found by that: its rows leave the tables and the stored
results, and a sentence that rests on it loses its words. Where the model or the person wrote
the title out, «Kustutatud teema» stands instead.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from django.db.models import TextField
from django.db.models.functions import Cast

from app.matters.deletion import TOMBSTONE_TITLE
from app.matters.locks import lock_matters_in_order
from app.matters.models import Matter
from app.reporting import read_table
from app.stats_chat import reading
from app.stats_chat.models import NOTE_MAX, QUESTION_MAX, Question

#: A shorter title («Käibemaks») is an ordinary word in a sentence about something else.
NAME_MIN_WORDS = 2
#: What of an answer the model wrote itself.
WRITTEN = ("answer", "definition", "suggestion")
_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_GONE = object()


def on_matter_deleted_for_good(*, matter_id: Any, **_kwargs: Any) -> None:
    clear_text_about(matter_id)


def clear_text_about(matter_id: Any) -> int:
    """Inside the deleting transaction, once the Teema is marked deleted; how many questions."""
    about = Question.objects.annotate(said=Cast("steps", TextField())).filter(
        said__contains=str(matter_id)
    )
    ids = list(about.order_by("pk").values_list("pk", flat=True))
    for question in Question.objects.select_for_update().filter(pk__in=ids).order_by("pk"):
        clear(question, [matter_id])
        question.save(
            update_fields=["text", "steps", "card", "unverified", "feedback_note", "updated_at"]
        )
    return len(ids)


def clear_deleted(question: Question) -> None:
    """The same for an answer about to be stored: a Teema may have gone while it was made.

    The Teemad stay locked until it is stored, as a deletion locks its own first: either the
    deletion finds the answer, or the answer finds the Teema deleted.
    """
    named = {found for step in question.steps or [] for found in _named_in(step)}
    held = lock_matters_in_order(
        *Matter.all_objects.filter(pk__in=named).values_list("pk", flat=True)
    )
    clear(question, [pk for pk, matter in held.items() if matter.deleted_at])


def clear(question: Question, matter_ids: Iterable[Any]) -> None:
    """``question`` without what it says of these Teemad. Not saved."""
    for matter_id in matter_ids:
        gone = str(matter_id)
        steps, card = list(question.steps or []), dict(question.card or {})
        names = sorted(_names(steps, gone), key=len, reverse=True)
        about = [source is not None and _about(source, steps, gone) for source in _sources(card)]
        if card.get("tables"):
            card["tables"] = [_table(table, steps, gone, names) for table in card["tables"]]
        if card.get("points"):
            card["points"] = [
                {**point, "text": ""}
                if any(about[n - 1] for n in point["sources"] if 0 < n <= len(about))
                else {**point, "text": _without(point["text"], names)}
                for point in card["points"]
            ]
            card["answer"] = "\n\n".join(point["text"] for point in card["points"])
            card["sources"] = [
                {**source, "title": "", "matter": "", "url": "", "date": "", "quote": ""}
                if hit
                else source
                for source, hit in zip(_sources(card), about, strict=True)
            ]
        for key in WRITTEN:
            if card.get(key):
                card[key] = _without(card[key], names)
        question.card = card
        question.steps = [_step(step, gone, names) for step in steps]
        question.unverified = [_without(mark, names) for mark in question.unverified or []]
        question.text = _without(question.text, names)[:QUESTION_MAX]
        question.feedback_note = _without(question.feedback_note, names)[:NOTE_MAX]


def _sources(card: dict[str, Any]) -> list[Any]:
    return list(card.get("sources") or [])


def _about(source: dict[str, Any], steps: list[Any], gone: str) -> bool:
    if gone in str(source.get("id")) or gone in str(source.get("url")):
        return True
    call = source.get("call")
    if not isinstance(call, int) or not 1 <= call <= len(steps):
        return False
    # One fetch is one record; its result says which Teema it belongs to.
    step = steps[call - 1]
    return step.get("tool") == reading.FETCH and _pruned(step.get("result"), gone) is _GONE


def _table(table: dict[str, Any], steps: list[Any], gone: str, names: list[str]) -> dict[str, Any]:
    """The table without the rows copied from the Teema's own.

    Its rows are the records at its path, in their order, without those cleared before: a
    cleared record leaves an empty place in the stored list (`_pruned`), so the two stay in step.
    """
    rows = list(table.get("rows") or [])
    call = table.get("call")
    if isinstance(call, int) and 1 <= call <= len(steps):
        result, path = steps[call - 1].get("result"), str(table.get("path") or "")
        before = _records(result, path)
        after = _records(_pruned(result, gone), path)
        places = [place for place, record in enumerate(before) if record is not None]
        rows = [
            row
            for row, place in zip(rows, places, strict=False)
            if place < len(after) and after[place] is not None
        ]
    return {
        **table,
        "title": _without(table.get("title"), names),
        "headers": _renamed(table.get("headers"), names),
        "rows": _renamed(rows, names),
    }


def _records(result: Any, path: str) -> list[Any]:
    found = read_table.resolve(result, path)
    if isinstance(found, list):
        return found
    return [found] if isinstance(found, dict) else []


def _step(step: dict[str, Any], gone: str, names: list[str]) -> dict[str, Any]:
    result = _pruned(step.get("result"), gone)
    return {
        **step,
        "arguments": _renamed(step.get("arguments") or {}, names),
        # Another Teema's record may write the title out, and so may the search's own words.
        "result": None if result is _GONE else _renamed(result, names),
    }


def _renamed(node: Any, names: list[str]) -> Any:
    if isinstance(node, str):
        return _without(node, names)
    if isinstance(node, list):
        return [_renamed(one, names) for one in node]
    if isinstance(node, dict):
        return {key: _renamed(value, names) for key, value in node.items()}
    return node


def _pruned(node: Any, gone: str) -> Any:
    """``node`` without the records about the Teema; `_GONE` when it is one itself.

    A record is about the Teema when a value of its own names the id, or the Teema or the
    metadata it carries does. In a list its place stays, empty, so a table's path and row
    numbers still point at the same records.
    """
    if isinstance(node, str):
        return _GONE if gone in node else node
    if isinstance(node, list):
        return [None if (kept := _pruned(one, gone)) is _GONE else kept for one in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for key, value in node.items():
        kept = _pruned(value, gone)
        if kept is _GONE and (isinstance(value, str) or key in ("matter", "metadata")):
            return _GONE
        out[key] = None if kept is _GONE else kept
    return out


def _named_in(node: Any) -> set[str]:
    if isinstance(node, str):
        return set(_ID.findall(node))
    children: Any = node.values() if isinstance(node, dict) else node
    if not isinstance(node, dict | list):
        return set()
    return {found for child in children for found in _named_in(child)}


def _names(node: Any, gone: str) -> set[str]:
    """The Teema's title as the results gave it, when it is long enough to be only a title."""
    if isinstance(node, list):
        return {name for one in node for name in _names(one, gone)}
    if not isinstance(node, dict):
        return set()
    found = {name for one in node.values() for name in _names(one, gone)}
    title = " ".join(str(node.get("title") or "").split())
    if node.get("id") == f"matter:{gone}" and len(title.split()) >= NAME_MIN_WORDS:
        found.add(title)
    return found


def _without(text: Any, names: list[str]) -> str:
    said = str(text or "")
    for name in names:
        said = said.replace(name, TOMBSTONE_TITLE)
    return said
