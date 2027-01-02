"""What Haldus → «Ootab otsust» lists: prepared suggestions waiting for a person (ADR 0283).

One `Kind` per sort of suggestion. A kind reads its own waiting and decided rows (always
through `visible_to`), draws each as the same `Row`, and hands every decision to the service
the Teema's own page uses. Nothing is written here.

`Row.token` is what the person was shown. An answer carries it back, so a suggestion
somebody answered or reworded in between is refused, never overwritten (`decide`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from django.db import transaction
from django.db.models import Exists, OuterRef, Prefetch, Q, QuerySet
from django.http import HttpRequest
from django.urls import reverse
from django.utils import timezone

from app.ai_helpers import (
    ledger,
    news_match,
    outcomes_teema,
    suggestions,
    survey_match,
    switches,
    valdkond,
)
from app.ai_helpers.enums import (
    VERDICT_ORDER,
    Helper,
    ProposalAction,
    ProposalStage,
    ProposalStatus,
    SuggestionAction,
    SuggestionKind,
    Verdict,
)
from app.ai_helpers.models import (
    KodaProposal,
    NewsMatch,
    ProposalChange,
    SuggestionChange,
    SurveyMatch,
    UnsureMark,
    ValdkondProposal,
)
from app.core.errors import DomainError
from app.core.request_params import uuid_or_none
from app.core.web_addresses import display_host
from app.matters.enums import WebsiteOverviewKind
from app.matters.locks import lock_matter_for_write
from app.matters.models import Matter, MatterEngagement
from app.organisations.models import Organisation
from app.reporting import classification
from app.reporting.models import ClassificationSuggestion
from app.search.services import search_matters
from app.taxonomy.models import PolicyArea
from app.taxonomy.vocabulary import selectable_policy_areas
from app.workflow.enums import Track

UNSURE = "pole-kindel"
UNDO = "tagasi"
SAVE = "salvesta"
YES = "jah"
NO = "ei"
UNSURE_LABEL = "Pole kindel"

CHANGED = "Ettepanek on vahepeal muutunud."
ANSWERED = "Sellele ettepanekule on juba vastatud."
ONE_BY_ONE = "Sellele ettepanekule tuleb vastata eraldi."
UNKNOWN = "Tundmatu otsus."
NOT_LISTED = "Vali teema nimekirjast."
PICK_ONE = "Vali valdkond."
PICK_SENDER = "Vali saatja."

#: «Olek»: which rows the list shows.
OPEN, PARKED, DONE = "ootab", "pole-kindel", "otsustatud"


@dataclass
class Place:
    """One passage a suggestion rests on."""

    key: str
    label: str
    url: str
    runs: list[tuple[str, bool]]
    explanation: str = ""
    edited: bool = False
    chosen: bool = False
    #: Where the passage itself leads, when it is a Teema's name.
    text_url: str = ""


@dataclass
class Row:
    kind: str
    pk: Any
    token: str
    group: tuple[str, ...]
    group_title: str
    group_url: str
    group_meta: str
    title: str
    title_url: str = ""
    meta: str = ""
    #: The suggested values, shown on the row once a person changed them.
    values: str = ""
    note: str = ""
    explanation: str = ""
    explanation_edited: bool = False
    places: list[Place] = field(default_factory=list)
    suggest: str = ""
    flagged: bool = False
    second: str = ""
    changed: bool = False
    #: The answer given, in words; empty while the suggestion waits.
    answer: str = ""
    unsure: bool = False
    who: str = ""
    when: dt.datetime | None = None
    undoable: bool = True
    may_confirm: bool = True

    @property
    def several(self) -> bool:
        return len(self.places) > 1

    @property
    def tickable(self) -> bool:
        """May be answered together with others: one clear suggestion, nothing to look into."""
        return bool(
            self.may_confirm
            and self.suggest
            and not self.answer
            and not self.unsure
            and not self.flagged
            and not self.several
        )


def _token(*shown: Any) -> str:
    packed = json.dumps(shown, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(packed.encode()).hexdigest()[:20]


def _named(matter: Matter) -> str:
    return f"{matter.display_reference} {matter.title}".strip()


def _teema(matter: Matter) -> str:
    return reverse("matters:matter_detail", kwargs={"pk": matter.pk})


def _joined(*parts: Any) -> str:
    return " · ".join(str(part) for part in parts if part)


def _name(user: Any) -> str:
    return user.display_name if user is not None else ""


def _day(value: dt.date | None) -> str:
    return f"{value.day}.{value.month}.{value.year}" if value else ""


def _days(first: dt.date | None, last: dt.date | None) -> str:
    """«3.–17.2.2026», «28.1.–5.2.2026»: no more of the first day than it needs."""
    if first is None or last is None or first == last:
        return _day(first or last)
    if first.year != last.year:
        return f"{_day(first)}–{_day(last)}"
    if first.month != last.month:
        return f"{first.day}.{first.month}.–{_day(last)}"
    return f"{first.day}.–{_day(last)}"


class Kind:
    """One sort of suggestion. ``key`` is its word in the address."""

    key: str
    label: str
    stored: SuggestionKind
    helper: Helper | None = None
    ask = "Kas sobib?"
    answers: tuple[tuple[str, str], ...] = ((YES, "Jah"), (NO, "Ei"))
    #: Whether a row with several places takes any number of them, or one.
    many = False
    #: Whether the suggested answer itself differs from row to row («AI pakub»).
    varied = False
    #: Rows on a page, and so the most «Kinnita valitud» takes at once.
    page_size = 25
    year_field = "matter__reporting_year"
    owner_field = "matter__owner"
    order: tuple[Any, ...] = ()
    decided_order: tuple[str, ...] = ("-decided_at", "pk")

    def on(self) -> bool:
        return self.helper is None or switches.is_on(self.helper)

    def visible(self, user: Any) -> QuerySet[Any]:
        raise NotImplementedError

    def waiting(self, user: Any) -> QuerySet[Any]:
        """Everything undecided, the rows somebody was unsure about included."""
        raise NotImplementedError

    def decided(self, user: Any) -> QuerySet[Any]:
        return self.visible(user).filter(
            status__in=[ProposalStatus.ACCEPTED, ProposalStatus.DISMISSED],
            decided_by__isnull=False,
        )

    def _unsure(self) -> Exists:
        return Exists(UnsureMark.objects.filter(kind=self.stored, item=OuterRef("pk")))

    def listed(self, user: Any, state: str) -> QuerySet[Any]:
        if state == DONE:
            return self.decided(user).order_by(*self.decided_order)
        rows = self.waiting(user).filter(self._unsure() if state == PARKED else ~self._unsure())
        return rows.order_by(*self.order)

    def suggesting(self, rows: QuerySet[Any], wanted: str) -> QuerySet[Any]:
        return rows

    def of_owner(self, rows: QuerySet[Any], owner: Any) -> QuerySet[Any]:
        return rows.filter(**{self.owner_field: owner})

    def rows(self, user: Any, items: list[Any]) -> list[Row]:
        """``items`` drawn, with who was unsure about which."""
        marks = {
            mark.item: mark
            for mark in UnsureMark.objects.filter(
                kind=self.stored, item__in=[item.pk for item in items]
            ).select_related("marked_by")
        }
        drawn = self._draw(user, items)
        for row in drawn:
            mark = marks.get(row.pk)
            if mark is not None and not row.answer:
                row.unsure = True
                row.who = _name(mark.marked_by)
                row.when = mark.created_at
        return drawn

    def _draw(self, user: Any, items: list[Any]) -> list[Row]:
        raise NotImplementedError

    def _history(self, items: list[Any]) -> tuple[set[Any], set[Any]]:
        """Which of ``items`` a person changed, and which have a recorded acceptance."""
        found = SuggestionChange.objects.filter(
            kind=self.stored,
            item__in=[item.pk for item in items],
            action__in=[SuggestionAction.EDIT, SuggestionAction.ACCEPT],
        ).values_list("item", "action")
        changed = {item for item, action in found if action == SuggestionAction.EDIT}
        accepted = {item for item, action in found if action == SuggestionAction.ACCEPT}
        return changed, accepted

    def _decision(self, item: Any) -> tuple[str, Any, dt.datetime | None]:
        """What was answered, by whom and when, where this kind keeps it."""
        return item.status, item.decided_by, item.decided_at

    def _said(self, item: Any, accepted: set[Any]) -> dict[str, Any]:
        status, by, at = self._decision(item)
        if status not in (ProposalStatus.ACCEPTED, ProposalStatus.DISMISSED):
            return {}
        yes = status == ProposalStatus.ACCEPTED
        return {
            "answer": "Jah" if yes else "Ei",
            "who": _name(by),
            "when": at,
            # An acceptance from before the history was kept does not say what it wrote.
            "undoable": not yes or item.pk in accepted,
        }

    def find(self, user: Any, pk: Any) -> Row | None:
        """The row as it is now; None when it no longer waits and nobody answered it."""
        for rows in (self.waiting(user), self.decided(user)):
            item = rows.filter(pk=pk).first()
            if item is not None:
                return self.rows(user, [item])[0]
        return None

    def exists(self, user: Any, pk: Any) -> bool:
        return bool(self.visible(user).filter(pk=pk).exists())

    def lock(self, pk: Any) -> None:
        raise NotImplementedError

    def item(self, user: Any, pk: Any) -> Any:
        return self.visible(user).get(pk=pk)

    def answer(self, user: Any, item: Any, row: Row, value: str, post: Any) -> None:
        raise NotImplementedError

    def undo(self, user: Any, item: Any) -> None:
        raise NotImplementedError

    def save(self, user: Any, item: Any, row: Row, post: Any) -> None:
        raise NotImplementedError

    def form(self, user: Any, item: Any, row: Row) -> dict[str, Any]:
        """What «Muuda» offers."""
        raise NotImplementedError

    def typed(self, form: dict[str, Any], post: Any) -> dict[str, Any]:
        """``form`` holding what the person sent, for a «Salvesta» that was refused."""
        out = dict(form)
        if form.get("areas"):
            out["areas"] = _area_choices(_picked(post))
        for key, name in (
            ("tracks", "menetlusliik"),
            ("senders", "saatja"),
            ("rounds", "kaasamine"),
        ):
            if form.get(key):
                said = str(post.get(name, "") or "")
                out[key] = [(value, label, value == said) for value, label, _on in form[key]]
        return out


class Outcomes(Kind):
    key = "tulemus"
    label = "Koja ettepanekud"
    stored = SuggestionKind.OUTCOME
    helper = Helper.OUTCOMES
    ask = "Kas arvestati?"
    answers = tuple((str(v), str(v.label)) for v in VERDICT_ORDER)
    varied = True
    year_field = "submission__sent_at__year"
    order = ("-submission__sent_at", "submission_id", "position", "pk")
    decided_order = ("-marked_at", "pk")

    def visible(self, user: Any) -> QuerySet[Any]:
        return outcomes_teema.proposals_everywhere(user)

    def waiting(self, user: Any) -> QuerySet[Any]:
        return outcomes_teema.waiting_everywhere(user).select_related("matter__owner", "submission")

    def decided(self, user: Any) -> QuerySet[Any]:
        return (
            self.visible(user)
            .exclude(verdict="")
            .select_related("matter__owner", "submission", "marked_by")
        )

    def suggesting(self, rows: QuerySet[Any], wanted: str) -> QuerySet[Any]:
        says = {
            str(Verdict.YES): Q(says_yes=True, says_partly=False, says_no=False),
            str(Verdict.PARTLY): Q(says_yes=False, says_partly=True, says_no=False),
            str(Verdict.NO): Q(says_yes=False, says_partly=False, says_no=True),
        }
        if wanted in says:
            return rows.filter(says[wanted])
        clear = Q()
        for one in says.values():
            clear |= one
        return rows.exclude(clear)

    def _draw(self, user: Any, items: list[Any]) -> list[Row]:
        places = outcomes_teema.places_of(user, items)
        edited = set(
            ProposalChange.objects.filter(
                proposal__in=items, action=ProposalAction.EDIT
            ).values_list("proposal_id", flat=True)
        )
        return [self._row(item, places[item.pk], item.pk in edited) for item in items]

    def _row(self, item: KodaProposal, found: list[Any], edited: bool) -> Row:
        shown = outcomes_teema.passages(found)
        single = shown[0] if len(shown) == 1 else None
        opinion = item.submission
        sent = _day(timezone.localdate(opinion.sent_at)) if opinion.sent_at else ""
        return Row(
            kind=self.key,
            pk=item.pk,
            token=_token(
                item.text,
                item.note,
                item.verdict,
                item.marked_at,
                item.look_again,
                item.second_reading,
                item.chosen_outcome_id,
                [(r.pk, r.outcome, r.quote, r.explanation) for r in found],
            ),
            group=(str(item.matter_id), str(item.submission_id)),
            group_title=_named(item.matter),
            group_url=_teema(item.matter),
            group_meta=_joined(f"Arvamus {sent}".strip(), _name(item.matter.owner)),
            title=item.text,
            meta=item.provision,
            note=item.note,
            explanation=single.explanation if single else "",
            explanation_edited=bool(single and single.explanation_edited),
            places=[
                Place(
                    key=str(place.pk),
                    label=place.stage_label or ProposalStage(place.stage).label,
                    url=place.source_url,
                    runs=outcomes_teema.runs_of(place, item.quote),
                    explanation="" if single else place.explanation,
                    edited=place.explanation_edited,
                    chosen=place.pk == item.chosen_outcome_id,
                )
                for place in shown
            ],
            suggest=outcomes_teema.offered(found),
            flagged=item.look_again,
            second=item.get_second_reading_display() if item.second_reading else "",
            changed=edited,
            answer=item.get_verdict_display() if item.verdict else "",
            who=_name(item.marked_by) if item.verdict else "",
            when=item.marked_at if item.verdict else None,
        )

    def lock(self, pk: Any) -> None:
        KodaProposal.objects.select_for_update().filter(pk=pk).first()

    def answer(self, user: Any, item: Any, row: Row, value: str, post: Any) -> None:
        source = None
        wanted = str(post.get("allikas", "") or "")
        if wanted:
            found = outcomes_teema.places_of(user, [item])[item.pk]
            source = next((place for place in found if str(place.pk) == wanted), None)
            if source is None:
                raise DomainError(CHANGED)
        outcomes_teema.answer(user, item.matter, item, verdict=value, note=item.note, source=source)

    def undo(self, user: Any, item: Any) -> None:
        ledger.unmark(item, actor=user)

    def save(self, user: Any, item: Any, row: Row, post: Any) -> None:
        text = " ".join(str(post.get("tekst", "")).split())
        if text != " ".join(item.text.split()):  # an older wording may be longer than allowed now
            ledger.edit(item, actor=user, text=text)
        ledger.edit_note(item, actor=user, note=str(post.get("markus", "")))
        for place in outcomes_teema.passages(outcomes_teema.places_of(user, [item])[item.pk]):
            why = post.get(f"selgitus-{place.pk}")
            if why is not None:
                ledger.edit_explanation(place, actor=user, proposal=item, text=str(why))

    def form(self, user: Any, item: Any, row: Row) -> dict[str, Any]:
        found = outcomes_teema.passages(outcomes_teema.places_of(user, [item])[item.pk])
        return {
            "text": item.text,
            "text_max": ledger.LINE_MAX,
            "note": item.note,
            "note_max": ledger.NOTE_MAX,
            "explanation_max": ledger.EXPLANATION_MAX,
            "explanations": [
                {
                    "key": str(place.pk),
                    "text": place.explanation,
                    "stage": (place.stage_label or ProposalStage(place.stage).label)
                    if len(found) > 1
                    else "",
                }
                for place in found
            ],
        }

    def typed(self, form: dict[str, Any], post: Any) -> dict[str, Any]:
        return {
            **form,
            "text": str(post.get("tekst", "")),
            "note": str(post.get("markus", "")),
            "explanations": [
                {**why, "text": str(post.get(f"selgitus-{why['key']}", why["text"]))}
                for why in form["explanations"]
            ],
        }


def _area_names() -> dict[str, str]:
    """Every Valdkond's name, the retired ones included: a proposal may still name one."""
    return dict(PolicyArea.objects.values_list("key", "name_et"))


