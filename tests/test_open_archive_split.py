"""A-08: Osakond and Teemad count open Teemad differently, and now say so.

Osakond (and every work surface) counts open FULL records: work somebody
holds. Teemad's «Avatud» tab also holds open ARCHIVE records, a decade of
imported register rows. Both populations are right for their page; neither is
hidden. Teemad now splits its open count into the two, each part a link that
opens exactly its rows, and Osakond's figure links to exactly the rows it
counts.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.matters.models import MatterDataClass, RecordMode
from tests import factories

pytestmark = pytest.mark.django_db

REGISTER = reverse("matters:matter_list")
OSAKOND = reverse("matters:department")


@pytest.fixture
def world(db):
    work = [factories.MatterFactory(title=f"Töös {n}") for n in range(2)]
    archive = factories.ArchiveMatterFactory(title="Arhiiviteema 2014", is_open=True)
    factories.ArchiveMatterFactory(title="Suletud arhiiviteema", is_open=False)
    return {"work": work, "archive": archive}


def _follow(client, query: str):
    response = client.get(f"{REGISTER}?{query}")
    assert response.status_code == 200
    return response


def test_avatud_says_how_many_are_work_and_how_many_archive_records(signed_in, world):
    response = signed_in.get(REGISTER)

    assert response.context["total"] == 3
    split = response.context["open_archive_split"]
    assert (split["full"], split["archive"]) == (2, 1)
    body = response.content.decode()
    assert "data-open-archive-split" in body
    assert "2 töös" in body
    assert "1 arhiivikirje<" in body


def test_each_part_opens_exactly_the_rows_it_counts(signed_in, world):
    split = signed_in.get(REGISTER).context["open_archive_split"]

    full = _follow(signed_in, split["full_query"])
    assert full.context["total"] == 2
    assert {m.pk for m in full.context["page"].object_list} == {m.pk for m in world["work"]}

    archive = _follow(signed_in, split["archive_query"])
    assert archive.context["total"] == 1
    assert [m.pk for m in archive.context["page"].object_list] == [world["archive"].pk]


def test_the_split_follows_a_search(signed_in, world):
    response = signed_in.get(REGISTER, {"q": "Arhiiviteema"})

    split = response.context["open_archive_split"]
    assert split is not None
    assert (split["full"], split["archive"]) == (0, 1)
    assert "q=Arhiiviteema" in split["archive_query"]
    # A zero part is said, not offered as a link to an empty list.
    body = response.content.decode()
    assert "0 töös" in body
    assert split["full_query"].replace("&", "&amp;") not in body


def test_the_split_follows_a_non_status_filter(signed_in, world):
    area = factories.PolicyAreaFactory()
    world["work"][0].policy_areas.add(area)
    world["archive"].policy_areas.add(area)

    response = signed_in.get(REGISTER, {"valdkond": area.key})

    assert response.context["total"] == 2
    split = response.context["open_archive_split"]
    assert (split["full"], split["archive"]) == (1, 1)
    for query, expected in (
        (split["full_query"], world["work"][0]),
        (split["archive_query"], world["archive"]),
    ):
        assert f"valdkond={area.key}" in query
        rows = _follow(signed_in, query)
        assert [m.pk for m in rows.context["page"].object_list] == [expected.pk]


@pytest.mark.parametrize(
    "params",
    [{"olek": "suletud"}, {"olek": "koik"}, {"liik": RecordMode.FULL.value}],
)
def test_no_split_where_the_view_is_not_the_mixed_open_list(signed_in, world, params):
    assert signed_in.get(REGISTER, params).context["open_archive_split"] is None


def test_no_split_when_nothing_open_is_an_archive_record(signed_in, db):
    factories.MatterFactory(title="Ainult töö")

    assert signed_in.get(REGISTER).context["open_archive_split"] is None


@pytest.mark.parametrize("viewer", ["head", "specialist"])
def test_osakonds_figure_opens_exactly_the_rows_it_counts(client, world, viewer):
    # A TEST Teema is open work Osakond counts (QA-03 / F-09): the link must
    # open it too, not only the REAL rows.
    factories.MatterFactory(title="Testteema", data_class=MatterDataClass.TEST)
    user = factories.DepartmentHeadFactory() if viewer == "head" else factories.UserFactory()
    client.force_login(user)

    page = client.get(OSAKOND)
    assert page.status_code == 200
    department = page.context["page"]
    assert department.open_matters == 3
    assert department.open_test_matters == 1
    link = department.open_matters_url.replace("&", "&amp;")
    assert f'href="{link}"' in page.content.decode()

    rows = client.get(department.open_matters_url)
    assert rows.context["total"] == department.open_matters
    assert rows.context["open_archive_split"] is None
