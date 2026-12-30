"""Ootab otsust → Uudised: a koda.ee article and the Teemad it is about (docs/adr/0283 §9).

KO, 27.12.2026: «Review page should get news aswell»; an article a lawyer added already is
never suggested, and one added while the suggestion waits stops waiting by itself.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pytest
from django.apps import apps
from django.core.management import CommandError, call_command
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from app.ai_helpers import news_match
from app.ai_helpers.enums import ProposalStatus, SuggestionAction
from app.ai_helpers.models import NewsMatch, SuggestionChange
from app.core.errors import DomainError
from app.haldus import waiting
from app.matters.activity import work_sources
from app.matters.closure_services import close_matter
from app.matters.deletion import permanently_delete_matter, plan_matter_deletion
from app.matters.enums import WebsiteOverviewKind, WebsiteOverviewStatus
from app.matters.models import Matter, MatterQuerySet, MatterWebsiteOverview
from app.matters.removal import remove_matter_record
from app.matters.website_overview_services import plan_website_overview, publish_website_overview
from app.workflow.enums import Disposition
from tests import factories
from tests.test_haldus_waiting import HTMX, _confirm, _kind, _list, _press

pytestmark = pytest.mark.django_db

URL = "https://www.koda.ee/et/uudised/pakendiaruandlus-muutub"


@pytest.fixture
def teema(specialist):
    return factories.MatterFactory(owner=specialist, title="Pakendiaruandluse muutmine")


@pytest.fixture
def second(specialist):
    return factories.MatterFactory(owner=specialist, title="Aruandluskoormuse vähendamine")


def _news(*matters: Any, url: str = URL, title: str = "Pakendiaruandlus muutub") -> NewsMatch:
    article = news_match.Article(
        url, title, dt.date(2024, 3, 21), list(matters), "Uudise fail on teema dokumentide hulgas."
    )
    assert news_match.load([article]).added == 1
    return NewsMatch.objects.get(address=news_match.address_key(url))


def _filed(matter: Any) -> list[tuple[Any, ...]]:
    rows = MatterWebsiteOverview.objects.live().filter(matter=matter)
    return list(rows.values_list("url", "title", "published_on", "kind", "status"))


def _by_hand(matter: Any, url: str, actor: Any) -> MatterWebsiteOverview:
    return publish_website_overview(
        overview=plan_website_overview(matter=matter, actor=actor),
        url=url,
        published_on=None,
        actor=actor,
    )


def test_yes_files_the_article_and_take_back_removes_it(signed_in, specialist, teema):
    row = _news(teema)
    page = _list(signed_in, liik="uudised")
    assert "Pakendiaruandlus muutub" in page and ">koda.ee · 21.3.2024" in page and URL in page
    _press(signed_in, specialist, "uudised", row, "jah")
    assert _filed(teema) == [
        (
            URL,
            "Pakendiaruandlus muutub",
            dt.date(2024, 3, 21),
            WebsiteOverviewKind.NEWS,
            WebsiteOverviewStatus.PUBLISHED,
        )
    ]
    made = MatterWebsiteOverview.objects.get(matter=teema)
    row.refresh_from_db()
    assert (row.status, row.decided_by) == (ProposalStatus.ACCEPTED, specialist)
    assert made.published_by == specialist
    _press(signed_in, specialist, "uudised", row, "tagasi")
    row.refresh_from_db()
    assert row.status == ProposalStatus.PENDING and _filed(teema) == []
    _press(signed_in, specialist, "uudised", row, "jah")
    assert len(_filed(teema)) == 1


def test_a_closed_teema_gets_its_article_and_gives_it_back(signed_in, specialist, teema):
    row = _news(teema)
    close_matter(matter=teema, disposition=Disposition.COMPLETED, actor=specialist)
    _press(signed_in, specialist, "uudised", row, "jah")
    assert len(_filed(teema)) == 1
    _press(signed_in, specialist, "uudised", row, "tagasi")
    assert _filed(teema) == []


def test_several_teemad_are_picked_by_hand(signed_in, specialist, teema, second):
    row = _news(teema, second)
    page = _list(signed_in, liik="uudised")
    assert page.count('type="checkbox" name="teema"') == 2 and 'name="rida"' not in page
    said = _press(signed_in, specialist, "uudised", row, "jah").content.decode()
    assert news_match.NO_TEEMA in said and _filed(teema) == _filed(second) == []
    assert "eraldi" in _confirm(signed_in, specialist, "uudised", row).content.decode()
    _press(signed_in, specialist, "uudised", row, "jah", teema=[str(second.pk)])
    assert _filed(teema) == [] and len(_filed(second)) == 1
    _press(signed_in, specialist, "uudised", row, "tagasi")
    _press(signed_in, specialist, "uudised", row, "jah", teema=[str(teema.pk), str(second.pk)])
    assert len(_filed(teema)) == len(_filed(second)) == 1


def test_a_teema_not_offered_is_never_filed_on(signed_in, specialist, teema, second):
    third = factories.MatterFactory(owner=specialist)
    row = _news(teema, second)
    _press(signed_in, specialist, "uudised", row, "jah", teema=[str(third.pk)])
    assert _filed(third) == []


@pytest.mark.parametrize(
    "written",
    [
        URL,
        "http://koda.ee/et/uudised/pakendiaruandlus-muutub/",
        "https://koda.ee/uudised/Pakendiaruandlus-muutub?utm_source=uudiskiri#algus",
    ],
)
def test_an_article_a_lawyer_adds_stops_waiting_by_itself(
    signed_in, specialist, teema, second, written
):
    row = _news(teema)
    seen = waiting.count(specialist, _kind("uudised"))
    added = _by_hand(second, written, specialist)
    assert (seen, waiting.count(specialist, _kind("uudised"))) == (1, 0)
    said = _press(signed_in, specialist, "uudised", row, "jah", nahtud="x").content.decode()
    assert "ei oota enam otsust" in said and _filed(teema) == []
    again = news_match.Article(URL, "Pakendiaruandlus", dt.date(2024, 3, 21), [teema])
    assert news_match.load([again]).filed == 1
    remove_matter_record(
        matter_id=second.pk, kind_key="ulevaade", record_id=added.pk, actor=specialist
    )
    assert waiting.count(specialist, _kind("uudised")) == 1


def test_an_article_filed_elsewhere_meanwhile_is_not_filed_again(specialist, teema, second):
    """The service refuses too, whatever the page in front of the person still shows."""
    row = _news(teema)
    _by_hand(second, URL, specialist)
    with pytest.raises(DomainError, match=news_match.ALREADY):
        news_match.accept(row, actor=specialist, matters=[teema])
    row.refresh_from_db()
    assert _filed(teema) == [] and row.status == ProposalStatus.PENDING


def _links(row: NewsMatch) -> int:
    return NewsMatch.matters.through.objects.filter(newsmatch=row).count()


def test_a_deleted_teema_is_neither_shown_nor_filed_on(signed_in, specialist, teema, second):
    row = _news(teema, second)
    # As the version before this table leaves it: the Teema a tombstone, the link still there.
    Matter.all_objects.filter(pk=second.pk).update(deleted_at=timezone.now(), title="Kustutatud")
    connection.check_constraints()
    assert _links(row) == 2
    page = _list(signed_in, liik="uudised")
    assert "Kustutatud" not in page and 'type="checkbox" name="teema"' not in page
    _press(signed_in, specialist, "uudised", row, "jah")
    assert len(_filed(teema)) == 1 and _filed(second) == []
    news_match.take_back(row, actor=specialist)
    with pytest.raises(DomainError, match=news_match.NO_TEEMA):
        news_match.accept(row, actor=specialist, matters=[second])


def test_deleting_a_teema_for_good_takes_its_link(signed_in, specialist, teema, second):
    row = _news(teema, second)
    head = factories.DepartmentHeadFactory()
    for matter, left in ((second, 1), (teema, 0)):
        digest = plan_matter_deletion(matter).digest
        permanently_delete_matter(matter=matter, actor=head, confirmation=digest)
        assert _links(row) == left
        assert waiting.count(specialist, _kind("uudised")) == left
    assert _list(signed_in, liik="uudised")


def test_yes_tells_nobody_and_keeps_the_articles_own_day(signed_in, specialist, teema):
    """Hundreds are confirmed at once: no notice, no new activity on the day of the press."""
    close_matter(matter=teema, disposition=Disposition.COMPLETED, actor=specialist)
    row = _news(teema)
    tables = list(apps.get_app_config("notifications").get_models())
    before = [m._default_manager.count() for m in tables]
    updated = Matter.objects.get(pk=teema.pk).updated_at
    _press(signed_in, specialist, "uudised", row, "jah")
    assert [m._default_manager.count() for m in tables] == before
    assert Matter.objects.get(pk=teema.pk).updated_at == updated
    sources = work_sources(specialist).overviews.filter(matter=teema)
    assert [one.published_on for one in sources] == [dt.date(2024, 3, 21)]


def test_take_back_never_removes_an_article_somebody_changed(signed_in, specialist, teema):
    row = _news(teema)
    _press(signed_in, specialist, "uudised", row, "jah")
    MatterWebsiteOverview.objects.filter(matter=teema).update(title="Parem pealkiri")
    said = _press(signed_in, specialist, "uudised", row, "tagasi").content.decode()
    assert "vahepeal muudetud" in said and len(_filed(teema)) == 1


def test_edit_moves_the_article_to_the_teema_that_was_named(signed_in, specialist, teema, second):
    row = _news(teema)
    url = reverse("haldus:waiting_row", kwargs={"kind": "uudised", "pk": row.pk})
    assert 'name="teema"' in signed_in.get(url, {"muuda": "1"}).content.decode()
    said = _press(signed_in, specialist, "uudised", row, "salvesta", teema="midagi muud")
    assert waiting.NOT_LISTED in said.content.decode()
    named = f"{second.display_reference} {second.title}".strip()
    offered = signed_in.get(
        reverse("haldus:waiting_teemad"), {"teema": "Aruandluskoormuse"}, **HTMX
    )
    assert named in offered.content.decode()
    _press(signed_in, specialist, "uudised", row, "salvesta", teema=named)
    row.refresh_from_db()
    assert list(row.matters.all()) == [second] and row.status == ProposalStatus.PENDING
    assert SuggestionChange.objects.get(item=row.pk).action == SuggestionAction.EDIT
    assert "Muudetud, ootab otsust" in _list(signed_in, liik="uudised")
    _press(signed_in, specialist, "uudised", row, "jah")
    assert _filed(teema) == [] and len(_filed(second)) == 1


def test_no_and_not_sure_file_nothing(signed_in, specialist, teema):
    row = _news(teema)
    _press(signed_in, specialist, "uudised", row, "pole-kindel")
    assert row.title in _list(signed_in, liik="uudised", olek="pole-kindel")
    _press(signed_in, specialist, "uudised", row, "ei")
    row.refresh_from_db()
    assert row.status == ProposalStatus.DISMISSED and _filed(teema) == []
    same = news_match.Article(URL, "Uuesti", dt.date(2024, 3, 21), [teema])
    assert news_match.load([same]).known == 1


def test_the_lawyer_filter_lists_an_article_once(signed_in, specialist, teema, second):
    _news(teema, second)
    page = _list(signed_in, liik="uudised", jurist=str(specialist.pk), aasta="2024")
    assert page.count('class="dec__row"') == 1


def test_a_teema_the_reader_may_not_open_hides_the_whole_row(
    specialist, administrator, teema, second, monkeypatch
):
    _news(teema, second)
    assert waiting.count(specialist, _kind("uudised")) == 1
    assert waiting.count(administrator, _kind("uudised")) == 0
    seen = MatterQuerySet.visible_to
    monkeypatch.setattr(
        MatterQuerySet, "visible_to", lambda self, user: seen(self, user).exclude(pk=second.pk)
    )
    assert waiting.count(specialist, _kind("uudised")) == 0


def test_only_a_writer_is_offered_teemad(client, reader, teema):
    client.force_login(reader)
    assert client.get(reverse("haldus:waiting_teemad"), {"teema": "Pakendi"}).status_code == 404


def test_the_file_is_loaded_whole_or_not_at_all(tmp_path, teema, capsys):
    good = {
        "url": URL,
        "title": "Pakendiaruandlus muutub",
        "published_on": "2024-03-21",
        "matters": [str(teema.pk)],
        "reason": "Sama fail.",
    }
    path = tmp_path / "uudised.json"
    for bad in (
        {**good, "url": "https://example.org/uudis"},
        {**good, "matters": []},
        {**good, "matters": ["00000000-0000-0000-0000-000000000000"]},
        {**good, "published_on": "eile"},
        {**good, "title": ""},
    ):
        path.write_text(json.dumps([good, bad]), "utf-8")
        with pytest.raises(CommandError):
            call_command("load_news_matches", str(path))
    path.write_text(json.dumps([good]), "utf-8")
    call_command("load_news_matches", str(path), "--dry-run")
    assert not NewsMatch.objects.exists()
    call_command("load_news_matches", str(path))
    call_command("load_news_matches", str(path))
    assert NewsMatch.objects.count() == 1
    assert "varem_pakutud=1" in capsys.readouterr().out


def _saved(client: Any, user: Any, row: Any, **post: Any) -> str:
    return _press(client, user, "uudised", row, "salvesta", **post).content.decode()


def test_edit_keeps_every_suggested_teema_until_one_is_left_out(
    signed_in, specialist, teema, second
):
    third = factories.MatterFactory(owner=specialist, title="Kolmas teema")
    row = _news(teema, second)
    url = reverse("haldus:waiting_row", kwargs={"kind": "uudised", "pk": row.pk})
    form = signed_in.get(url, {"muuda": "1"}).content.decode()
    assert form.count('name="alles"') == 2 and " required" not in form
    both = [str(teema.pk), str(second.pk)]
    _saved(signed_in, specialist, row, alles=both, teema="")
    assert set(row.matters.all()) == {teema, second}
    assert not SuggestionChange.objects.filter(item=row.pk).exists()
    named = f"{third.display_reference} {third.title}".strip()
    _saved(signed_in, specialist, row, alles=[both[0]], teema=named)
    assert set(row.matters.all()) == {teema, third}
    said = _saved(signed_in, specialist, row, teema="")
    assert news_match.NO_TEEMA in said and set(row.matters.all()) == {teema, third}


def test_a_refused_teema_name_stays_in_the_field(signed_in, specialist, teema, second):
    row = _news(teema, second)
    said = _saved(signed_in, specialist, row, alles=[str(second.pk)], teema="midagi muud")
    assert waiting.NOT_LISTED in said and 'value="midagi muud"' in said
    assert f'name="alles" value="{second.pk}" checked' in said
    assert f'name="alles" value="{teema.pk}">' in said


def _delete(matter: Any) -> None:
    permanently_delete_matter(
        matter=matter,
        actor=factories.DepartmentHeadFactory(),
        confirmation=plan_matter_deletion(matter).digest,
    )


def test_take_back_works_after_one_of_the_teemad_was_deleted(signed_in, specialist, teema, second):
    row = _news(teema, second)
    _press(signed_in, specialist, "uudised", row, "jah", teema=[str(teema.pk), str(second.pk)])
    _delete(second)
    _press(signed_in, specialist, "uudised", row, "tagasi")
    row.refresh_from_db()
    assert row.status == ProposalStatus.PENDING and _filed(teema) == []


def test_the_reason_goes_with_the_last_teema(teema, second):
    row = _news(teema, second)
    _delete(second)
    row.refresh_from_db()
    assert row.reason
    _delete(teema)
    row.refresh_from_db()
    assert row.reason == ""