def _offered(keys: list[str]) -> bool:
    return bool({area.key for area in selectable_policy_areas()} & set(keys))


def _summary(matter: Matter) -> list[Place]:
    """What the Teema says of itself, for a suggestion made from its own fields."""
    label = "Lühikokkuvõte" if matter.brief_summary else "Teema"
    return [Place("", label, "", [(matter.brief_summary or matter.title, False)])]


class Areas(Kind):
    """Valdkond, and nothing else: each Teema once, whoever suggested it (ADR 0283 §14)."""

    key = "valdkond"
    label = "Valdkond"
    stored = SuggestionKind.SENDER
    #: A list to be worked through quickly: a whole Valdkond is ticked at a time.
    page_size = 100
    # A Teema with two differing suggestions is answered alone, after the ones to tick.
    order = ("other_area_keys", "policy_area_keys", "-matter__reporting_year", "pk")

    #: The two suggestions of one row, as the radio buttons name them.
    TITLE, HELPER = "pealkiri", "ai"

    def visible(self, user: Any) -> QuerySet[Any]:
        return ClassificationSuggestion.objects.filter(
            matter__in=Matter.objects.visible_to(user).without_onenote_archive()
        ).select_related("matter__owner", "decided_by")

    def waiting(self, user: Any) -> QuerySet[Any]:
        return classification.waiting(self.visible(user)).exclude(policy_area_keys=[])

    def _draw(self, user: Any, items: list[Any]) -> list[Row]:
        names = _area_names()
        changed, accepted = self._history(items)
        drawn = []
        for item in items:
            own = _areas_said(names, item.policy_area_keys)
            other = _areas_said(names, item.other_area_keys)
            places = _summary(item.matter)
            if other:
                places = [
                    Place(self.TITLE, "Pealkirja järgi", "", [(own, False)]),
                    Place(self.HELPER, "AI abiline", "", [(other, False)], item.ai_reason),
                ]
            drawn.append(
                Row(
                    kind=self.key,
                    pk=item.pk,
                    token=_token(
                        item.policy_area_keys, item.other_area_keys, item.status, item.decided_at
                    ),
                    group=(",".join(item.policy_area_keys), ",".join(item.other_area_keys)),
                    group_title=" / ".join(filter(None, (own, other))) or "—",
                    group_url="",
                    group_meta="",
                    title=_named(item.matter),
                    title_url=_teema(item.matter),
                    meta=_joined(_name(item.matter.owner), item.matter.reporting_year),
                    values=own,
                    explanation="" if other else item.ai_reason,
                    places=places,
                    suggest="" if other else YES,
                    changed=item.pk in changed,
                    may_confirm=_offered(item.policy_area_keys),
                    **self._said(item, accepted),
                )
            )
        return drawn

    def lock(self, pk: Any) -> None:
        # The Teema first, as `classification.accept` takes them (`app/matters/locks.py`).
        found = ClassificationSuggestion.objects.filter(pk=pk).values_list("matter_id").first()
        if found is not None:
            lock_matter_for_write(found[0])
        ClassificationSuggestion.objects.select_for_update().filter(pk=pk).first()

    def answer(self, user: Any, item: Any, row: Row, value: str, post: Any) -> None:
        if value != YES:
            classification.dismiss(item, actor=user)
            return
        keys = item.policy_area_keys
        if row.several:
            wanted = str(post.get("allikas", "") or "")
            if wanted not in (self.TITLE, self.HELPER):
                raise DomainError(PICK_ONE)
            keys = item.other_area_keys if wanted == self.HELPER else keys
        # The sender is no part of this question, so it is not written unseen.
        classification.accept(item, actor=user, areas=_areas_of(keys), sender=None)

    def undo(self, user: Any, item: Any) -> None:
        classification.take_back(item, actor=user)

    def save(self, user: Any, item: Any, row: Row, post: Any) -> None:
        areas = _areas_of(_picked(post))
        if not areas:
            raise DomainError(PICK_ONE)
        classification.edit(item, actor=user, areas=areas, sender=item.sender)

    def form(self, user: Any, item: Any, row: Row) -> dict[str, Any]:
        return {"areas": _area_choices(item.policy_area_keys)}


