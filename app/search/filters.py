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

import datetime as dt
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from django.db.models import Q
from django.http import QueryDict
from django.utils import timezone

from app.matters.models import Matter
from app.matters.register_filters import (
    COMMENCEMENT_PARAM,
    FACT_ABSENT,
    FACT_PRESENT,
    OPINION_STATES,
    SENT_END_PARAM,
    SENT_START_PARAM,
    VICTORY_PARAM,
    apply_register_filters,
)
from app.search.models import SearchSourceKind
from app.workflow.enums import Track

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

#: «Muudetud»: when the result's Teema last changed (KO 17.12.2026).
CHANGED_CHOICES: tuple[tuple[str, str], ...] = (
    ("", "Kõik"),
    ("30p", "30 päeva"),
    ("aasta", "See aasta"),
    ("vahemik", "Vahemik"),
)

#: «Järjesta» (KO 17.12.2026); the keys are `app.search.services.ORDERINGS`'.
ORDER_CHOICES: tuple[tuple[str, str], ...] = (
    ("avatud", "Avatud ees, siis vastavus"),
    ("vastavus", "Vastavus"),
    ("pealkiri", "Pealkiri A–Ü"),
    ("muudetud", "Muudetud, uuem ees"),
    ("vastutaja", "Vastutaja"),
)
DEFAULT_ORDER = "avatud"

#: «Rühmita» (KO 17.12.2026): hits grouped under their Teema, or the flat list.
GROUP_CHOICES: tuple[tuple[str, str], ...] = (
    ("", "Teema järgi"),
    ("ei", "Ei"),
)

