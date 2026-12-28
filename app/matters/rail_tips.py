"""What one item of «Menetluse kulg» shows in its popover, and what it shows on the rail (UX-001).

The rail item itself is compact: its name, its date at the precision it was
recorded and its acts. Everything else — the description, the notes, whose fact
it is and where it is published — is in a small popover on the item, and an ⓘ
after the date says when there is such text (KO, 2026-12-28). This module reads
that off the `RailStep` the page already built (`legal_process.matter_rail`) and
the records it already carries: it reads nothing from the database, so the page
pays no query per item.

**One fact, one source.** A `Jõustumine` phase can carry several canonical
commencements — «põhiosa 1.1.2027», «osad sätted 1.7.2028» — each with its own
description, its own `ametlik allikas` and its own provenance. The popover keeps
them as separate facts, each ending in its own «Allikas», so a source is never
read as belonging to a neighbour's date.

**«Allikas» is what is stored, and nothing more** (coordinator decision N-A1):

- a record with an `http(s)` source address links to it, showing its host;
- a record that came from Lovable says «Lovable» — and that it is changed there;
- otherwise the colleague who recorded it, or «teadmata».

No address is ever made up, and a record with no address is plain text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

#: Said in the popover of a fact Lovable owns, before its «Allikas».
LOVABLE_OWNED_NOTE = (
    "Lovable'i kirje: muuda või kustuta see Lovable'is — öine sünkroonimine toob muudatuse siia."
)


@dataclass(frozen=True)
class TipSource:
    """«Allikas: …» — a label, and an address only where one is stored."""

    label: str
    url: str = ""
    host: str = ""


@dataclass(frozen=True)
class TipFact:
    """One fact in a popover: its date, its words, its notes, then its source."""

    date: str = ""
    description: str = ""
    notes: tuple[str, ...] = ()
    owned_by_lovable: bool = False
    source: TipSource | None = None
    #: QA-04: where a recorded commencement is corrected and cancelled — the
    #: existing `intelligence` editor, at the record's own precision. Empty for a
    #: record Lovable owns (corrected in Lovable) and for anything not a
    #: commencement record.
    edit_url: str = ""
    cancel_url: str = ""
    #: QA-04: this line is the roadmap's estimate, not a recorded commencement.
    is_estimate: bool = False


@dataclass(frozen=True)
class RailTip:
    """The dates under an item's name, and the popover behind them.

    ``lines`` are what the rail prints: the date, or for a phase carrying
    several facts each different date on its own line. What a date is about is
    never printed (KO, 2026-12-28); it is in ``facts``, the popover. An item
    whose popover would only repeat its own visible lines has no ``facts`` and
    so no popover.
    """

    lines: tuple[str, ...] = ()
    facts: tuple[TipFact, ...] = field(default=())

    @property
    def has_popover(self) -> bool:
        return bool(self.facts)

    @property
    def has_more_text(self) -> bool:
        """Whether the popover holds words the rail does not print: the ⓘ."""
        return any(
            fact.notes or (fact.description and fact.description not in self.lines)
            for fact in self.facts
        )


def _safe_url(value: Any) -> tuple[str, str]:
    """``(url, host)`` for a well-formed http(s) address, else ``("", "")``.

    Defensive by design (UX-001 refinement): a stored address is typed by a
    person and never validated again, so anything `urlsplit` or the host parser
    refuses (`http://[::1`, a bad port), anything with whitespace or control
    characters, and anything that is not http(s) becomes plain source text —
    the Teema page never breaks over a malformed `source_url`.
    """
    if not isinstance(value, str):
        return "", ""
    text = value.strip()
    if not text or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return "", ""
    try:
        parts = urlsplit(text)
        if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
            return "", ""
        host = parts.hostname or ""
        # Reading the port validates it; a malformed one raises ValueError.
        _ = parts.port
    except ValueError:
        return "", ""
    if not host:
        return "", ""
    return text, host.removeprefix("www.")


def _source(record: Any, lovable_ids: frozenset[str]) -> tuple[TipSource | None, bool]:
    """The record's own source, and whether Lovable owns it."""
    if record is None:
        return None, False
    owned = str(getattr(record, "pk", "")) in lovable_ids
    url, host = _safe_url(getattr(record, "source_url", ""))
    if owned:
        return TipSource(label="Lovable", url=url, host=host), True
    author = getattr(record, "created_by", None)
    name = getattr(author, "display_name", "") if author is not None else ""
    return TipSource(label=name or "teadmata", url=url, host=host), False