def _areas_said(names: dict[str, str], keys: list[str]) -> str:
    return ", ".join(names.get(key, key) for key in keys)


def _areas_of(keys: list[str]) -> list[PolicyArea]:
    by_key = {area.key: area for area in classification.offered_areas()}
    return [by_key[key] for key in dict.fromkeys(keys) if key in by_key]


def _picked(post: Any) -> list[str]:
    return [str(key) for key in post.getlist("valdkond") if key]


def _area_choices(keys: list[str]) -> dict[str, Any]:
    offered = list(selectable_policy_areas())
    by_key = {area.key: area for area in offered}
    return {
        "chosen": [by_key[key] for key in keys if key in by_key],
        "offered": [area for area in offered if area.key not in keys],
    }


class Tracks(Kind):
    """The AI helper's Menetlusliik, and nothing else (ADR 0283 §15)."""

    key = "menetlusliik"
    label = "Menetlusliik"
    stored = SuggestionKind.VALDKOND
    helper = Helper.VALDKOND
    order: tuple[Any, ...] = ("track", "-matter__reporting_year", "pk")

    def visible(self, user: Any) -> QuerySet[Any]:
        return ValdkondProposal.objects.filter(
            matter__in=Matter.objects.visible_to(user).without_onenote_archive()
        ).select_related("matter__owner", "sender", "decided_by", "sender_decided_by")

    def waiting(self, user: Any) -> QuerySet[Any]:
        return valdkond.waiting_track(self.visible(user))

    def _shown(self, item: Any) -> dict[str, Any]:
        track = Track(item.track).label if item.track in Track.values else ""
        return {
            "token": _token(item.track, item.status, item.decided_at),
            "group": (item.track,),
            "group_title": track or "—",
            "values": track,
            "explanation": item.reason,
            "may_confirm": item.track in valdkond.OFFERED_TRACKS,
        }

    def _draw(self, user: Any, items: list[Any]) -> list[Row]:
        changed, accepted = self._history(items)
        return [
            Row(
                kind=self.key,
                pk=item.pk,
                group_url="",
                group_meta="",
                title=_named(item.matter),
                title_url=_teema(item.matter),
                meta=_joined(_name(item.matter.owner), item.matter.reporting_year),
                places=_summary(item.matter),
                suggest=YES,
                changed=item.pk in changed,
                **self._shown(item),
                **self._said(item, accepted),
            )
            for item in items
        ]

    def lock(self, pk: Any) -> None:
        ValdkondProposal.objects.select_for_update().filter(pk=pk).first()

    def answer(self, user: Any, item: Any, row: Row, value: str, post: Any) -> None:
        (valdkond.accept if value == YES else valdkond.dismiss)(item, actor=user, track_only=True)

    def undo(self, user: Any, item: Any) -> None:
        valdkond.take_back(item, actor=user)

    def save(self, user: Any, item: Any, row: Row, post: Any) -> None:
        valdkond.edit(item, actor=user, track=str(post.get("menetlusliik", "") or ""))

    def form(self, user: Any, item: Any, row: Row) -> dict[str, Any]:
        return {
            "tracks": [(str(t), Track(t).label, t == item.track) for t in valdkond.OFFERED_TRACKS]
        }


