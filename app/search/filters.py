"""The search page's narrowing: what kind of record, and which Teemad.

Read from the query string, and nothing else: a filter is a further condition
on the reader's authorized results (`search_documents` applies both before
anything is ranked, counted or sliced), so a malformed value can only ever
narrow less, never show more. Anything unrecognised reads as "no filter".

The kinds are grouped the way a lawyer names them rather than the way the
projection stores them. «Märkmed ja muu» is every kind the other groups do not
name, so a kind added to the projection later is still findable under one of
the chips instead of falling between them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from django.db.models import Q

from app.search.models import SearchSourceKind

#: (parameter value, chip label, the kinds it shows). ``None`` is "the rest".
KIND_GROUPS: tuple[tuple[str, str, tuple[str, ...] | None], ...] = (
    ("teemad", "Teemad", (SearchSourceKind.MATTER.value,)),
    (
        "arvamused",
        "Arvamused",
        (SearchSourceKind.SUBMISSION.value, SearchSourceKind.EXTERNAL_POSITION.value),
    ),
    (
        "dokumendid",
        "Dokumendid",
        (SearchSourceKind.DOCUMENT_FRAGMENT.value, SearchSourceKind.DOCUMENT.value),
    ),
    ("onenote", "OneNote", (SearchSourceKind.LEGACY_SOURCE_PAGE.value,)),
    ("muu", "Märkmed ja muu", None),
)

STATE_CHOICES: tuple[tuple[str, str], ...] = (
    ("", "Kõik teemad"),
    ("avatud", "Avatud"),
    ("suletud", "Suletud"),
)

_EARLIEST_YEAR = 1990
_LATEST_YEAR = 2100


def _named_kinds() -> set[str]:
    return {kind for _, _, kinds in KIND_GROUPS if kinds for kind in kinds}


def kinds_of(group: str) -> tuple[str, ...] | None:
    """The source kinds a chip shows, or ``None`` for no narrowing."""
    for key, _, kinds in KIND_GROUPS:
        if key == group:
            if kinds is not None:
                return kinds
            named = _named_kinds()
            return tuple(kind for kind in SearchSourceKind.values if kind not in named)
    return None


@dataclass(frozen=True)
class SearchFilters:
    kind: str = ""
    state: str = ""
    year: int | None = None
    mine: bool = False

    @classmethod
    def from_query(cls, params: Mapping[str, Any]) -> SearchFilters:
        kind = str(params.get("liik") or "")
        if kind not in {key for key, _, _ in KIND_GROUPS}:
            kind = ""
        state = str(params.get("olek") or "")
        if state not in {key for key, _ in STATE_CHOICES}:
            state = ""
        year: int | None
        try:
            year = int(str(params.get("aasta") or ""))
        except ValueError:
            year = None
        if year is not None and not _EARLIEST_YEAR <= year <= _LATEST_YEAR:
            year = None
        return cls(kind=kind, state=state, year=year, mine=params.get("minu") == "1")

    @property
    def active(self) -> bool:
        return bool(self.kind or self.state or self.year is not None or self.mine)

    def source_kinds(self) -> tuple[str, ...] | None:
        return kinds_of(self.kind) if self.kind else None

    def narrowing(self, user: Any) -> Q | None:
        """The Teema-level conditions, on the result's own Teema."""
        condition = Q()
        if self.state == "avatud":
            condition &= Q(matter__is_open=True)
        elif self.state == "suletud":
            condition &= Q(matter__is_open=False)
        if self.year is not None:
            condition &= Q(matter__reporting_year=self.year)
        if self.mine:
            condition &= Q(matter__owner_id=getattr(user, "pk", None))
        return condition if condition.children else None

    def params(self) -> dict[str, str]:
        """The filters as query-string parameters, the empty ones left out."""
        found: dict[str, str] = {}
        if self.kind:
            found["liik"] = self.kind
        if self.state:
            found["olek"] = self.state
        if self.year is not None:
            found["aasta"] = str(self.year)
        if self.mine:
            found["minu"] = "1"
        return found

    def with_kind(self, kind: str) -> SearchFilters:
        return replace(self, kind=kind)
