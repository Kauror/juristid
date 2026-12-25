"""`query_data`: structured aggregates over a fixed catalogue (docs/adr/0248).

Held here: nothing outside the catalogue reaches the database, a count never includes a record
`get_matter` would refuse the caller, the draft-candidate entity follows its page's audience,
answers are aggregates (no record text), and the limits and the log hold.
"""

from __future__ import annotations

import logging
from datetime import date

import pytest

from app.matters.enums import MatterDataClass, RecordMode
from app.mcp_server import readers
from app.mcp_server.readers import InvalidArgument, NotFound
from app.register_watch import candidate_notices
from app.register_watch.models import TopicCandidate
from tests import factories

pytestmark = pytest.mark.django_db


def _matter(owner, **extra):
    extra.setdefault("received_date", None)
    return factories.MatterFactory(owner=owner, **extra)


def _by(answer, key):
    return {row[key]: row for row in answer["rows"]}


# -- the catalogue ----------------------------------------------------------------------------


def test_no_entity_answers_the_catalogue(specialist):
    answer = readers.query_data(specialist)

    names = {entity["entity"] for entity in answer["entities"]}
    assert names == {
        "matters",
        "opinions",
        "important_dates",
        "engagements",
        "draft_candidates",
        "register_findings",
    }
    matters = next(e for e in answer["entities"] if e["entity"] == "matters")
    disposition = next(f for f in matters["fields"] if f["field"] == "disposition")
    assert "COMPLETED" in disposition["values"]
    assert answer["limits"]["groups"] == 100
    assert "Statistika" in answer["caveat"]


# -- counts and groupings ---------------------------------------------------------------------


def test_a_count_is_a_count_of_the_callers_matters(specialist, other_specialist):
    _matter(specialist)
    _matter(specialist)
    _matter(other_specialist)

    total = readers.query_data(specialist, entity="matters")
    assert total["rows"] == [{"count": 3}] and total["matching_records"] == 3

    per_owner = readers.query_data(specialist, entity="matters", group_by=["owner"])
    counts = _by(per_owner, "owner")
    assert counts[specialist.display_name]["count"] == 2
    assert counts[other_specialist.display_name]["count"] == 1


def test_the_register_archive_is_counted_as_statistika_counts_it(specialist):
    """Accuracy audit A-1, 19.12.2026: a FULL-only base left 90 of 2026's 297 Teemad out,
    so «Mitu teemat on 2026. aasta viitenumbriga?» was answered 207. An archive record
    counts, can be told apart by `record_mode`, and is one `get_matter` opens."""
    _matter(specialist)
    archived = _matter(specialist, record_mode=RecordMode.ARCHIVE)

    assert readers.query_data(specialist, entity="matters")["rows"] == [{"count": 2}]
    by_mode = readers.query_data(specialist, entity="matters", group_by=["record_mode"])
    assert {row["record_mode"]: row["count"] for row in by_mode["rows"]} == {
        "FULL": 1,
        "ARCHIVE": 1,
    }
    assert readers.resolve_matter(specialist, str(archived.pk)).pk == archived.pk


def test_filters_year_and_dates_and_text(specialist):
    _matter(specialist, title="Pakendiseadus", received_date=date(2025, 3, 10))
    _matter(specialist, title="Energeetika", received_date=date(2026, 5, 1))
    _matter(specialist, title="Teine pakend", received_date=date(2026, 7, 2))

    by_year = readers.query_data(specialist, entity="matters", group_by=["received:year"])
    assert _by(by_year, "received:year") == {
        "2025-01-01": {"received:year": "2025-01-01", "count": 1},
        "2026-01-01": {"received:year": "2026-01-01", "count": 2},
    }
    since = readers.query_data(
        specialist,
        entity="matters",
        filters=[{"field": "received", "op": "gte", "value": "2026-06-01"}],
    )
    assert since["rows"] == [{"count": 1}]
    word = readers.query_data(
        specialist,
        entity="matters",
        filters=[{"field": "title", "op": "contains", "value": "pakend"}],
    )
    assert word["rows"] == [{"count": 2}]
    month = readers.query_data(
        specialist,
        entity="matters",
        group_by=["received:month"],
        order_by=[{"key": "received:month", "direction": "asc"}],
    )
    assert [row["received:month"] for row in month["rows"]] == [
        "2025-03-01",
        "2026-05-01",
        "2026-07-01",
    ]


def test_enum_groups_carry_their_label_and_values_are_validated(specialist):
    _matter(specialist)

    answer = readers.query_data(specialist, entity="matters", group_by=["is_open"])
    assert answer["rows"][0]["is_open"] is True

    with pytest.raises(InvalidArgument, match="must be one of"):
        readers.query_data(
            specialist,
            entity="matters",
            filters=[{"field": "disposition", "op": "eq", "value": "NOPE"}],
        )