class Senders(Tracks):
    """The sender the title review names, on a Teema that has none (ADR 0283 §15).

    It stands on the same proposal as the Menetlusliik and is answered apart from it."""

    key = "saatja"
    label = "Saatja"
    stored = SuggestionKind.SOURCE
    order = ("sender__name", "-matter__reporting_year", "pk")
    decided_order = ("-sender_decided_at", "pk")

    def waiting(self, user: Any) -> QuerySet[Any]:
        return valdkond.waiting_sender(self.visible(user))

    def decided(self, user: Any) -> QuerySet[Any]:
        return self.visible(user).filter(sender_decided_by__isnull=False)

    def _decision(self, item: Any) -> tuple[str, Any, dt.datetime | None]:
        return item.sender_status, item.sender_decided_by, item.sender_decided_at

    def _shown(self, item: Any) -> dict[str, Any]:
        name = item.sender.name if item.sender else ""
        return {
            "token": _token(item.sender_id, item.sender_status, item.sender_decided_at),
            "group": (str(item.sender_id),),
            "group_title": name or "—",
            "values": name,
        }

    def answer(self, user: Any, item: Any, row: Row, value: str, post: Any) -> None:
        (valdkond.accept_sender if value == YES else valdkond.dismiss_sender)(item, actor=user)

    def undo(self, user: Any, item: Any) -> None:
        valdkond.take_back_sender(item, actor=user)

    def save(self, user: Any, item: Any, row: Row, post: Any) -> None:
        wanted = uuid_or_none(str(post.get("saatja", "") or ""))
        sender = next((o for o in self._offered(item) if o.pk == wanted), None)
        if sender is None:
            raise DomainError(PICK_SENDER)
        valdkond.edit_sender(item, actor=user, sender=sender)

    def _offered(self, item: Any) -> list[Organisation]:
        offered = classification.offered_senders()
        if item.sender is not None and item.sender not in offered:
            offered.insert(0, item.sender)
        return offered

    def form(self, user: Any, item: Any, row: Row) -> dict[str, Any]:
        return {
            "senders": [(str(o.pk), o.name, o.pk == item.sender_id) for o in self._offered(item)]
        }


