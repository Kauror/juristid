"""Two people on `Muuda teemat`: a save changes only what its person changed
(`app.matters.edit_merge`, owner 22.12.2026)."""

from __future__ import annotations

import datetime as dt
import re
from html import unescape

import pytest
from django.urls import reverse

from app.matters.services import (
    MATTER_EDIT_CONFLICT,
    assign_matter,
    correct_procedural_link,
    record_procedural_link,
    set_brief_summary,
    set_legal_instruments,
    set_matter_dates,
    set_matter_title,
    set_organisations,
    set_policy_area_other,
    set_policy_areas,
)
from app.taxonomy.models import LegalInstrumentType, PolicyArea
from tests import factories

pytestmark = pytest.mark.django_db

LINK = "https://eelnoud.valitsus.ee/main/mount/docList/synthetic-1"


def _url(matter) -> str:
    return reverse("matters:matter_edit", kwargs={"pk": matter.pk})


def _opened(client, matter) -> dict:
    """The page as the browser would post it back untouched."""
    form = client.get(_url(matter)).context["form"]
    link_form = client.get(_url(matter)).context["procedural_link_form"]
    page: dict = {}
    for bound_form in (form, link_form):
        for bound in bound_form:
            value = bound.value()
            if value in (None, "", False, []):
                if bound.name in ("title", "brief_summary", "aliases", "url", "revision", "track"):
                    page[bound.html_name] = ""
                continue
            if value is True:
                page[bound.html_name] = "on"
            elif isinstance(value, (list, tuple)):
                page[bound.html_name] = (
                    "\n".join(value) if bound.name == "aliases" else [str(v) for v in value]
                )
            elif isinstance(value, dt.date):
                page[bound.html_name] = value.strftime("%d.%m.%Y")
            else:
                page[bound.html_name] = str(value)
    return page


def _from_body(response, name: str) -> str:
    tag = re.search(rf'<input[^>]*name="{name}"[^>]*>', response.content.decode())
    assert tag is not None
    found = re.search(r'value="([^"]*)"', tag.group(0))
    return unescape(found.group(1)) if found else ""


@pytest.fixture
def full(specialist):
    matter = factories.MatterFactory(
        owner=specialist, received_date=dt.date(2026, 11, 2), title="Algne pealkiri"
    )
    set_brief_summary(matter=matter, value="Algne kokkuvõte.", actor=specialist)
    set_policy_areas(
        matter=matter, policy_areas=list(PolicyArea.objects.all()[:2]), actor=specialist
    )
    matter.refresh_from_db()
    return matter


def test_an_untouched_page_saves_and_writes_nothing(signed_in, full):
    before = full.updated_at
    assert signed_in.post(_url(full), _opened(signed_in, full)).status_code == 302
    full.refresh_from_db()
    assert full.updated_at == before


def test_a_correction_from_an_older_page_keeps_the_hand_over(
    signed_in, full, specialist, other_specialist
):
    """The bug: the second press gave the Teema back to its former owner."""
    page = _opened(signed_in, full)
    assign_matter(matter=full, owner=other_specialist, actor=specialist)

    response = signed_in.post(_url(full), {**page, "brief_summary": "Parandatud."})

    assert response.status_code == 302
    full.refresh_from_db()
    assert full.owner_id == other_specialist.pk
    assert full.brief_summary == "Parandatud."


def test_every_answer_somebody_else_changed_stands(signed_in, full, specialist, other_specialist):
    page = _opened(signed_in, full)
    ministry = factories.OrganisationFactory()
    area = PolicyArea.objects.all()[3]
    act = LegalInstrumentType.objects.filter(is_active=True).first()
    set_matter_title(matter=full, value="Kolleegi pealkiri", actor=other_specialist)
    set_organisations(matter=full, source_organisations=[ministry], actor=other_specialist)
    set_policy_areas(matter=full, policy_areas=[area], actor=other_specialist)
    set_policy_area_other(matter=full, value="Kosmos", actor=other_specialist)
    set_legal_instruments(matter=full, legal_instruments=[act], actor=other_specialist)
    set_matter_dates(matter=full, received_date=dt.date(2026, 11, 5), actor=other_specialist)

    response = signed_in.post(_url(full), {**page, "brief_summary": "Parandatud."})

    assert response.status_code == 302
    full.refresh_from_db()
    assert full.title == "Kolleegi pealkiri"
    assert full.received_date == dt.date(2026, 11, 5)
    assert list(full.source_organisations.all()) == [ministry]
    assert list(full.policy_areas.all()) == [area]
    assert full.policy_area_other == "Kosmos"
    assert list(full.legal_instruments.all()) == [act]
    assert full.brief_summary == "Parandatud."