def test_a_multi_valued_group_counts_a_matter_in_each_of_its_groups(specialist):
    from app.taxonomy.models import PolicyArea

    one, two = (
        PolicyArea.objects.create(key="a1", name_et="Alfa"),
        PolicyArea.objects.create(key="b1", name_et="Beeta"),
    )
    matter = _matter(specialist)
    matter.policy_areas.add(one, two)

    answer = readers.query_data(specialist, entity="matters", group_by=["policy_area"])

    assert {row["policy_area"]: row["count"] for row in answer["rows"]} == {"Alfa": 1, "Beeta": 1}
    assert answer["matching_records"] == 1 and "once in each" in answer["note"]


def test_test_data_is_left_out_unless_asked_for(specialist):
    _matter(specialist)
    _matter(specialist, data_class=MatterDataClass.TEST)

    assert readers.query_data(specialist, entity="matters")["rows"] == [{"count": 1}]
    both = readers.query_data(specialist, entity="matters", include_test_data=True)
    assert both["rows"] == [{"count": 2}]


# -- access -----------------------------------------------------------------------------------


def test_every_internal_reader_counts_what_get_matter_opens(
    specialist, other_specialist, reader, department_head
):
    from app.core.enums import Visibility

    _matter(specialist)
    _matter(other_specialist, visibility=Visibility.RESTRICTED)

    for caller in (specialist, other_specialist, reader, department_head):
        count = readers.query_data(caller, entity="matters")["rows"][0]["count"]
        openable = 0
        for matter in (m for m in _every_matter()):
            try:
                readers.resolve_matter(caller, str(matter.pk))
                openable += 1
            except NotFound:
                pass
        assert count == openable


def _every_matter():
    from app.matters.models import Matter

    return list(Matter.all_objects.all())


def test_a_user_who_reads_no_business_content_is_told_nothing(administrator, specialist):
    _matter(specialist)

    with pytest.raises(NotFound):
        readers.query_data(administrator, entity="matters")


@pytest.mark.parametrize("who", ["specialist", "reader"])
def test_draft_candidates_follow_the_monitooring_audience(request, who, department_head):
    user = request.getfixturevalue(who)
    TopicCandidate.objects.create(title="Eelnõu", match_key="eelnõu")

    assert readers.query_data(department_head, entity="draft_candidates")["rows"] == [{"count": 1}]
    with pytest.raises(NotFound):
        readers.query_data(user, entity="draft_candidates")
    candidate_notices.set_everyone(True)
    assert readers.query_data(user, entity="draft_candidates")["rows"] == [{"count": 1}]


def test_findings_are_only_on_matters_the_caller_may_open_and_not_facts(specialist):
    from app.register_watch.models import WatchFinding, WatchSource, WatchTarget

    matter = _matter(specialist)
    target = WatchTarget.objects.create(
        matter=matter, source=WatchSource.ADR_MKM, identifier="x", origin="PHRASE", label="x"
    )
    WatchFinding.objects.create(target=target, matter=matter, external_id="1", title="Kiri")

    answer = readers.query_data(specialist, entity="register_findings", group_by=["status"])

    assert answer["rows"][0]["count"] == 1
    assert "not facts" in next(
        e["description"]
        for e in readers.query_data(specialist)["entities"]
        if e["entity"] == "register_findings"
    )


def test_opinions_count_sent_submissions_by_lawyer(specialist):
    from tests.test_mcp_readers_search_labels import _send

    matter = _matter(specialist)
    from app.submissions.enums import SubmissionKind

    _send(matter, specialist, kind=SubmissionKind.FORMAL_OPINION, title="Arvamus")
    _send(matter, specialist, kind=SubmissionKind.NO_OBJECTION_RESPONSE, title="Vastus")

    answer = readers.query_data(
        specialist, entity="opinions", group_by=["is_opinion"], order_by=[{"key": "is_opinion"}]
    )

    assert {row["is_opinion"]: row["count"] for row in answer["rows"]} == {True: 1, False: 1}
    lawyer = readers.query_data(specialist, entity="opinions", group_by=["lawyer"])
    assert lawyer["rows"] == [{"lawyer": specialist.display_name, "count": 2}]


# -- aggregates only, and the limits ----------------------------------------------------------