class Surveys(Kind):
    key = "kysimustik"
    label = "Küsimustikud"
    stored = SuggestionKind.SURVEY
    helper = Helper.SURVEY_MATCH
    year_field = "engagement__matter__reporting_year"
    owner_field = "engagement__matter__owner"
    order = ("-engagement__occurred_on", "engagement_id", "pk")

    def visible(self, user: Any) -> QuerySet[Any]:
        return SurveyMatch.objects.filter(
            engagement__in=MatterEngagement.objects.visible_to(user),
            engagement__matter__in=Matter.objects.visible_to(user).without_onenote_archive(),
        ).select_related("engagement__matter__owner", "decided_by")

    def waiting(self, user: Any) -> QuerySet[Any]:
        return self.visible(user).filter(status=ProposalStatus.PENDING, engagement__alchemer_url="")

    def _draw(self, user: Any, items: list[Any]) -> list[Row]:
        changed, accepted = self._history(items)
        drawn = []
        for item in items:
            held = item.engagement
            matter = held.matter
            days = _days(held.occurred_on, held.feedback_deadline)
            drawn.append(
                Row(
                    kind=self.key,
                    pk=item.pk,
                    token=_token(item.engagement_id, item.status, item.decided_at),
                    group=(str(matter.pk), str(held.pk)),
                    group_title=_named(matter),
                    group_url=_teema(matter),
                    group_meta=_joined(f"Kaasamine {days}".strip(), _name(matter.owner)),
                    title=f"Küsimustik «{item.title or item.survey_id}»",
                    meta=_days(item.starts_on, item.ends_on),
                    values=_joined(_named(matter), held.title, days),
                    explanation=item.reason,
                    places=[Place("", "Kaasamine", "", [(held.title, False)])],
                    suggest=YES,
                    changed=item.pk in changed,
                    **self._said(item, accepted),
                )
            )
        return drawn

    def lock(self, pk: Any) -> None:
        SurveyMatch.objects.select_for_update().filter(pk=pk).first()

    def answer(self, user: Any, item: Any, row: Row, value: str, post: Any) -> None:
        (survey_match.accept if value == YES else survey_match.dismiss)(item, actor=user)

    def undo(self, user: Any, item: Any) -> None:
        survey_match.take_back(item, actor=user)

    def save(self, user: Any, item: Any, row: Row, post: Any) -> None:
        wanted = str(post.get("kaasamine", "") or "")
        chosen = next((r for r in survey_match.choices(user, item) if str(r.pk) == wanted), None)
        if chosen is None:
            raise DomainError(CHANGED)
        survey_match.edit(item, actor=user, engagement=chosen)

    def form(self, user: Any, item: Any, row: Row) -> dict[str, Any]:
        return {
            "rounds": [
                (
                    str(r.pk),
                    _joined(_named(r.matter), r.title, _days(r.occurred_on, r.feedback_deadline)),
                    r.pk == item.engagement_id,
                )
                for r in survey_match.choices(user, item)
            ]
        }


