"""A former colleague's kept name groups their Teemad, instead of «Määramata»."""

from __future__ import annotations

from datetime import date
from urllib.parse import parse_qsl, urlparse

import pytest
from django.urls import reverse

from app.reporting import metric_catalogue as keys
from app.reporting.context import from_params
from app.reporting.opinion_views import figures_for
from app.reporting.opinions import NO_OWNER_KEY
from app.reporting.selectors import responsibility
from app.reporting.services import compute
from tests import factories
from tests.test_statistika_credited_opinions import _imported

pytestmark = pytest.mark.django_db

NAME = "Endine Ene"


def test_the_kept_name_comes_after_the_register_and_the_owner() -> None:
    assert responsibility.label_for("Mari Ajalooline", "Praegune Peeter", NAME) == "Mari Ajalooline"
    assert responsibility.label_for("", "Praegune Peeter", NAME) == "Praegune Peeter"
    assert responsibility.label_for(None, None, f" {NAME} ") == NAME
    assert responsibility.label_for(None, None, "") == responsibility.UNASSIGNED_LABEL


def test_a_former_colleagues_teemad_stand_under_their_name(department_head):
    factories.MatterFactory(owner=None, former_owner_name=NAME, reporting_year=2025)
    factories.MatterFactory(owner=None, former_owner_name="", reporting_year=2025)
    context = from_params(department_head, {"periood": "koik"})

    result = compute(keys.MATTERS_BY_RESPONSIBILITY, context)
    assert {s.label: s.value for s in result.segments} == {
        NAME: 1,
        responsibility.UNASSIGNED_LABEL: 1,
    }
    matrix = compute(keys.MATTERS_BY_YEAR_AND_RESPONSIBILITY, context).matrix
    assert matrix is not None
    assert matrix.columns == (NAME, responsibility.UNASSIGNED_LABEL)
    assert matrix.column_totals == (1, 1)


def _total(client, url: str) -> int:
    parsed = urlparse(url)
    response = client.get(parsed.path, dict(parse_qsl(parsed.query)))
    assert response.status_code == 200
    return response.context["total"]


def _teemad() -> None:
    """Two of a former colleague's, one of nobody's and one of a colleague's."""
    owner = factories.UserFactory(display_name="Praegune Peeter")
    for index, fields in enumerate(
        (
            {"owner": None, "former_owner_name": NAME},
            {"owner": None, "former_owner_name": NAME},
            {"owner": None},
            {"owner": owner},
        ),
        start=1,
    ):
        matter = factories.MatterFactory(
            reporting_year=2025,
            reference_year=2025,
            reference_number=index,
            received_date=date(2025, 2, index),
            **fields,
        )
        _imported(matter, date(2025, 3, index))


@pytest.mark.parametrize(
    "key", [keys.MATTERS_BY_RESPONSIBILITY, keys.ACTIVE_FULL_MATTERS_BY_RESPONSIBILITY]
)
def test_the_split_by_person_opens_the_whole_list_and_no_name_opens_another(
    client, department_head, key
):
    _teemad()
    client.force_login(department_head)
    result = compute(key, from_params(department_head, {"periood": "koik"}))
    counts = {segment.label: segment.value for segment in result.segments}
    assert (counts[NAME], counts[responsibility.UNASSIGNED_LABEL]) == (2, 1)
    # The register has no filter for a kept name, so no name is a link.
    assert [segment.url for segment in result.segments] == [""] * 3
    assert _total(client, result.drillthrough_url) == result.value == sum(counts.values())


@pytest.mark.parametrize(
    "key",
    [
        keys.MATTERS_BY_YEAR_AND_RESPONSIBILITY,
        keys.NEW_NATIVE_MATTERS_BY_RESPONSIBILITY_MONTH,
    ],
)
def test_a_table_by_person_has_no_links(department_head, key):
    _teemad()
    result = compute(key, from_params(department_head, {"periood": "2025"}))
    assert result.matrix is not None
    assert dict(zip(result.matrix.columns, result.matrix.column_totals, strict=True)) == {
        NAME: 2,
        "Praegune Peeter": 1,
        responsibility.UNASSIGNED_LABEL: 1,
    }
    assert not result.drillthrough_url
    assert not any(cell.url for row in result.matrix.rows for cell in row.cells)


def test_the_lists_that_do_open_by_person_are_as_long_as_their_numbers(client, department_head):
    _teemad()
    client.force_login(department_head)
    # Teemad by today's owner: the kept name has no account, so it is in «no owner».
    by_owner = compute(keys.MATTERS_BY_OWNER, from_params(department_head, {"periood": "koik"}))
    assert sorted(segment.value for segment in by_owner.segments) == [1, 3]
    for segment in by_owner.segments:
        assert _total(client, segment.url) == segment.value, segment.label
    # Sent opinions: the former colleague and nobody each open their own list.
    year = {"periood": "aasta", "aasta": "2025"}
    rows = {row.key: row.count for row in figures_for(department_head, year).summary.owners}
    assert (rows[f"n:{NAME.casefold()}"], rows[NO_OWNER_KEY]) == (2, 1)
    for person, number in rows.items():
        response = client.get(reverse("reporting:opinion_rows"), {**year, "jurist": person})
        assert response.context["total"] == number, person