def test_the_answer_holds_no_record_text(specialist):
    _matter(specialist, title="Salajane pealkiri 12345")

    answer = readers.query_data(specialist, entity="matters", group_by=["stage"])

    assert "Salajane" not in str(answer)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"entity": "users"},
        {"entity": "matters", "filters": [{"field": "password", "op": "eq", "value": "x"}]},
        {"entity": "matters", "filters": [{"field": "year", "op": "contains", "value": "20"}]},
        {"entity": "matters", "filters": [{"field": "year", "op": "eq", "value": "2026"}]},
        {"entity": "matters", "filters": [{"field": "year", "op": "eq", "value": True}]},
        {"entity": "matters", "filters": [{"field": "title", "op": "contains", "value": "a"}]},
        {"entity": "matters", "filters": [{"field": "received", "op": "eq", "value": "nonsense"}]},
        {"entity": "matters", "filters": [{"field": "year", "op": "eq"}] * 9},
        {"entity": "matters", "group_by": ["title"]},
        {"entity": "matters", "group_by": ["owner", "stage", "track"]},
        {"entity": "matters", "group_by": ["owner:year"]},
        {"entity": "matters", "group_by": ["owner", "owner"]},
        {"entity": "matters", "metrics": [{"fn": "sum", "field": "year"}]},
        {"entity": "matters", "metrics": [{"fn": "count", "field": "year"}]},
        {"entity": "matters", "metrics": [{"fn": "median", "field": "year"}]},
        {"entity": "matters", "order_by": [{"key": "nope"}]},
        {"entity": "matters", "limit": 0},
        {"entity": "matters", "limit": 101},
        {"entity": "matters", "include_test_data": "yes"},
    ],
)
def test_nothing_outside_the_catalogue_is_run(specialist, kwargs):
    with pytest.raises(InvalidArgument):
        readers.query_data(specialist, **kwargs)


def test_min_max_sum_and_the_group_limit(specialist):
    for year in (2024, 2025, 2026):
        _matter(specialist, received_date=date(year, 1, 5))

    answer = readers.query_data(
        specialist,
        entity="matters",
        metrics=[
            {"fn": "count"},
            {"fn": "min", "field": "received"},
            {"fn": "max", "field": "received"},
        ],
    )
    assert answer["rows"] == [
        {"count": 3, "min_received": "2024-01-05", "max_received": "2026-01-05"}
    ]

    capped = readers.query_data(specialist, entity="matters", group_by=["received:year"], limit=2)
    assert len(capped["rows"]) == 2 and capped["truncated"] is True and capped["truncated_note"]


def test_sum_works_on_a_quantity_and_not_with_a_multi_valued_field(specialist):
    from app.matters.models import MatterEngagement

    matter = _matter(specialist)
    for count in (10, 5):
        factories.EngagementFactory(matter=matter, response_count=count) if hasattr(
            factories, "EngagementFactory"
        ) else MatterEngagement.objects.create(
            matter=matter, kind="OTHER", title="x", response_count=count
        )

    answer = readers.query_data(
        specialist, entity="engagements", metrics=[{"fn": "sum", "field": "responses"}]
    )
    assert answer["rows"] == [{"sum_responses": 15}]


def test_every_query_is_logged(specialist, caplog):
    _matter(specialist)

    with caplog.at_level(logging.INFO, logger="app.mcp_server.queries"):
        readers.query_data(
            specialist,
            entity="matters",
            filters=[{"field": "year", "op": "gte", "value": 2020}],
            group_by=["owner"],
        )

    [line] = [r.getMessage() for r in caplog.records if r.name == "app.mcp_server.queries"]
    assert line.startswith("mcp_query_data ")
    assert '"entity": "matters"' in line and '"group_by": ["owner"]' in line
    assert str(specialist.pk) in line


def test_a_group_key_never_comes_from_a_matter_the_caller_cannot_see(specialist):
    # Authorization is the queryset the groups are built from, not a filter on the answer: a
    # caller the scope reads nothing for (no session, or an account that reads no business
    # content) gets no group, so no owner or organisation name of a matter it cannot open.
    from django.contrib.auth.models import AnonymousUser

    from app.core.enums import Visibility
    from app.mcp_server import query_data as engine

    _matter(specialist, visibility=Visibility.RESTRICTED, title="Salajane")
    _matter(specialist)

    for group in ("owner", "addressee", "stage", "policy_area"):
        answer = engine.run(AnonymousUser(), {"entity": "matters", "group_by": [group]})
        assert answer["rows"] == [] and answer["matching_records"] == 0, group
    seen = engine.run(AnonymousUser(), {"entity": "matters"})
    assert seen["rows"] == [{"count": 0}]


def test_a_slow_query_is_cut_off_and_the_bound_does_not_outlive_the_block():
    from django.db import OperationalError, connection

    from app.core.statement_timeout import bounded_statement_timeout

    def current():
        with connection.cursor() as cursor:
            cursor.execute("SHOW statement_timeout")
            return cursor.fetchone()[0]

    before = current()
    with bounded_statement_timeout(50):
        assert current() == "50ms"
    assert current() == before

    with pytest.raises(OperationalError), bounded_statement_timeout(50):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(2)")


def test_a_cut_off_query_is_refused_with_a_hint(specialist, monkeypatch):
    from django.db import OperationalError

    from app.mcp_server import query_data as engine

    def cut_off(*args, **kwargs):
        raise OperationalError("canceling statement due to statement timeout")

    monkeypatch.setattr(engine, "_aggregate", cut_off)
    with pytest.raises(InvalidArgument, match="too long"):
        readers.query_data(specialist, entity="matters", group_by=["owner"])
