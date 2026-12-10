"""A-37: a hand-made post to «Saatja ja valdkond» is refused whole, never a 500.

The audit's fuzzer found one server error in 4,500 form posts: «Kinnita kõik»
put an `ettepanek` value that is not a UUID straight into `pk__in`, and the
ORM raised. The single-row «Kinnita» had the same shape for `saatja`. Both
now read every id before any lookup and refuse the whole post if one does not
parse, so a malformed batch changes nothing at all rather than the readable
half of it.

Every post here carries a valid CSRF token, so a refusal is the view's own and
not the middleware's.
"""

from __future__ import annotations

import uuid

import pytest
from django.test import Client
from django.urls import reverse

from app.organisations.models import OrganisationType
from app.reporting.classification_views import PAGE_SIZE, UNREADABLE_CHOICE
from app.reporting.models import ClassificationSuggestion, SuggestionStatus
from tests import factories

pytestmark = pytest.mark.django_db

PAGE = "reporting:classification"
ACCEPT_PAGE = "reporting:classification_accept_page"
DECIDE = "reporting:classification_decide"


@pytest.fixture
def ministry(db):
    return factories.OrganisationFactory(
        name="Rahandusministeerium", organisation_type=OrganisationType.MINISTRY
    )


def _proposal(ministry, key="maksud-ja-toll"):
    return ClassificationSuggestion.objects.create(
        matter=factories.MatterFactory(),
        policy_area_keys=[key],
        sender=ministry,
        confidence="h",
        source="test",
    )


def _signed_in(user) -> tuple[Client, str]:
    """A client that enforces CSRF, and the token its own page handed out."""
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    page = client.get(reverse(PAGE))
    assert page.status_code == 200
    return client, str(page.context["csrf_token"])


def _status(row) -> str:
    return ClassificationSuggestion.objects.get(pk=row.pk).status


# -- «Kinnita kõik» ------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    ["ei-ole-uuid", "", "1 OR 1=1", "12345", "01a1a2d6-0000-7000-8000-00000000000z"],
)
def test_one_unreadable_id_refuses_the_whole_page_and_changes_nothing(specialist, ministry, bad):
    good = _proposal(ministry)
    client, token = _signed_in(specialist)

    response = client.post(
        reverse(ACCEPT_PAGE),
        {"ettepanek": [str(good.pk), bad], "csrfmiddlewaretoken": token},
        follow=True,
    )

    assert response.status_code == 200
    body = response.content.decode()
    assert UNREADABLE_CHOICE in body
    assert "Kinnitatud:" not in body
    assert _status(good) == SuggestionStatus.PENDING
    assert not good.matter.policy_areas.exists()


def test_more_ids_than_a_page_shows_is_refused_whole(specialist, ministry):
    rows = [_proposal(ministry) for _ in range(2)]
    posted = [str(row.pk) for row in rows] + [str(uuid.uuid4()) for _ in range(PAGE_SIZE - 1)]
    client, token = _signed_in(specialist)

    response = client.post(
        reverse(ACCEPT_PAGE), {"ettepanek": posted, "csrfmiddlewaretoken": token}, follow=True
    )

    assert UNREADABLE_CHOICE in response.content.decode()
    assert [_status(row) for row in rows] == [SuggestionStatus.PENDING] * 2


def test_a_repeated_id_is_confirmed_once(specialist, ministry):
    row = _proposal(ministry)
    client, token = _signed_in(specialist)

    response = client.post(
        reverse(ACCEPT_PAGE),
        {"ettepanek": [str(row.pk)] * 3, "csrfmiddlewaretoken": token},
        follow=True,
    )

    body = response.content.decode()
    assert "Kinnitatud: 1." in body
    assert "Kinnitamata jäi" not in body
    assert _status(row) == SuggestionStatus.ACCEPTED


def test_unknown_and_already_decided_ids_are_skipped_and_the_rest_confirmed(specialist, ministry):
    open_row = _proposal(ministry)
    decided = _proposal(ministry)
    decided.status = SuggestionStatus.DISMISSED
    decided.save(update_fields=["status"])
    client, token = _signed_in(specialist)

    response = client.post(
        reverse(ACCEPT_PAGE),
        {
            "ettepanek": [str(open_row.pk), str(decided.pk), str(uuid.uuid4())],
            "csrfmiddlewaretoken": token,
        },
        follow=True,
    )

    assert "Kinnitatud: 1." in response.content.decode()
    assert _status(open_row) == SuggestionStatus.ACCEPTED
    assert _status(decided) == SuggestionStatus.DISMISSED


def test_the_page_as_sent_still_confirms_under_csrf(specialist, ministry):
    rows = [_proposal(ministry) for _ in range(2)]
    client, token = _signed_in(specialist)

    response = client.post(
        reverse(ACCEPT_PAGE),
        {"ettepanek": [str(row.pk) for row in rows], "csrfmiddlewaretoken": token},
    )

    assert response.status_code == 302
    assert [_status(row) for row in rows] == [SuggestionStatus.ACCEPTED] * 2


def test_a_reader_with_a_malformed_batch_gets_no_server_error_and_changes_nothing(reader, ministry):
    row = _proposal(ministry)
    client, token = _signed_in(reader)

    response = client.post(
        reverse(ACCEPT_PAGE), {"ettepanek": [str(row.pk), "x"], "csrfmiddlewaretoken": token}
    )

    assert response.status_code in {403, 404}
    assert _status(row) == SuggestionStatus.PENDING


# -- the single row's «Kinnita» ------------------------------------------------------


@pytest.mark.parametrize("bad", ["ei-ole-uuid", "1 OR 1=1", "{}"])
def test_an_unreadable_sender_refuses_the_row_and_changes_nothing(specialist, ministry, bad):
    row = _proposal(ministry)
    client, token = _signed_in(specialist)

    response = client.post(
        reverse(DECIDE, kwargs={"pk": row.pk}),
        {
            "otsus": "kinnita",
            "valdkond": ["maksud-ja-toll"],
            "saatja": bad,
            "csrfmiddlewaretoken": token,
        },
        follow=True,
    )

    assert response.status_code == 200
    assert UNREADABLE_CHOICE in response.content.decode()
    assert _status(row) == SuggestionStatus.PENDING
    assert not row.matter.policy_areas.exists()
    assert not row.matter.source_organisations.exists()


def test_a_readable_sender_still_confirms_the_row_under_csrf(specialist, ministry):
    row = _proposal(ministry)
    client, token = _signed_in(specialist)

    response = client.post(
        reverse(DECIDE, kwargs={"pk": row.pk}),
        {
            "otsus": "kinnita",
            "valdkond": ["maksud-ja-toll"],
            "saatja": str(ministry.pk),
            "csrfmiddlewaretoken": token,
        },
    )

    assert response.status_code == 302
    assert _status(row) == SuggestionStatus.ACCEPTED
    assert list(row.matter.source_organisations.all()) == [ministry]