def _record_text(record: Any) -> tuple[str, tuple[str, ...]]:
    """A record's description and its notes, as stored."""
    description = (
        getattr(record, "description", "")
        or getattr(record, "detail", "")
        or getattr(record, "note", "")
    )
    note = getattr(record, "note", "")
    notes = (note,) if note and note != description else ()
    return description.strip(), tuple(text.strip() for text in notes if text.strip())


#: What the roadmap's own date reads as once a record dates the phase (QA-04).
ROADMAP_ESTIMATE_NOTE = (
    "Menetluse kulus märgitud eeldatav kuupäev — ei ole jõustumise kirje. "
    "Muudetakse või eemaldatakse menetluse kulu «Muuda» kaudu."
)


def _commencement_urls(record: Any, owned: bool) -> tuple[str, str]:
    """(edit, cancel) for a local, active `MatterEffectiveDate`; else empty."""
    from django.urls import reverse

    from app.intelligence.enums import FactStatus
    from app.intelligence.models import MatterEffectiveDate

    if owned or not isinstance(record, MatterEffectiveDate):
        return "", ""
    if record.status != FactStatus.ACTIVE:
        return "", ""
    kwargs = {"matter_id": record.matter_id, "pk": record.pk}
    return (
        reverse("intelligence:edit_effective_date", kwargs=kwargs),
        reverse("intelligence:cancel_effective_date", kwargs=kwargs),
    )


def _estimate_matches(estimate: tuple[str, Any, Any], records: tuple[Any, ...]) -> bool:
    """Whether some record states exactly the roadmap's date, at its precision.

    Compared as written (`format_at_precision`), so a period matches only the
    same period at the same precision. Overlap is not enough (QA-04 review,
    A2): «III kvartal 2027» on the roadmap and a recorded 1.8.2027 say
    different things — one is an expectation for a quarter, the other a day —
    and the estimate stays visible beside the record.
    """
    display = estimate[0]
    if not display:
        return True
    return any(
        record is not None and getattr(record, "display_date", None) == display
        for record in records
    )


def tip_for(step: Any, lovable_ids: frozenset[str] | None = None) -> RailTip:
    """What `step` prints under its name and holds in its popover."""
    owned_ids = frozenset(lovable_ids or ())

    # A phase carrying canonical facts: their dates on the rail, and one
    # popover fact each, with the record it came from.
    if step.notes:
        records = tuple(step.note_records) + (None,) * (len(step.notes) - len(step.note_records))
        facts = []
        fact_lines: list[str] = []
        for line, record in zip(step.notes, records, strict=False):
            if record is None:
                facts.append(TipFact(description=line))
                fact_lines.append(line)
                continue
            description, notes = _record_text(record)
            source, owned = _source(record, owned_ids)
            display = getattr(record, "display_date", "") or ""
            fact_lines.append(display if isinstance(display, str) and display else line)
            edit_url, cancel_url = _commencement_urls(record, owned)
            facts.append(
                TipFact(
                    date=display if isinstance(display, str) else "",
                    description=description or line,
                    notes=notes,
                    owned_by_lovable=owned,
                    source=source,
                    edit_url=edit_url,
                    cancel_url=cancel_url,
                )
            )
        estimate = getattr(step, "roadmap_estimate", None)
        if estimate is not None and not _estimate_matches(estimate, records):
            # Never concealed (QA-04, R10-04): the roadmap's date stays on the
            # rail, said to be an estimate, beside the record that dates the phase.
            fact_lines.append(f"eeldatav {estimate[0]}")
            facts.append(
                TipFact(date=estimate[0], description=ROADMAP_ESTIMATE_NOTE, is_estimate=True)
            )
        # Two facts on one day are one date on the rail and two in the popover.
        return RailTip(lines=tuple(dict.fromkeys(fact_lines)), facts=tuple(facts))

    record = step.record
    if record is not None:
        description, notes = _record_text(record)
        source, owned = _source(record, owned_ids)
        if step.is_event and getattr(record, "title", "") == description:
            description = ""
        lines = (step.display_date,) if step.display_date else ()
        fact = TipFact(
            date=step.display_date,
            description=description,
            notes=notes,
            owned_by_lovable=owned,
            source=source,
        )
        return RailTip(lines=lines, facts=(fact,))

    # No record: a phase dated on the roadmap, or a dated point such as
    # «Arvamuse tähtaeg» or «Lõpetatud» whose `detail` is its one sentence.
    lines = (step.display_date,) if step.display_date else ()
    detail_facts: tuple[TipFact, ...] = (
        (TipFact(date=step.display_date, description=step.detail),) if step.detail else ()
    )
    return RailTip(lines=lines, facts=detail_facts)


__all__ = [
    "LOVABLE_OWNED_NOTE",
    "ROADMAP_ESTIMATE_NOTE",
    "RailTip",
    "TipFact",
    "TipSource",
    "tip_for",
]
