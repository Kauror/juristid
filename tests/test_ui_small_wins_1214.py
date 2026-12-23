"""Small interface fixes the owner picked on 14.12.2026.

* A shortened row text shows in full on hover (static/js/ux.js, «A shortened text
  shows in full on hover»).
* «Vastutajata · 0» is not shown: a warning chip at zero is a warning about nothing.
* «Tühista» beside the ✕ on an Oluline tähtaeg names what it does and says how it
  differs from deleting.
* Monitooring «Seo» finds a Teema by a few letters of its title, and one click on
  a match links the draft.
* «Tugev», «Võimalik» and the other grades say on hover what they mean.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from app.matters.closure_services import close_matter
from app.matters.register_filters import saved_views
from app.register_watch import candidate_views
from app.register_watch.models import (
    AGENDA_STRENGTH_TIPS,
    CANDIDATE_STRENGTH_TIPS,
    CandidateStatus,
    Strength,
)
from tests import factories
from tests.test_new_topics import _candidate, _signed_in

pytestmark = pytest.mark.django_db

UX_JS = Path(settings.BASE_DIR) / "static" / "js" / "ux.js"


# -- full text on hover ----------------------------------------------------------------


def test_a_cut_text_offers_its_whole_text_only_when_it_is_cut() -> None:
    """Decided by the CSS that cuts it, so any list gets it without a template change."""
    script = UX_JS.read_text(encoding="utf-8")
    assert 'style.textOverflow === "ellipsis"' in script
    assert "element.scrollWidth > element.clientWidth + 1" in script
    assert 'element.hasAttribute("title")' in script, "an element's own title wins"
    assert "showInstantTip(clipped.owner, clipped.text)" in script


# -- «Vastutajata · 0» -----------------------------------------------------------------


def test_the_unowned_chip_is_left_out_at_zero_and_shown_when_there_is_one(specialist) -> None:
    today = timezone.localdate()
    factories.MatterFactory(owner=specialist, title="Minu oma")

    keys = [view.key for view in saved_views(specialist, {}, today=today)]
    assert "vastutajata" not in keys
    assert {"minu", "kuu", "osakond"} <= set(keys)

    factories.MatterFactory(owner=None, title="Kellegi oma")
    shown = {view.key: view for view in saved_views(specialist, {}, today=today)}
    assert shown["vastutajata"].count == 1


def test_the_unowned_chip_stays_while_it_is_the_list_being_read(specialist) -> None:
    """The chip that names the current list never vanishes from under it."""
    from app.matters import selectors

    today = timezone.localdate()
    params = {"olek": "avatud", "vastutaja": selectors.MISSING}
    views = {view.key: view for view in saved_views(specialist, params, today=today)}
    assert views["vastutajata"].active and views["vastutajata"].count == 0


def test_the_register_page_draws_no_zero_unowned_chip(client, specialist) -> None:
    factories.MatterFactory(owner=specialist, title="Minu oma")
    client.force_login(specialist)
    body = client.get(reverse("matters:matter_list")).content.decode()
    assert "Vastutajata · 0" not in body
    assert "Kogu osakond ·" in body


# -- «Tühista tähtaeg» -----------------------------------------------------------------


def test_cancelling_a_milestone_is_named_apart_from_deleting_it() -> None:
    template = (
        Path(settings.BASE_DIR) / "templates" / "matters" / "partials" / "timeline_items.html"
    ).read_text(encoding="utf-8")
    assert ">Tühista tähtaeg</a>" in template
    assert ">Tühista</a>" not in template
    assert "jääb «Tegevustesse» alles" in template and "✕ kustutab kirje" in template


# -- Monitooring «Seo» by title --------------------------------------------------------


def _closed(title: str):
    matter = factories.MatterFactory(title=title)
    close_matter(matter=matter, disposition="COMPLETED", actor=factories.UserFactory())
    matter.refresh_from_db()
    return matter


def test_a_few_letters_of_the_title_list_the_open_teemad(department_head) -> None:
    wanted = factories.MatterFactory(title="Pakendiseaduse muutmise eelnõu")
    _closed("Pakendiseaduse vana arutelu")
    factories.MatterFactory(title="Töölepingu seaduse muutmine")
    client = _signed_in(department_head)
    url = reverse("register_watch:candidate_teema_choices")

    body = client.get(url, {"teema": "pakendi"}).content.decode()
    assert f'name="seo_teema" value="{wanted.pk}"' in body
    assert "Pakendiseaduse vana arutelu" not in body, "a closed Teema cannot be linked"
    assert "Töölepingu" not in body

    assert client.get(url, {"teema": "pa"}).content.decode().strip() == "", "nothing asked yet"
    assert (
        "Sellist avatud teemat ei leitud." in client.get(url, {"teema": "xyzzyq"}).content.decode()
    )


def test_the_list_never_offers_a_teema_this_person_may_not_open() -> None:
    """The search's own boundary: a Piiratud Teema stays out for those who may not open it.

    Since docs/adr/0181 every lawyer reads Piiratud; the administrator without a
    grant is the reader who may not.
    """
    from app.core.enums import Visibility

    factories.MatterFactory(
        title="Pakendiseaduse salajane",
        owner=factories.UserFactory(),
        visibility=Visibility.RESTRICTED,
    )
    found = candidate_views.teema_choices_for(factories.AdministratorFactory(), "pakendiseaduse")
    assert found == []


def test_choices_are_for_those_who_decide(reader) -> None:
    response = _signed_in(reader).get(
        reverse("register_watch:candidate_teema_choices"), {"teema": "pakendi"}
    )
    assert response.status_code in (403, 404)


def test_one_click_on_a_match_links_the_draft(department_head) -> None:
    matter = factories.MatterFactory(title="Pakendiseaduse muutmise eelnõu")
    candidate = _candidate()
    response = _signed_in(department_head).post(
        reverse("register_watch:candidate_decide", kwargs={"pk": candidate.pk}),
        {"seo_teema": str(matter.pk), "teema": "pakendi"},
    )
    assert response.status_code == 302
    candidate.refresh_from_db()
    assert candidate.status == CandidateStatus.ATTACHED
    assert candidate.matter == matter


def test_a_picked_teema_that_closed_meanwhile_is_refused(department_head) -> None:
    matter = _closed("Pakendiseaduse muutmise eelnõu")
    candidate = _candidate()
    client = _signed_in(department_head)
    response = client.post(
        reverse("register_watch:candidate_decide", kwargs={"pk": candidate.pk}),
        {"seo_teema": str(matter.pk)},
        follow=True,
    )
    assert "Sellist avatud teemat ei leitud." in response.content.decode()
    candidate.refresh_from_db()
    assert candidate.status == CandidateStatus.NEW


def test_a_typed_number_still_links(department_head) -> None:
    matter = factories.MatterFactory(title="Pakendiseaduse muutmise eelnõu")
    candidate = _candidate()
    _signed_in(department_head).post(
        reverse("register_watch:candidate_decide", kwargs={"pk": candidate.pk}),
        {"otsus": "seo", "teema": matter.display_reference},
    )
    candidate.refresh_from_db()
    assert candidate.matter == matter


def test_enter_in_the_field_means_seo_not_uus_teema() -> None:
    script = UX_JS.read_text(encoding="utf-8")
    assert 'field.classList.contains("regwatch__teema-input")' in script
    assert "attach.querySelector('button[value=\"seo\"]')" in script


# -- what «Tugev» means ----------------------------------------------------------------


def test_every_grade_has_its_meaning_on_both_pages() -> None:
    for tips in (CANDIDATE_STRENGTH_TIPS, AGENDA_STRENGTH_TIPS):
        assert set(tips) == {choice.value for choice in Strength}
        assert all(text.strip() for text in tips.values())


def test_the_candidate_list_says_what_tugev_means(department_head) -> None:
    _candidate(strength=Strength.STRONG)
    body = _signed_in(department_head).get(reverse("register_watch:candidates")).content.decode()
    assert f'data-instant-tip="{CANDIDATE_STRENGTH_TIPS[Strength.STRONG]}"' in body