#: «Täpsem otsing» (KO 28.12.2026), as the parameters the Teemad list already
#: reads: field of :class:`SearchFilters`, the parameter, and the values it may
#: hold (``None``: a vocabulary key, which only the database knows). The
#: conditions themselves are the register's own (`apply_register_filters`), so
#: «Arvamus: Saadetud» is the same Teemad here and there.
ADVANCED_CHOICES: tuple[tuple[str, str, tuple[str, ...] | None], ...] = (
    ("opinion", "arvamus", OPINION_STATES),
    ("area", "valdkond", None),
    ("stage", "hetkeseis", None),
    ("track", "menetlusliik", tuple(Track.values)),
    ("victory", VICTORY_PARAM, (FACT_PRESENT, FACT_ABSENT)),
    ("commencement", COMMENCEMENT_PARAM, (FACT_PRESENT, FACT_ABSENT)),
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
    owner: uuid.UUID | None = None
    changed: str = ""
    changed_from: dt.date | None = None
    changed_to: dt.date | None = None
    order: str = DEFAULT_ORDER
    #: One Teema's hits only: «Näita kõiki N vastet selles teemas».
    matter: uuid.UUID | None = None
    flat: bool = False
    opinion: str = ""
    sent_from: dt.date | None = None
    sent_to: dt.date | None = None
    area: str = ""
    stage: str = ""
    track: str = ""
    victory: str = ""
    commencement: str = ""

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
        owner = _uuid(params.get("vastutaja"))
        changed = str(params.get("muudetud") or "")
        if changed not in {key for key, _ in CHANGED_CHOICES}:
            changed = ""
        changed_from = _date(params.get("alates")) if changed == "vahemik" else None
        changed_to = _date(params.get("kuni")) if changed == "vahemik" else None
        order = str(params.get("jarjesta") or "")
        if order not in {key for key, _ in ORDER_CHOICES}:
            order = DEFAULT_ORDER
        advanced: dict[str, str] = {}
        for field, name, allowed in ADVANCED_CHOICES:
            value = str(params.get(name) or "").strip()
            advanced[field] = value if allowed is None or value in allowed else ""
        return cls(
            kind=kind,
            state=state,
            year=year,
            mine=params.get("minu") == "1",
            owner=owner,
            changed=changed,
            changed_from=changed_from,
            changed_to=changed_to,
            order=order,
            matter=_uuid(params.get("teema")),
            flat=params.get("ruhmita") == "ei",
            sent_from=_date(params.get(SENT_START_PARAM)),
            sent_to=_date(params.get(SENT_END_PARAM)),
            **advanced,
        )

    @property
    def active(self) -> bool:
        return bool(
            self.kind
            or self.state
            or self.year is not None
            or self.mine
            or self.owner is not None
            or self.changed
            or self.matter is not None
            or self.advanced
        )

    @property
    def advanced(self) -> bool:
        """Whether anything inside «Täpsem otsing» narrows, so the page keeps it open."""
        return bool(self._advanced_params())

    def _advanced_params(self) -> dict[str, str]:
        found = {
            name: value for field, name, _ in ADVANCED_CHOICES if (value := getattr(self, field))
        }
        if self.sent_from is not None:
            found[SENT_START_PARAM] = self.sent_from.isoformat()
        if self.sent_to is not None:
            found[SENT_END_PARAM] = self.sent_to.isoformat()
        return found

    @property
    def grouped(self) -> bool:
        """Hits under their Teema: not on the Teemad table, one Teema, or «Rühmita: Ei»."""
        return self.kind != "teemad" and self.matter is None and not self.flat

    def source_kinds(self) -> tuple[str, ...] | None:
        return kinds_of(self.kind) if self.kind else None

    def narrowing(self, user: Any, *, facets: bool = False) -> Q | None:
        """The Teema-level conditions, on the result's own Teema.

        ``facets``: without the state and owner, for the counts beside them.
        """
        condition = Q()
        if not facets:
            if self.state == "avatud":
                condition &= Q(matter__is_open=True)
            elif self.state == "suletud":
                condition &= Q(matter__is_open=False)
            if self.owner is not None:
                condition &= Q(matter__owner_id=self.owner)
        today = timezone.localdate()
        if self.changed == "30p":
            condition &= Q(matter__updated_at__date__gte=today - dt.timedelta(days=30))
        elif self.changed == "aasta":
            condition &= Q(matter__updated_at__year=today.year)
        elif self.changed == "vahemik":
            if self.changed_from is not None:
                condition &= Q(matter__updated_at__date__gte=self.changed_from)
            if self.changed_to is not None:
                condition &= Q(matter__updated_at__date__lte=self.changed_to)
        if self.year is not None:
            condition &= Q(matter__reporting_year=self.year)
        if self.mine:
            condition &= Q(matter__owner_id=getattr(user, "pk", None))
        if self.matter is not None:
            condition &= Q(matter_id=self.matter)
        if advanced := self._advanced_params():
            asked = QueryDict(mutable=True)
            asked.update({**advanced, "olek": "koik"})
            teemad, _ = apply_register_filters(
                Matter.objects.all(), user, asked, keep_onenote_archive=True
            )
            condition &= Q(matter_id__in=teemad.order_by().values("pk"))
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
        if self.owner is not None:
            found["vastutaja"] = str(self.owner)
        if self.changed:
            found["muudetud"] = self.changed
        if self.changed_from is not None:
            found["alates"] = self.changed_from.isoformat()
        if self.changed_to is not None:
            found["kuni"] = self.changed_to.isoformat()
        if self.order != DEFAULT_ORDER:
            found["jarjesta"] = self.order
        if self.matter is not None:
            found["teema"] = str(self.matter)
        if self.flat:
            found["ruhmita"] = "ei"
        return found | self._advanced_params()

    def with_kind(self, kind: str) -> SearchFilters:
        return replace(self, kind=kind)

    def with_state(self, state: str) -> SearchFilters:
        return replace(self, state=state)

    def with_order(self, order: str) -> SearchFilters:
        return replace(self, order=order)

    def with_matter(self, matter: Any) -> SearchFilters:
        return replace(self, matter=matter)


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value or ""))
    except ValueError:
        return None


def _date(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value or ""))
    except ValueError:
        return None
