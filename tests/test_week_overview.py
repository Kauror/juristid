"""«Selle nädala ülevaade» (r97): every figure is a counted record, never a guess.

The rules held here:

* a **postponement is not a completion**: a later day is *edasi lükatud*, any other
  change of day is *tähtaega muudetud*, a different step is *asendatud* and only a
  COMPLETED row is *tehtud*;
* an ending with **no person behind it** is nobody's work, and somebody else's
  completion is not mine;
* the week is Monday to Sunday in **Europe/Tallinn**;
* a **WAIT/MONITOR review date** that has passed is never an overdue obligation, and
  every review event is a review (repeated ones are not collapsed);
* the figure and the page behind it are **one population**, compared by record
  identity and not by total, in every scope;
* a colleague's desk gets **no historical statistics**, and the department's records
  are the head's — enforced at the route and by the queries, not by a template.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse
from django.utils import timezone

from app.matters import stat_periods
from app.matters import week_overview as wo
from app.matters.matter_create_services import create_matter
from app.matters.models import Matter
from app.matters.my_work import build_my_work
from app.workflow.enums import ActionKind, DatePrecision, DateSemantics
from app.workflow.models import NextAction
from app.workflow.services import (
    acknowledge_review,
    cancel_next_action,
    complete_next_action,
    set_next_action,
)

pytestmark = pytest.mark.django_db

TALLINN = ZoneInfo("Europe/Tallinn")
#: Friday 9 October 2026; its week is Monday 5 – Sunday 11 October.
FRIDAY = dt.date(2026, 10, 9)
MONDAY = dt.date(2026, 10, 5)


def at(day: dt.date, hour: int = 12, minute: int = 0) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour, minute), tzinfo=TALLINN)


def a_matter(owner: Any, title: str = "Teema") -> Matter:
    return create_matter(owner=owner, actor=owner, title=title)


def step(
    matter: Matter, owner: Any, text: str = "Koosta kiri", day: dt.date | None = FRIDAY, **kw: Any
) -> NextAction:
    return set_next_action(
        matter=matter, text=text, target_date=day, responsible=owner, actor=owner, **kw
    )


def ended(action: NextAction, when: dt.datetime) -> NextAction:
    """Pin the ending to a controlled Tallinn moment (the service stamps now())."""
    NextAction.objects.filter(pk=action.pk).update(ended_at=when)
    action.refresh_from_db()
    return action


def count(user: Any, kind: str, today: dt.date = FRIDAY) -> int:
    """How many records of ``kind`` the person's week holds, read through the one
    resolver the records page (`matters:my_week_records`) lists."""
    ctx = wo.make_ctx(user, wo.SELF, user, today)
    return len(wo.records(ctx, kind, stat_periods.Span(ctx.week.start, ctx.week.end)))


def ctx_of(user: Any, today: dt.date, scope: str = wo.SELF, viewer: Any = None) -> wo.Ctx:
    return wo.make_ctx(viewer or user, scope, None if scope == wo.DEPARTMENT else user, today)


def week_now() -> tuple[dt.date, dt.date]:
    week = stat_periods.current(timezone.localdate())
    return week.start, week.end


# --- completion, postponement, date change, replacement ------------------------


def test_done_postponed_date_changed_superseded_and_cancelled_are_five_things(specialist) -> None:
    done = complete_next_action(
        action=step(a_matter(specialist, "A"), specialist), actor=specialist
    )
    ended(done, at(dt.date(2026, 10, 7)))

    later = a_matter(specialist, "B")
    first = step(later, specialist, day=dt.date(2026, 10, 8))
    step(later, specialist, day=dt.date(2026, 10, 15))
    ended(first, at(dt.date(2026, 10, 8)))

    earlier = a_matter(specialist, "C")
    first = step(earlier, specialist, day=dt.date(2026, 10, 20))
    step(earlier, specialist, day=dt.date(2026, 10, 12))
    ended(first, at(dt.date(2026, 10, 8)))

    different = a_matter(specialist, "D")
    first = step(different, specialist, "Esimene", dt.date(2026, 10, 8))
    step(different, specialist, "Hoopis teine", dt.date(2026, 10, 20))
    ended(first, at(dt.date(2026, 10, 8)))

    gone = cancel_next_action(action=step(a_matter(specialist, "E"), specialist), actor=specialist)
    ended(gone, at(dt.date(2026, 10, 6)))

    assert {kind: count(specialist, kind) for kind in wo.HISTORY_KINDS} == {
        wo.DONE: 1,
        wo.REVIEWED: 0,
        wo.POSTPONED: 1,
        wo.DATE_CHANGED: 1,
        wo.SUPERSEDED: 1,
        wo.CANCELLED: 1,
    }


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        pytest.param({"day": dt.date(2026, 10, 15)}, wo.POSTPONED, id="later-day"),
        pytest.param({"day": dt.date(2026, 10, 1)}, wo.DATE_CHANGED, id="earlier-day"),
        pytest.param({"day": None}, wo.DATE_CHANGED, id="day-removed"),
        pytest.param(
            {"day": dt.date(2026, 10, 15), "date_precision": DatePrecision.MONTH},
            wo.SUPERSEDED,
            id="precision-changed",
        ),
        pytest.param({"text": "Hoopis teine"}, wo.SUPERSEDED, id="sentence-changed"),
        pytest.param({"kind": ActionKind.WAIT}, wo.SUPERSEDED, id="meaning-changed"),
    ],
)
def test_the_classification_reads_what_changed(specialist, change, expected) -> None:
    matter = a_matter(specialist)
    first = step(matter, specialist, "Koosta", dt.date(2026, 10, 8))
    kw = dict(change)
    kw.setdefault("text", "Koosta")
    kw.setdefault("day", dt.date(2026, 10, 8))
    step(matter, specialist, kw.pop("text"), kw.pop("day"), **kw)
    first.refresh_from_db()
    assert wo.classify_ended(first) == expected


def test_a_change_of_responsible_is_a_replacement(specialist, other_specialist) -> None:
    matter = a_matter(specialist)
    first = step(matter, specialist, "Koosta", dt.date(2026, 10, 8))
    set_next_action(
        matter=matter,
        text="Koosta",
        target_date=dt.date(2026, 10, 15),
        responsible=other_specialist,
        actor=specialist,
    )
    first.refresh_from_db()
    assert wo.classify_ended(first) == wo.SUPERSEDED


def test_somebody_elses_completion_and_the_systems_are_not_mine(
    specialist, other_specialist
) -> None:
    mine = a_matter(specialist, "Minu")
    theirs = complete_next_action(action=step(mine, specialist), actor=other_specialist)
    ended(theirs, at(dt.date(2026, 10, 6)))
    automatic = a_matter(specialist, "Automaatne")
    system = complete_next_action(action=step(automatic, specialist), actor=None)
    ended(system, at(dt.date(2026, 10, 6)))
    assert count(specialist, wo.DONE) == 0
    assert count(other_specialist, wo.DONE) == 1


def test_a_completion_and_its_successor_are_two_facts(specialist) -> None:
    matter = a_matter(specialist)
    first = complete_next_action(action=step(matter, specialist), actor=specialist)
    ended(first, at(dt.date(2026, 10, 6)))
    step(matter, specialist, "Järgmine", dt.date(2026, 10, 12))
    assert count(specialist, wo.DONE) == 1
    assert count(specialist, wo.OUTSTANDING) == 0  # due next week, not owed by Sunday


@pytest.mark.parametrize(
    ("moment", "counted"),
    [
        pytest.param(at(dt.date(2026, 10, 4), 23, 30), False, id="sunday-before-23-30"),
        pytest.param(at(MONDAY, 0, 10), True, id="monday-00-10"),
        pytest.param(at(dt.date(2026, 10, 11), 23, 30), True, id="sunday-23-30"),
        pytest.param(at(dt.date(2026, 10, 12), 0, 10), False, id="next-monday-00-10"),
    ],
)
def test_the_week_boundary_is_the_tallinn_midnight(specialist, moment, counted) -> None:
    action = complete_next_action(action=step(a_matter(specialist), specialist), actor=specialist)
    ended(action, moment)
    assert count(specialist, wo.DONE) == int(counted)


# --- reviews -------------------------------------------------------------------


def _waiting(owner: Any, day: dt.date) -> NextAction:
    return step(
        a_matter(owner),
        owner,
        "Ootan ministeeriumi vastust",
        day,
        kind=ActionKind.WAIT,
        date_semantics=DateSemantics.REVIEW_ON,
    )


def test_every_review_event_is_counted_and_keeps_its_identity(specialist) -> None:
    action = _waiting(specialist, dt.date(2026, 10, 1))
    for next_day in (dt.date(2026, 10, 14), dt.date(2026, 10, 21)):
        acknowledge_review(action=action, actor=specialist, next_review_date=next_day)
    week = stat_periods.current(timezone.localdate())
    ctx = ctx_of(specialist, timezone.localdate())
    found = wo.records(ctx, wo.REVIEWED, stat_periods.Span(week.start, week.end))
    assert len(found) == 2
    assert len({r.key for r in found}) == 2  # two events of one action, both kept
    assert all(r.actor and "→" in r.note for r in found)


def test_a_passed_review_date_is_not_an_overdue_obligation(specialist) -> None:
    _waiting(specialist, dt.date(2026, 10, 1))
    assert count(specialist, wo.OUTSTANDING) == 0


# --- the figure and the page behind it are one population ----------------------


def _world(owner: Any, other: Any) -> None:
    """One of each outcome in the current week, plus noise that must not be counted."""
    start, _ = week_now()
    day = lambda n: at(start + dt.timedelta(days=n))  # noqa: E731
    ended(complete_next_action(action=step(a_matter(owner, "D1"), owner), actor=owner), day(0))
    ended(complete_next_action(action=step(a_matter(owner, "D2"), owner), actor=owner), day(1))
    ended(cancel_next_action(action=step(a_matter(owner, "C"), owner), actor=owner), day(1))
    moved = a_matter(owner, "P")
    first = step(moved, owner, day=start + dt.timedelta(days=2))
    step(moved, owner, day=start + dt.timedelta(days=12))
    ended(first, day(2))
    shifted = a_matter(owner, "E")
    first = step(shifted, owner, day=start + dt.timedelta(days=20))
    step(shifted, owner, day=start + dt.timedelta(days=9))
    ended(first, day(2))
    swapped = a_matter(owner, "S")
    first = step(swapped, owner, "x", start + dt.timedelta(days=2))
    step(swapped, owner, "y", start + dt.timedelta(days=4))
    ended(first, day(2))
    other_done = complete_next_action(action=step(a_matter(other, "O"), other), actor=other)
    ended(other_done, day(2))
    waiting = _waiting(owner, start - dt.timedelta(days=3))
    acknowledge_review(action=waiting, actor=owner, next_review_date=start + dt.timedelta(days=30))
    a_matter(owner, "Avatud teema")


@pytest.mark.parametrize("scope", [wo.SELF, wo.DEPARTMENT])
def test_the_records_page_lists_exactly_the_records_the_resolver_returns(
    client, specialist, other_specialist, department_head, scope
) -> None:
    _world(specialist, other_specialist)
    today = timezone.localdate()
    viewer = department_head if scope == wo.DEPARTMENT else specialist
    ctx = ctx_of(specialist, today, scope, viewer)
    dept = scope == wo.DEPARTMENT
    client.force_login(viewer)
    checked = 0
    kinds = (*wo.HISTORY_KINDS, wo.OUTSTANDING, wo.SENT, wo.OWED, wo.LATE, *wo.COMMENCEMENT_KINDS)
    for start, kind in [(ctx.week.start, k) for k in kinds] + [
        (ctx.last.start, k) for k in (wo.SENT, wo.NEW, wo.CLOSED, wo.DONE)
    ]:
        url = wo.records_url(kind, start, department=dept)
        response = client.get(url)
        assert response.status_code == 200, url
        keys = [r.key for r in response.context["rows"]]
        assert len(keys) == len(set(keys)), "a record was listed twice"
        expected = wo.records(ctx, response.context["kind"], _span_of(url, ctx))
        assert set(keys) == {r.key for r in expected}, url
        checked += 1
    assert checked >= 12


def _span_of(url: str, ctx: wo.Ctx) -> stat_periods.Span:
    from urllib.parse import parse_qs, urlparse

    query = parse_qs(urlparse(url).query)
    start = wo.week_start_of(query.get("nadal", [""])[0], ctx.today)
    return stat_periods.Span(start, start + dt.timedelta(days=6))


def test_the_department_counts_distinct_records_of_everybody_and_a_person_only_theirs(
    specialist, other_specialist, department_head
) -> None:
    _world(specialist, other_specialist)
    # The world's records sit on Monday–Wednesday of the current week, and `.counted`
    # is the elapsed part of the week: read it as of Friday, or the test fails on a
    # Monday or Tuesday (a date bomb found by FULL 46363261490 on Monday 30.11.2026).
    today = week_now()[0] + dt.timedelta(days=4)
    mine = wo.records(ctx_of(specialist, today), wo.DONE, ctx_of(specialist, today).week.counted)
    theirs = wo.records(
        ctx_of(other_specialist, today), wo.DONE, ctx_of(specialist, today).week.counted
    )
    dept_ctx = ctx_of(specialist, today, wo.DEPARTMENT, department_head)
    everyone = wo.records(dept_ctx, wo.DONE, dept_ctx.week.counted)
    assert {r.key for r in everyone} == {r.key for r in mine} | {r.key for r in theirs}
    assert len(mine) == 2 and len(theirs) == 1


# --- permissions ----------------------------------------------------------------


def test_the_records_page_never_shows_another_persons_rows(
    client, specialist, other_specialist
) -> None:
    _world(specialist, other_specialist)
    start, _ = week_now()
    client.force_login(other_specialist)
    rows = client.get(wo.records_url(wo.DONE, start)).context["rows"]
    assert [r.matter.title for r in rows] == ["O"]


def test_the_department_records_are_the_heads_by_route_and_not_by_template(
    client, specialist, other_specialist, department_head
) -> None:
    _world(specialist, other_specialist)
    start, _ = week_now()
    url = wo.records_url(wo.DONE, start, department=True)
    client.force_login(other_specialist)
    assert client.get(url).status_code == 403
    client.force_login(department_head)
    assert client.get(url).status_code == 200


def test_a_colleagues_desk_carries_no_historical_figures_or_links(
    client, department_head, specialist, other_specialist
) -> None:
    _world(specialist, other_specialist)
    client.force_login(department_head)
    body = client.get(reverse("matters:person_work", kwargs={"pk": specialist.pk})).content.decode()
    assert "/minu-asjad/nadal/" not in body
    assert "Selle nädala ülevaade" not in body


def test_the_shared_link_shows_the_recipient_only_what_they_may_open(
    client, specialist, other_specialist, department_head
) -> None:
    _world(specialist, other_specialist)
    start, _ = week_now()
    url = wo.records_url(wo.DONE, start)
    client.force_login(department_head)
    assert client.get(url).context["rows"] == []  # the head's own desk, not the sender's


def test_department_records_equal_what_the_head_may_see(
    client, specialist, other_specialist, department_head
) -> None:
    _world(specialist, other_specialist)
    ctx = ctx_of(specialist, timezone.localdate(), wo.DEPARTMENT, department_head)
    visible = NextAction.objects.visible_to(department_head).values_list("matter_id", flat=True)
    records = wo.records(ctx, wo.DONE, ctx.week.counted)
    for rec in records:
        assert rec.matter is not None and rec.matter.pk in set(visible)
    # Not vacuous: the world completes «D1» on the week's first day, so the
    # department's DONE list is never empty here (an empty list passes the loop).
    assert "D1" in {rec.matter.title for rec in records if rec.matter is not None}


def test_a_garbage_preset_falls_back_instead_of_failing(client, specialist) -> None:
    client.force_login(specialist)
    url = reverse("matters:my_week_records") + "?naitaja=%3Cscript%3E&nadal=nope&alates=x"
    assert client.get(url).status_code == 200


def test_the_preset_is_removed_by_a_plain_link_to_the_page_it_came_from(
    client, specialist, department_head
) -> None:
    start, _ = week_now()
    client.force_login(specialist)
    body = client.get(wo.records_url(wo.DONE, start)).content.decode()
    assert f'href="{reverse("matters:my_work")}">Eemalda eelseadistus' in body
    client.force_login(department_head)
    body = client.get(wo.records_url(wo.DONE, start, department=True)).content.decode()
    assert f'href="{reverse("matters:department")}">Eemalda eelseadistus' in body


# --- opinions: attribution, requests, coverage ---------------------------------


def test_sent_opinions_are_credited_exactly_as_minu_statistika_credits_them(
    specialist, other_specialist
) -> None:
    from app.matters.my_statistics import my_statistics

    today = timezone.localdate()
    for who in (specialist, other_specialist):
        ctx = ctx_of(who, today)
        stats = my_statistics(who, today, stat_periods.current(today))
        card = next(c for g in stats.groups for c in g.cards if c.key == "saadetud")
        found = wo.records(ctx, wo.SENT, ctx.week.counted)
        assert (card.cell.value or 0) == len(found)


def test_an_imported_opinion_without_an_actor_follows_the_owner_on_the_sent_day(
    specialist, other_specialist
) -> None:
    """A transfer after the send must not move the credit; unknown stays unknown."""
    from app.reporting.opinions import SOURCE_IMPORTED, MatterFacts, OpinionFact

    today = timezone.localdate()
    matter = a_matter(specialist, "Üleantud")
    sent_day = today - dt.timedelta(days=1)
    facts = MatterFacts(
        matter_id=matter.pk,
        reference="",
        title=matter.title,
        year=None,
        received=None,
        owner="x",
        is_eu=False,
        koda_initiative=False,
        instrument="",
        owner_id=specialist.pk,
    )
    fact = OpinionFact(matter=facts, sent_on=sent_day, deadline=None, source=SOURCE_IMPORTED)
    from app.matters.assignment_services import assign_matter

    assign_matter(matter=matter, owner=other_specialist, actor=specialist)
    for who in (specialist, other_specialist):
        ctx = ctx_of(who, today)
        assert ctx.data is not None
        ctx.data = type(ctx.data)(
            ctx.data.recording, ctx.data.reliable, ctx.data.ownership, [fact], ctx.data.series
        )
        from app.matters.my_statistics import UNKNOWN, credit_opinion

        credited = credit_opinion(fact, ctx.data.ownership)
        found = wo.sent_recs(ctx, stat_periods.Span(sent_day, today))
        assert bool(found) == (credited == str(who.pk))
        assert credited != UNKNOWN or not found  # unknown is never credited to anyone


def test_open_requests_are_counted_as_requests_with_their_own_identity(specialist) -> None:
    _start, end = week_now()
    one = create_matter(owner=specialist, actor=specialist, title="Nõue", response_deadline=end)
    ctx = ctx_of(specialist, timezone.localdate())
    recs = wo.records(ctx, wo.OWED, ctx.week.counted)
    assert [r.key for r in recs] == [f"request:{one.pk}:{end}"]
    assert wo.records(ctx, wo.LATE, ctx.week.counted) == []


# --- the strip, the scope and the page -----------------------------------------


def test_minu_asjad_strip_is_the_pre_r97_strip(specialist) -> None:
    """r100: the owner restored the established strip — work in hand first, the
    two opinion figures last — and «vajab tähelepanu» is not a strip figure."""
    keys = [f.key for f in build_my_work(specialist, today=FRIDAY).seis]
    assert keys == ["open", "overdue", "week", "no_action", "opinions_week", "opinions_drafting"]


def test_minu_asjad_and_osakond_do_not_build_the_week_overview(
    client, department_head, specialist, monkeypatch
) -> None:
    """r100: the band is dormant — not shown, and not computed on a page load."""
    a_matter(specialist)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the week overview was built on an ordinary page load")

    monkeypatch.setattr(wo, "make_ctx", refuse)
    for user, name in ((specialist, "matters:my_work"), (department_head, "matters:department")):
        client.force_login(user)
        body = client.get(reverse(name)).content.decode()
        for gone in (
            "<!--week-overview-->",
            "Selle nädala ülevaade",
            "Minu 7 päeva tähtajad",
            "Osakonna 7 päeva tähtajad",
            "Järgmised 7 päeva:",
            "Vaata kõiki saabunud teemasid",
            "week-overview.css",
        ):
            assert gone not in body, (name, gone)


# --- performance ---------------------------------------------------------------


def test_the_week_records_page_reads_the_persons_series_once(
    client, specialist, monkeypatch
) -> None:
    """r100 (audit PERF-01): an older window used to read the series twice."""
    from app.matters import my_statistics

    calls: list[Any] = []
    real = my_statistics.load_series

    def counting(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(wo, "load_series", counting)
    monkeypatch.setattr(my_statistics, "load_series", counting)
    client.force_login(specialist)
    older = (timezone.localdate() - dt.timedelta(days=60)).isoformat()
    response = client.get(reverse("matters:my_week_records") + f"?naitaja={wo.SENT}&alates={older}")
    assert response.status_code == 200
    assert len(calls) == 1, calls


# --- Minu statistika: a chart column opens its days -----------------------------


def _statistics(client: Any, user: Any, **params: str) -> Any:
    client.force_login(user)
    query = "&".join(f"{k}={v}" for k, v in params.items())
    response = client.get(reverse("matters:my_statistics") + (f"?{query}" if query else ""))
    assert response.status_code == 200
    return response.context["stats"]


def test_a_chart_column_opens_its_own_days_and_clearing_keeps_the_period(
    client, specialist
) -> None:
    a_matter(specialist)  # a person-made assignment: recording is reliable from today
    stats = _statistics(client, specialist, naitaja="uued")
    openable = [c for c in stats.columns if c.url]
    assert openable, "a measured column must be selectable, a genuine 0 included"
    column = openable[0]
    chosen = _statistics(
        client, specialist, naitaja="uued", valik=column.url.split("valik=")[1].split("#")[0]
    )
    assert chosen.selection and chosen.clear_url
    assert "valik=" not in chosen.clear_url
    assert "periood=nadal" in chosen.clear_url and "naitaja=uued" in chosen.clear_url
    assert [c.selected for c in chosen.columns].count(True) == 1


def test_a_column_nobody_measured_or_in_the_future_is_not_selectable(client, specialist) -> None:
    stats = _statistics(client, specialist, naitaja="uued")
    assert all(c.url == "" for c in stats.columns if c.future)


def test_a_made_up_selection_is_ignored(client, specialist) -> None:
    stats = _statistics(client, specialist, naitaja="uued", valik="1999-01-01")
    assert stats.selection == "" and stats.clear_url == ""


# --- final acceptance round: identities, terminology -----------------------------


def test_two_native_opinions_on_one_teema_on_one_day_are_two_separate_records(
    specialist, organisation
) -> None:
    from tests.follow_ups import send_koja_arvamus

    today = timezone.localdate()
    matter = a_matter(specialist, "Kaks arvamust")
    first = send_koja_arvamus(matter, specialist, [organisation], today)
    second = send_koja_arvamus(matter, specialist, [organisation], today)
    assert first.pk != second.pk
    ctx = ctx_of(specialist, today)
    found = wo.records(ctx, wo.SENT, ctx.week.counted)
    assert {r.key for r in found} == {
        f"opinion:submission:{first.pk}",
        f"opinion:submission:{second.pk}",
    }


def test_an_exact_date_that_has_come_is_never_called_a_commencement() -> None:
    """The record says a date; nothing on it confirms the act came into force."""
    labels = {wo.RECORD_TITLES[k] for k in wo.COMMENCEMENT_KINDS}
    assert labels == {"Kuupäev saabunud", "Eesolevad jõustumised", "Ligikaudsed jõustumised"}
    assert not any(label.startswith("Jõustunud") for label in labels)


# --- recent Teemad: independent fixtures, events at controlled times --------------


class _At:
    """Make every audit event and timestamp written inside the block carry ``day``."""

    def __init__(self, monkeypatch: Any) -> None:
        self.monkeypatch = monkeypatch

    def __call__(self, day: dt.date) -> _At:
        moment = at(day)
        from app.audit.models import ChangeEvent

        self.monkeypatch.setattr(timezone, "now", lambda: moment)
        # `Field.get_default` calls the cached `_get_default`; the instance attribute wins.
        self.monkeypatch.setattr(
            ChangeEvent._meta.get_field("occurred_at"),
            "_get_default",
            lambda: moment,
            raising=False,
        )
        return self


def test_the_recent_teema_list_holds_exactly_the_independently_listed_arrivals(
    monkeypatch, specialist, other_specialist
) -> None:
    from app.matters.assignment_services import assign_matter
    from app.matters.closure_services import close_matter
    from app.matters.enums import MatterOrigin
    from app.workflow.enums import Disposition

    today = timezone.localdate()
    day = lambda back: today - dt.timedelta(days=back)  # noqa: E731
    clock = _At(monkeypatch)

    clock(day(30))
    t1 = create_matter(owner=specialist, actor=specialist, title="T1 loodud 30 p tagasi")
    clock(day(25))
    t2 = create_matter(owner=other_specialist, actor=other_specialist, title="T2 teise loodud")
    clock(day(10))
    assign_matter(matter=t2, owner=specialist, actor=other_specialist)
    clock(day(40))
    t3 = create_matter(owner=specialist, actor=specialist, title="T3 läheb ja tuleb tagasi")
    clock(day(35))
    assign_matter(matter=t3, owner=other_specialist, actor=specialist)
    clock(day(5))
    assign_matter(matter=t3, owner=specialist, actor=other_specialist)
    clock(day(2))
    t4 = create_matter(owner=specialist, actor=specialist, title="T4 hiljuti suletud")
    clock(day(1))
    close_matter(matter=t4, disposition=Disposition.MONITORING_STOPPED, actor=specialist)
    clock(day(15))
    t5 = create_matter(
        owner=other_specialist,
        actor=other_specialist,
        title="T5 imporditud",
        origin=MatterOrigin.LEGACY_IMPORT,
    )
    assign_matter(matter=t5, owner=specialist, actor=other_specialist)
    clock(day(28))
    t6 = create_matter(owner=other_specialist, actor=other_specialist, title="T6 ainult teisele")
    monkeypatch.undo()

    # Expected, enumerated by hand from the story above — not read from the resolver.
    expected_for_specialist = {
        f"arrival:{t1.pk}:{day(30)}",
        f"arrival:{t2.pk}:{day(10)}",
        f"arrival:{t3.pk}:{day(40)}",
        f"arrival:{t3.pk}:{day(5)}",  # the same Teema returned on a different day
        f"arrival:{t4.pk}:{day(2)}",  # closed since, still an arrival
        f"arrival:{t5.pk}:{day(15)}",  # an imported Teema, handed over
    }

    def with_trail(who: Any) -> wo.Ctx:
        """The context as if recording of the ownership trail had begun long before."""
        import dataclasses

        from app.matters.my_statistics import load_ownership

        began = dt.date(2026, 1, 1)
        built = ctx_of(who, today)
        assert built.data is not None
        built.data = dataclasses.replace(
            built.data, ownership=load_ownership(who, today, began, began)
        )
        built.reliable["trail"] = began
        return built

    ctx = with_trail(specialist)
    window = wo.preview_window(today)
    found = wo.records(ctx, wo.NEW, window)
    assert {r.key for r in found} == expected_for_specialist
    assert [r.key for r in found][:3] == [
        f"arrival:{t4.pk}:{day(2)}",
        f"arrival:{t3.pk}:{day(5)}",
        f"arrival:{t2.pk}:{day(10)}",
    ]
    # None in the last two weeks except T4 and T3's return — so the preview reaches
    # arrivals the two-week series never loaded.
    assert t1.pk in {r.matter.pk for r in found if r.matter}

    # A person whose only arrivals are older than the loaded weeks still sees them.
    other_ctx = with_trail(other_specialist)
    others = {r.key for r in wo.records(other_ctx, wo.NEW, window)}
    assert f"arrival:{t6.pk}:{day(28)}" in others
    assert f"arrival:{t1.pk}:{day(30)}" not in others


# --- department: coverage, monitoring, navigation -----------------------------------


def test_every_department_records_page_opens_for_the_head(
    client, specialist, other_specialist, department_head
) -> None:
    _world(specialist, other_specialist)
    ctx = ctx_of(specialist, timezone.localdate(), wo.DEPARTMENT, department_head)
    client.force_login(department_head)
    kinds = (*wo.HISTORY_KINDS, wo.OUTSTANDING, wo.SENT, wo.NEW, wo.CLOSED, wo.OWED, wo.LATE)
    for kind in (*kinds, *wo.COMMENCEMENT_KINDS):
        url = wo.records_url(kind, ctx.week.start, department=True)
        assert "ulatus=osakond" in url  # never a personal list
        assert client.get(url).status_code == 200, url


def test_department_monitoring_reads_distinct_findings_of_every_teema_the_head_may_see(
    client, department_head, specialist
) -> None:
    from app.register_watch.models import WatchFinding  # noqa: F401  (the model the series reads)

    today = timezone.localdate()
    ctx = ctx_of(specialist, today, wo.DEPARTMENT, department_head)
    incoming = wo.department_incoming(ctx)
    assert set(incoming) >= {"registrid", "kutsed", "arutelud", "mainimised", "valitsus"}
    client.force_login(department_head)
    for key, _ in wo.MONITORING:
        url = wo.records_url(wo.MONITORING_PREFIX + key, ctx.week.start, department=True)
        assert client.get(url).status_code == 200
    client.force_login(specialist)
    url = wo.records_url(wo.MONITORING_PREFIX + "registrid", ctx.week.start, department=True)
    assert client.get(url).status_code == 403


def test_two_same_titled_register_documents_on_one_teema_on_one_day_are_two_records(
    department_head, specialist
) -> None:
    """R99-QA-01: a letter and its annex can share a title on one day; the key is the finding's."""
    from app.register_watch.models import TargetOrigin, WatchFinding, WatchSource, WatchTarget

    today = timezone.localdate()
    matter = a_matter(specialist, "Kiri ja lisa")
    target = WatchTarget.objects.create(
        matter=matter,
        source=WatchSource.ADR_MKM,
        identifier="kiri-ja-lisa",
        origin=TargetOrigin.PHRASE,
    )
    found = [
        WatchFinding.objects.create(
            target=target,
            matter=matter,
            external_id=external_id,
            title="Eelnõu kooskõlastamine",
            url=f"https://adr.example.invalid/document.html?id={external_id}",
        )
        for external_id in ("101", "102")
    ]
    ctx = ctx_of(specialist, today, wo.DEPARTMENT, department_head)
    listed = wo.records(ctx, wo.MONITORING_PREFIX + "registrid", ctx.week.counted)
    keys = [r.key for r in listed if r.matter.pk == matter.pk]
    assert sorted(keys) == sorted(
        f"registrid:{matter.pk}:{today}:finding:{finding.pk}" for finding in found
    )
    assert len({r.key for r in listed}) == len(listed)  # every record its own identity