#: Before the name of the file a koda.ee page and the Teema share.
SAME_FILE = "Sama fail"


class News(Kind):
    key = "uudised"
    label = "Uudised ja ülevaated"
    stored = SuggestionKind.NEWS
    many = True
    year_field = "published_on__year"
    owner_field = "matters__owner"
    order = ("-published_on", "title", "pk")

    def visible(self, user: Any) -> QuerySet[Any]:
        teemad = Prefetch("matters", Matter.objects.select_related("owner").order_by("pk"))
        return news_match.visible_to(user).select_related("decided_by").prefetch_related(teemad)

    def waiting(self, user: Any) -> QuerySet[Any]:
        return news_match.waiting(self.visible(user))

    def of_owner(self, rows: QuerySet[Any], owner: Any) -> QuerySet[Any]:
        # An article on two Teemad of one lawyer is still one row.
        return rows.filter(pk__in=NewsMatch.objects.filter(matters__owner=owner).values("pk"))

    def _draw(self, user: Any, items: list[Any]) -> list[Row]:
        changed, accepted = self._history(items)
        drawn = []
        for item in items:
            teemad = list(item.matters.all())
            year = str(item.published_on.year)
            overview = news_match.kind_of(item) == WebsiteOverviewKind.OVERVIEW
            drawn.append(
                Row(
                    kind=self.key,
                    pk=item.pk,
                    token=_token([m.pk for m in teemad], item.status, item.decided_at),
                    group=(year,),
                    group_title=year,
                    group_url="",
                    group_meta="",
                    title=item.title,
                    title_url=item.url,
                    meta=_joined(
                        WebsiteOverviewKind.OVERVIEW.label if overview else "",
                        display_host(item.url).removeprefix("www."),
                        _day(item.published_on),
                        f"{SAME_FILE}: {item.same_file}" if item.same_file else "",
                        # Why an overview was suggested is counted, not a model's word.
                        item.reason if overview else "",
                    ),
                    explanation="" if overview else item.reason,
                    places=[
                        Place(str(m.pk), "Teema", "", [(_named(m), False)], text_url=_teema(m))
                        for m in teemad
                    ],
                    suggest=YES,
                    changed=item.pk in changed,
                    **self._said(item, accepted),
                )
            )
        return drawn

    def lock(self, pk: Any) -> None:
        news_match.lock(pk)

    def answer(self, user: Any, item: Any, row: Row, value: str, post: Any) -> None:
        if value != YES:
            news_match.dismiss(item, actor=user)
            return
        teemad = list(item.matters.all())
        if row.several:
            wanted = set(post.getlist("teema")) if hasattr(post, "getlist") else set()
            teemad = [matter for matter in teemad if str(matter.pk) in wanted]
        news_match.accept(item, actor=user, matters=teemad)

    def undo(self, user: Any, item: Any) -> None:
        news_match.take_back(item, actor=user)

    def save(self, user: Any, item: Any, row: Row, post: Any) -> None:
        said = " ".join(str(post.get("teema", "") or "").split())
        teemad = []
        if row.several:
            kept = set(post.getlist("alles"))
            teemad = [matter for matter in item.matters.all() if str(matter.pk) in kept]
        if said or not row.several:
            named = _teema_named(user, said)
            teemad += [named] if named not in teemad else []
        news_match.edit(item, actor=user, matters=teemad)

    def form(self, user: Any, item: Any, row: Row) -> dict[str, Any]:
        teemad = list(item.matters.all())
        if row.several:
            # Each suggested Teema, to be left out one by one; the field takes one more.
            return {
                "teemad": [(str(matter.pk), _named(matter), True) for matter in teemad],
                "teema_field": True,
                "teema": "",
            }
        return {"teema_field": True, "teema": _named(teemad[0])}

    def typed(self, form: dict[str, Any], post: Any) -> dict[str, Any]:
        out = {**form, "teema": str(post.get("teema", "") or "")[:500]}
        if "teemad" in form:
            kept = set(post.getlist("alles"))
            out["teemad"] = [(key, name, key in kept) for key, name, _on in form["teemad"]]
        return out