def test_the_warning_names_only_what_both_changed(signed_in, full, specialist, other_specialist):
    page = _opened(signed_in, full)
    assign_matter(matter=full, owner=other_specialist, actor=specialist)
    set_brief_summary(matter=full, value="Kolleegi tekst.", actor=other_specialist)

    refused = signed_in.post(
        _url(full), {**page, "brief_summary": "Minu tekst.", "title": "Minu pealkiri"}
    )

    assert refused.status_code == 409
    assert MATTER_EDIT_CONFLICT in refused.content.decode()
    changes = refused.context["conflict_changes"]
    assert [change["label"] for change in changes] == ["Lühikokkuvõte"]
    assert changes[0]["current"] == "Kolleegi tekst."
    assert changes[0]["submitted"] == "Minu tekst."
    full.refresh_from_db()
    assert full.brief_summary == "Kolleegi tekst." and full.title == "Algne pealkiri"

    # The page now holds the colleague's owner, so the second press keeps it.
    form = refused.context["form"]
    assert form["owner"].value() == str(other_specialist.pk)
    again = signed_in.post(
        _url(full),
        {
            **page,
            "owner": form["owner"].value(),
            "brief_summary": "Minu tekst.",
            "title": "Minu pealkiri",
            "revision": _from_body(refused, "revision"),
            "base": _from_body(refused, "base"),
        },
    )
    assert again.status_code == 302
    full.refresh_from_db()
    assert full.owner_id == other_specialist.pk
    assert (full.brief_summary, full.title) == ("Minu tekst.", "Minu pealkiri")


def test_the_same_change_twice_is_no_question(signed_in, full, other_specialist):
    page = _opened(signed_in, full)
    set_matter_title(matter=full, value="Ühine pealkiri", actor=other_specialist)

    assert signed_in.post(_url(full), {**page, "title": "Ühine pealkiri"}).status_code == 302


def test_a_date_somebody_else_moved_is_not_judged_against_the_old_page(
    signed_in, full, other_specialist
):
    """The page's old arrival is not weighed against the new deadline, or the reverse."""
    page = _opened(signed_in, full)
    set_matter_dates(matter=full, received_date=dt.date(2026, 11, 20), actor=other_specialist)

    response = signed_in.post(_url(full), {**page, "title": "Minu pealkiri"})

    assert response.status_code == 302
    full.refresh_from_db()
    assert full.received_date == dt.date(2026, 11, 20)


def test_a_link_somebody_else_corrected_or_removed_stands(signed_in, full, specialist):
    from app.matters.removal import remove_matter_record

    link = record_procedural_link(matter=full, kind="OTHER", url=LINK, actor=specialist)
    page = _opened(signed_in, full)
    correct_procedural_link(link=link, kind=link.kind, url=LINK + "0", actor=specialist)
    assert signed_in.post(_url(full), {**page, "title": "Üks"}).status_code == 302
    link.refresh_from_db()
    assert link.url == LINK + "0"

    page = _opened(signed_in, full)
    remove_matter_record(
        matter_id=full.pk, kind_key="menetluslink", record_id=link.pk, actor=specialist
    )
    assert signed_in.post(_url(full), {**page, "title": "Kaks"}).status_code == 302
    full.refresh_from_db()
    assert full.title == "Kaks"
    assert not full.procedural_links.filter(removed_at__isnull=True).exists()


def test_a_changed_base_is_no_base(signed_in, full, specialist, other_specialist):
    """A page without a readable base is refused whole, as before."""
    page = _opened(signed_in, full)
    assign_matter(matter=full, owner=other_specialist, actor=specialist)

    response = signed_in.post(_url(full), {**page, "base": page["base"] + "x", "title": "Minu"})

    assert response.status_code == 409
    full.refresh_from_db()
    assert full.owner_id == other_specialist.pk and full.title == "Algne pealkiri"
