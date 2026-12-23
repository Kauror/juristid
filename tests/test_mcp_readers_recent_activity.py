"""`get_recent_activity`: Minu asjad «Viimased tegevused» for an AI client (docs/adr/0245).

The reader is the page's own list (`app.matters.recent_activity.build_recent_activity`), so these
tests hold the three things a client relies on: the rows are the page's rows, a row never names a
Teema `get_matter` would refuse the caller, and only the head of department may ask for the whole
department.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from app.core.enums import Visibility
from app.matters.entry_services import add_entry
from app.matters.enums import MatterDataClass
from app.matters.recent_activity import ENTRY_LABEL, build_recent_activity
from app.mcp_server import readers
from app.mcp_server.readers import InvalidArgument, NotFound
from app.workflow.services import set_next_action
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def public_origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


def _matter(owner, **extra):
    extra.setdefault("received_date", None)
    return factories.MatterFactory(owner=owner, **extra)


def _events(answer):
    return [(row["matter"]["title"], row["event"]) for row in answer["activities"]]


def _may_open(user, answer):
    """Every row's Teema resolves through `get_matter`'s own rule."""
    for row in answer["activities"]:
        readers.resolve_matter(user, row["matter"]["id"])


# -- the rows are the page's rows ----------------------------------------------------------------


def test_the_rows_are_the_pages_own_list(specialist, other_specialist):
    mine = _matter(specialist, title="Minu teema")
    add_entry(matter=mine, body="<p>Märge</p>", author=specialist)
    set_next_action(matter=mine, text="Helista", actor=other_specialist)

    answer = readers.recent_activity(specialist)

    page = build_recent_activity(specialist, specialist).rows
    assert [(r["matter"]["title"], r["event"]) for r in answer["activities"]] == [
        (row.matter.title, row.label) for row in page
    ]
    assert answer["scope"] == "mine"
    assert answer["total"] == len(page)
    assert answer["activities"][0]["url"].startswith("https://juristid.example.test/")


def test_a_colleagues_step_names_them_and_my_own_entry_names_nobody(specialist, other_specialist):
    mine = _matter(specialist, title="Minu teema")
    set_next_action(matter=mine, text="Helista", actor=other_specialist)
    add_entry(matter=mine, body="<p>Minu oma</p>", author=specialist)

    rows = {r["event"]: r for r in readers.recent_activity(specialist)["activities"]}

    assert rows["Järgmine tegevus määratud"]["actor"] == other_specialist.display_name
    assert rows[ENTRY_LABEL]["actor"] is None
    assert rows[ENTRY_LABEL]["kinds"] == ["ENTRY"]
    assert rows["Järgmine tegevus määratud"]["kinds"] == ["NEXT_ACTION"]


def test_a_colleagues_own_matter_is_not_on_my_desk(specialist, other_specialist):
    theirs = _matter(other_specialist, title="Kolleegi teema")
    add_entry(matter=theirs, body="<p>Nende oma</p>", author=other_specialist)

    assert readers.recent_activity(specialist)["activities"] == []


def test_a_reader_with_no_matters_sees_an_empty_desk_not_the_departments(reader, specialist):
    add_entry(matter=_matter(specialist), body="<p>x</p>", author=specialist)

    answer = readers.recent_activity(reader)

    assert answer["activities"] == []
    assert answer["total"] == 0


# -- the department scope is the head's -----------------------------------------------------------


def test_the_head_may_ask_for_the_whole_department_and_every_actor_is_named(
    department_head, specialist, other_specialist
):
    add_entry(matter=_matter(specialist, title="A"), body="<p>a</p>", author=specialist)
    add_entry(matter=_matter(other_specialist, title="B"), body="<p>b</p>", author=other_specialist)

    answer = readers.recent_activity(department_head, scope="department")

    assert {title for title, _ in _events(answer)} == {"A", "B"}
    actors = {r["matter"]["title"]: r["actor"] for r in answer["activities"]}
    assert actors == {"A": specialist.display_name, "B": other_specialist.display_name}
    _may_open(department_head, answer)
    assert readers.recent_activity(department_head)["activities"] == []


@pytest.mark.parametrize("who", ["specialist", "reader"])
def test_only_the_head_may_ask_for_the_department(request, who, other_specialist):
    user = request.getfixturevalue(who)
    add_entry(matter=_matter(other_specialist), body="<p>x</p>", author=other_specialist)

    with pytest.raises(InvalidArgument, match="head of department only"):
        readers.recent_activity(user, scope="department")


# -- never a Teema get_matter would refuse --------------------------------------------------------


def test_a_restricted_teema_follows_get_matters_rule_for_every_reader(
    specialist, other_specialist, reader
):
    # docs/adr/0181: every internal business reader reads RESTRICTED records too, so the tool
    # shows exactly what `get_matter` opens: no more (no row whose Teema it refuses) and no less.
    secret = _matter(other_specialist, title="Salajane", visibility=Visibility.RESTRICTED)
    add_entry(matter=secret, body="<p>Minu oma</p>", author=specialist)
    add_entry(matter=secret, body="<p>Tema oma</p>", author=other_specialist)

    for caller in (specialist, other_specialist):
        answer = readers.recent_activity(caller, days=30)
        assert {t for t, _ in _events(answer)} <= {"Salajane"}
        _may_open(caller, answer)
    assert [t for t, _ in _events(readers.recent_activity(specialist))] == ["Salajane"]
    assert readers.recent_activity(reader)["activities"] == []


def test_every_row_the_head_gets_opens_through_get_matter(
    department_head, specialist, other_specialist
):
    for owner in (specialist, other_specialist):
        add_entry(matter=_matter(owner), body="<p>x</p>", author=owner)
    add_entry(
        matter=_matter(specialist, visibility=Visibility.RESTRICTED),
        body="<p>y</p>",
        author=specialist,
    )

    answer = readers.recent_activity(department_head, scope="department")

    assert answer["total"] == len(answer["activities"]) == 3
    _may_open(department_head, answer)


def test_a_user_who_reads_no_business_content_is_told_nothing(administrator, specialist):
    add_entry(matter=_matter(specialist), body="<p>x</p>", author=specialist)

    with pytest.raises(NotFound):
        readers.recent_activity(administrator)


# -- filters --------------------------------------------------------------------------------------


def test_test_data_is_left_out_unless_asked_for(specialist):
    test_teema = _matter(specialist, title="Test", data_class=MatterDataClass.TEST)
    add_entry(matter=test_teema, body="<p>t</p>", author=specialist)
    add_entry(matter=_matter(specialist, title="Päris"), body="<p>p</p>", author=specialist)

    assert [t for t, _ in _events(readers.recent_activity(specialist))] == ["Päris"]
    both = readers.recent_activity(specialist, include_test_data=True)
    assert {t for t, _ in _events(both)} == {"Päris", "Test"}
    assert {r["matter"]["title"]: r["matter"]["is_test_data"] for r in both["activities"]} == {
        "Päris": False,
        "Test": True,
    }


def test_days_since_until_and_kinds_narrow_the_list(specialist, other_specialist):
    mine = _matter(
        specialist, title="Teema", received_date=timezone.localdate() - timedelta(days=30)
    )
    add_entry(matter=mine, body="<p>x</p>", author=specialist)
    set_next_action(matter=mine, text="Samm", actor=other_specialist)
    today = timezone.localdate()

    everything = readers.recent_activity(specialist)
    assert {k for r in everything["activities"] for k in r["kinds"]} >= {"ENTRY", "RECEIVED"}

    week = readers.recent_activity(specialist, days=7)
    assert "RECEIVED" not in {k for r in week["activities"] for k in r["kinds"]}
    assert week["filters"]["since"] == (today - timedelta(days=6)).isoformat()

    only_received = readers.recent_activity(specialist, kinds=["RECEIVED"])
    assert {k for r in only_received["activities"] for k in r["kinds"]} == {"RECEIVED"}

    nothing = readers.recent_activity(specialist, since=(today + timedelta(days=1)).isoformat())
    assert nothing["activities"] == []
    old = readers.recent_activity(specialist, until=(today - timedelta(days=10)).isoformat())
    assert {k for r in old["activities"] for k in r["kinds"]} == {"RECEIVED"}


def test_paging_is_twenty_a_page(specialist):
    for n in range(23):
        add_entry(matter=_matter(specialist, title=f"T{n:02d}"), body="<p>x</p>", author=specialist)

    first = readers.recent_activity(specialist)
    second = readers.recent_activity(specialist, page=2)

    assert (len(first["activities"]), first["has_more"], first["total"]) == (20, True, 23)
    assert (len(second["activities"]), second["has_more"]) == (3, False)
    assert not (
        {r["matter"]["id"] for r in first["activities"]}
        & {r["matter"]["id"] for r in second["activities"]}
    )


def test_matters_total_counts_the_different_teemad_over_every_page(specialist):
    """Owner, 16.12.2026: «umbes kolmekümnel teemal» — the count is the tool's, not a tally."""
    busy = _matter(specialist, title="Mitu korda")
    for n in range(22):
        add_entry(matter=busy, body=f"<p>{n}</p>", author=specialist)
    add_entry(matter=_matter(specialist, title="Üks kord"), body="<p>x</p>", author=specialist)

    first = readers.recent_activity(specialist)
    second = readers.recent_activity(specialist, page=2)

    assert (first["total"], first["matters_total"], first["has_more"]) == (23, 2, True)
    assert second["matters_total"] == 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"scope": "everyone"},
        {"days": 0},
        {"days": 401},
        {"days": True},
        {"since": "2026-12-01", "days": 3},
        {"since": "2026-12-05", "until": "2026-12-01"},
        {"since": "nonsense"},
        {"kinds": ["ENTRY", "NOPE"]},
        {"page": 6},
        {"page": 0},
        {"include_test_data": "yes"},
    ],
)
def test_malformed_arguments_are_refused(specialist, kwargs):
    with pytest.raises(InvalidArgument):
        readers.recent_activity(specialist, **kwargs)


def test_a_filter_is_applied_before_the_read_limit_and_the_answer_says_so(specialist, monkeypatch):
    monkeypatch.setattr(readers, "ACTIVITY_READ_LIMIT", 3)
    for n in range(5):
        add_entry(matter=_matter(specialist, title=f"T{n}"), body="<p>x</p>", author=specialist)

    plain = readers.recent_activity(specialist)
    filtered = readers.recent_activity(specialist, kinds=["ENTRY"])

    assert plain["read_limit_reached"] and "are exact" not in plain["read_limit_note"]
    assert filtered["read_limit_reached"] and "are exact" in filtered["read_limit_note"]
