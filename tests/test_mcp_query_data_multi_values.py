"""`query_data` filters on a multi-valued field test the record, not one joined row (A-14).

The audit of 10 December 2026 found that a matter tagged X and Y survived «tag ne X»: the
relation was joined into the query and the negation was applied to each joined row, so the Y row
kept the matter. The same join made «tag eq X» and «tag eq Y» unsatisfiable together.

Held here, for every multi-valued field of the catalogue (matter tag, policy area and sender;
opinion recipient and policy area) and four records, one with no values, one with X, one with Y
and one with both:

* the exact records each operator keeps (eq, ne, in, is_null, contains), alone and combined;
* a grouping over a negated filter counts only the records the filter kept;
* joins on another multi-valued field (rows repeated per value) change no count.

Membership is read through a single-valued field each record has its own value of (the matter's
reference year), because the tool answers aggregates and never record identities.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from app.mcp_server import readers
from tests import factories

pytestmark = pytest.mark.django_db

NONE, ONLY_X, ONLY_Y, BOTH = 2001, 2002, 2003, 2004
EVERY = {NONE, ONLY_X, ONLY_Y, BOTH}


@dataclass(frozen=True)
class Relation:
    entity: str
    field: str
    year_field: str
    #: Makes value objects named X and Y and returns ``attach(record, values)``.
    build: Callable[[], tuple[str, str, Callable[[Any, list[Any]], None], list[Any], list[Any]]]
    #: Makes one record whose year is ``year``; returns the object values are attached to.
    record: Callable[[Any, int], Any]


def _matter(owner: Any, year: int) -> Any:
    return factories.MatterFactory(owner=owner, reference_year=year, received_date=None)


def _sent_opinion(owner: Any, year: int) -> Any:
    from app.submissions.enums import SubmissionKind
    from tests.test_mcp_readers_search_labels import _send

    matter = _matter(owner, year)
    submission = _send(matter, owner, kind=SubmissionKind.FORMAL_OPINION, title=f"Arvamus {year}")
    submission.recipients.clear()  # _send addresses a ministry; the test decides the recipients
    return submission


def _tags() -> Any:
    x, y = factories.TagFactory(name_et="Silt X"), factories.TagFactory(name_et="Silt Y")
    return "Silt X", "Silt Y", lambda matter, values: matter.tags.add(*values), [x], [y]


def _areas() -> Any:
    x = factories.PolicyAreaFactory(name_et="Valdkond X")
    y = factories.PolicyAreaFactory(name_et="Valdkond Y")
    return (
        "Valdkond X",
        "Valdkond Y",
        lambda matter, values: matter.policy_areas.add(*values),
        [x],
        [y],
    )


def _senders() -> Any:
    x = factories.OrganisationFactory(name="Saatja X")
    y = factories.OrganisationFactory(name="Saatja Y")
    return (
        "Saatja X",
        "Saatja Y",
        lambda matter, values: matter.source_organisations.add(*values),
        [x],
        [y],
    )


def _recipients() -> Any:
    x = factories.OrganisationFactory(name="Adressaat X")
    y = factories.OrganisationFactory(name="Adressaat Y")
    return (
        "Adressaat X",
        "Adressaat Y",
        lambda submission, values: submission.recipients.add(*values),
        [x],
        [y],
    )


def _opinion_areas() -> Any:
    x = factories.PolicyAreaFactory(name_et="Valdkond X")
    y = factories.PolicyAreaFactory(name_et="Valdkond Y")
    return (
        "Valdkond X",
        "Valdkond Y",
        lambda submission, values: submission.matter.policy_areas.add(*values),
        [x],
        [y],
    )


RELATIONS = [
    Relation("matters", "tag", "year", _tags, _matter),
    Relation("matters", "policy_area", "year", _areas, _matter),
    Relation("matters", "sender", "year", _senders, _matter),
    Relation("opinions", "recipient", "matter_year", _recipients, _sent_opinion),
    Relation("opinions", "policy_area", "matter_year", _opinion_areas, _sent_opinion),
]


@pytest.fixture(params=RELATIONS, ids=lambda r: f"{r.entity}.{r.field}")
def world(request, specialist):
    relation: Relation = request.param
    x, y, attach, xs, ys = relation.build()
    records = {year: relation.record(specialist, year) for year in sorted(EVERY)}
    attach(records[ONLY_X], xs)
    attach(records[ONLY_Y], ys)
    attach(records[BOTH], xs + ys)
    return relation, specialist, x, y


def _years(relation: Relation, user: Any, *filters: dict[str, Any]) -> set[int]:
    answer = readers.query_data(
        user,
        entity=relation.entity,
        filters=list(filters),
        group_by=[relation.year_field],
        include_test_data=True,
    )
    years = {row[relation.year_field] for row in answer["rows"]}
    assert all(row["count"] == 1 for row in answer["rows"]), answer["rows"]
    assert answer["matching_records"] == len(years)
    return years


def _f(relation: Relation, op: str, value: Any) -> dict[str, Any]:
    return {"field": relation.field, "op": op, "value": value}


def test_each_operator_keeps_exactly_its_records(world):
    relation, user, x, y = world

    assert _years(relation, user) == EVERY
    assert _years(relation, user, _f(relation, "eq", x)) == {ONLY_X, BOTH}
    assert _years(relation, user, _f(relation, "ne", x)) == {NONE, ONLY_Y}
    assert _years(relation, user, _f(relation, "in", [x])) == {ONLY_X, BOTH}
    assert _years(relation, user, _f(relation, "in", [x, y])) == {ONLY_X, ONLY_Y, BOTH}
    assert _years(relation, user, _f(relation, "is_null", True)) == {NONE}
    assert _years(relation, user, _f(relation, "is_null", False)) == {ONLY_X, ONLY_Y, BOTH}
    assert _years(relation, user, _f(relation, "contains", x[-3:])) == {ONLY_X, BOTH}


def test_two_filters_on_one_relation_each_test_the_record(world):
    relation, user, x, y = world

    assert _years(relation, user, _f(relation, "eq", x), _f(relation, "eq", y)) == {BOTH}
    assert _years(relation, user, _f(relation, "eq", x), _f(relation, "ne", y)) == {ONLY_X}
    assert _years(relation, user, _f(relation, "ne", x), _f(relation, "ne", y)) == {NONE}
    assert _years(relation, user, _f(relation, "ne", x), _f(relation, "is_null", False)) == {ONLY_Y}


def test_a_grouping_over_a_negated_filter_counts_only_the_kept_records(world):
    relation, user, x, y = world

    answer = readers.query_data(
        user,
        entity=relation.entity,
        filters=[_f(relation, "ne", x)],
        group_by=[relation.field],
        include_test_data=True,
    )

    # Kept: the record with no values (a None group) and the one with Y only. The X+Y record
    # is out, so it neither adds to Y nor brings an X group back.
    assert {row[relation.field]: row["count"] for row in answer["rows"]} == {None: 1, y: 1}
    assert answer["matching_records"] == 2

    positive = readers.query_data(
        user,
        entity=relation.entity,
        filters=[_f(relation, "eq", x)],
        group_by=[relation.field],
        include_test_data=True,
    )
    # A positive filter keeps X and X+Y; grouping still shows all of their values.
    assert {row[relation.field]: row["count"] for row in positive["rows"]} == {x: 2, y: 1}
    assert positive["matching_records"] == 2


def test_rows_repeated_by_another_relation_change_no_count(specialist):
    tag_x, tag_y = factories.TagFactory(name_et="Silt X"), factories.TagFactory(name_et="Silt Y")
    areas = [factories.PolicyAreaFactory(name_et=f"Valdkond {n}") for n in range(3)]
    senders = [factories.OrganisationFactory(name=f"Saatja {n}") for n in range(2)]
    both = _matter(specialist, BOTH)
    both.tags.add(tag_x, tag_y)
    both.policy_areas.add(*areas)
    both.source_organisations.add(*senders)
    only_y = _matter(specialist, ONLY_Y)
    only_y.tags.add(tag_y)
    only_y.policy_areas.add(*areas)

    def ask(**spec: Any) -> dict[str, Any]:
        return readers.query_data(specialist, entity="matters", include_test_data=True, **spec)

    negated = [{"field": "tag", "op": "ne", "value": "Silt X"}]
    assert ask(filters=negated)["rows"] == [{"count": 1}]
    by_area = ask(filters=negated, group_by=["policy_area"])
    assert {row["policy_area"]: row["count"] for row in by_area["rows"]} == {
        "Valdkond 0": 1,
        "Valdkond 1": 1,
        "Valdkond 2": 1,
    }
    mixed = [
        {"field": "tag", "op": "eq", "value": "Silt Y"},
        {"field": "sender", "op": "is_null", "value": False},
        {"field": "policy_area", "op": "ne", "value": "Valdkond 9"},
    ]
    assert ask(filters=mixed)["rows"] == [{"count": 1}]
    assert ask(filters=mixed, group_by=["year"])["rows"] == [{"year": BOTH, "count": 1}]
    distinct = ask(
        filters=[{"field": "tag", "op": "eq", "value": "Silt Y"}],
        metrics=[{"fn": "count"}, {"fn": "count_distinct", "field": "sender"}],
    )
    assert distinct["rows"] == [{"count": 2, "count_distinct_sender": 2}]


def test_the_catalogue_says_how_a_multi_valued_filter_reads(specialist):
    entities = {e["entity"]: e for e in readers.query_data(specialist)["entities"]}

    for name in ("matters", "opinions"):
        assert "tests the whole record" in entities[name]["note"]