def teemad_like(user: Any, said: str) -> list[str]:
    """The names «Muuda» offers while a Teema is typed: the header search's own ranking."""
    if len(said.strip()) < 2:
        return []
    return [_named(found.matter) for found in search_matters(query=said, user=user, limit=10)]


def _teema_named(user: Any, said: str) -> Matter:
    """The Teema whose number, or number and title, was picked or typed."""
    for query in dict.fromkeys((said.split(" ")[0], said)):
        if not query:
            continue
        for found in search_matters(query=query, user=user, limit=20):
            matter = found.matter
            if said in (" ".join(_named(matter).split()), matter.display_reference):
                return matter
    raise DomainError(NOT_LISTED)


KINDS: tuple[Kind, ...] = (
    Outcomes(),
    Areas(),
    Tracks(),
    Senders(),
    Surveys(),
    News(),
)


def kinds_on() -> list[Kind]:
    """The kinds shown now: one whose helper is switched off is left out."""
    return [kind for kind in KINDS if kind.on()]


def thousands(number: int) -> str:
    """«1 670», kept on one line."""
    return f"{number:,}".replace(",", "\u00a0")


def count(user: Any, kind: Kind) -> int:
    return kind.listed(user, OPEN).order_by().count()


# -- deciding ------------------------------------------------------------------------------


def act(user: Any, kind: Kind, pk: Any, token: str, action: str, post: Any) -> None:
    """One press on one row. Raises `DomainError` with the reason when it is refused."""
    with transaction.atomic():
        row = _current(user, kind, pk, token, open_only=action != UNDO)
        item = kind.item(user, pk)
        if action == UNDO:
            if row.answer:
                kind.undo(user, item)
            elif not suggestions.clear_unsure(kind.stored, pk, actor=user):
                raise DomainError(CHANGED)
        elif action == UNSURE:
            suggestions.mark_unsure(kind.stored, pk, _matter_id(item), actor=user)
        elif action == SAVE:
            kind.save(user, item, row, post)
        elif action in dict(kind.answers):
            kind.answer(user, item, row, action, post)
        else:
            raise DomainError(UNKNOWN)


def confirm(user: Any, kind: Kind, pk: Any, token: str) -> None:
    """One ticked row of «Kinnita valitud»: as suggested, or refused (ADR 0283 §4)."""
    with transaction.atomic():
        row = _current(user, kind, pk, token, open_only=True)
        if not row.tickable:
            raise DomainError(ONE_BY_ONE)
        kind.answer(user, kind.item(user, pk), row, row.suggest, {})


def _current(user: Any, kind: Kind, pk: Any, token: str, *, open_only: bool) -> Row:
    """The row, locked, when it is still what the person was shown."""
    kind.lock(pk)
    row = kind.find(user, pk)
    if row is None:
        raise DomainError(CHANGED)
    if open_only and row.answer:
        raise DomainError(ANSWERED)
    if row.token != token:
        raise DomainError(CHANGED)
    return row


def _matter_id(item: Any) -> Any:
    if isinstance(item, NewsMatch):
        return item.matters.all()[0].pk
    holder: Any = item.engagement if isinstance(item, SurveyMatch) else item
    return holder.matter_id


# -- «Ootab otsust mujal» --------------------------------------------------------------------


def elsewhere(request: HttpRequest) -> list[dict[str, Any]]:
    """The other lists that wait for a person, with their counts: only those this reader may
    open, and only those with something in them."""
    from app.haldus import sections
    from app.haldus.views import _candidate_victories
    from app.legacy_import import postipoiss
    from app.legacy_import.postipoiss_models import PairingState
    from app.register_watch import agenda, candidate_notices, candidates, watch
    from app.register_watch.models import Relevance
    from app.riigikogu import selectors

    user = request.user
    found: list[tuple[str, str, int]] = []
    if sections.may_open_letters(request):
        letters = postipoiss.pairings_for(user).filter(state=PairingState.PENDING)
        found.append(("Ajaloolised kirjad", "haldus:letters", letters.count()))
    if candidate_notices.may_see(user):
        documents = watch.pending_for(user).exclude(relevance=Relevance.UNRELATED)
        teemad = Matter.objects.visible_to(user).filter(is_open=True, deleted_at__isnull=True)
        points = agenda.proposals().filter(related_matter__in=teemad)
        found += [
            ("Uued dokumendid registrites", "register_watch:review", documents.count()),
            ("Uued eelnõud", "register_watch:candidates", candidates.worth_telling().count()),
            ("Valitsuse info", "register_watch:agendas", points.count()),
            ("Riigikogu kutsed", "register_watch:riigikogu", selectors.counts(None)),
        ]
    if sections.may_open_department(request):
        found.append(("Töövõidu kandidaadid", "haldus:osakond", _candidate_victories(user) or 0))
    return [
        {"label": label, "url": reverse(name), "count": thousands(number)}
        for label, name, number in found
        if number
    ]
