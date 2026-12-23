"""«Vaata üle» goes to an owner who can take it, and follows the Teema (code QA W1-01, W1-02).

W1-01: a request to an inactive owner, or to one whose role is no longer
department work, was written to an account nobody signs in as, and the head was
told «Teavitus saadeti 1 teema vastutajale». Now such an owner counts as no
owner, the way `notifications.selectors._unowned` already routes their checks.

W1-02: a hand-over (the header's Vastutaja, «Anna üle») left an unread request
on the previous owner's desk and the new owner never saw it. Now it moves to the
new owner, or is removed when nobody could take it.
"""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from app.accounts.enums import UserRole
from app.matters.assignment_services import assign_matter
from app.notifications import inbox
from app.notifications.models import PersonalReminder
from app.notifications.review_requests import request_review
from tests import factories

pytestmark = pytest.mark.django_db

REVIEW = reverse("matters:bulk_review")
HANDOVER = reverse("matters:bulk_handover")


def _requests(matter):
    return PersonalReminder.objects.filter(matter=matter, requested_by__isnull=False)


def _personal(user):
    return [i for i in inbox.inbox_for(user) if i.type == inbox.TYPE_PERSONAL]


@pytest.mark.parametrize(
    "departed",
    [{"is_active": False}, {"role": UserRole.READER}, {"role": UserRole.ADMINISTRATOR}],
    ids=["inactive", "reader", "administrator"],
)
def test_an_owner_who_cannot_work_counts_as_no_owner(client, department_head, departed) -> None:
    gone = factories.UserFactory(**departed)
    matter = factories.MatterFactory(owner=gone)
    client.force_login(department_head)

    body = client.post(REVIEW, {"teemad": [str(matter.pk)]}, follow=True).content.decode()

    assert not _requests(matter).exists()
    assert "Teavitus saadeti" not in body
    assert "Saatmata 1: vastutajata." in body


def test_the_count_names_only_the_ones_sent(client, department_head) -> None:
    gone = factories.UserFactory(is_active=False)
    here = factories.UserFactory()
    first = factories.MatterFactory(owner=here)
    second = factories.MatterFactory(owner=gone)
    client.force_login(department_head)

    body = client.post(
        REVIEW, {"teemad": [str(first.pk), str(second.pk)]}, follow=True
    ).content.decode()

    assert "Teavitus saadeti 1 teema vastutajale." in body
    assert "Saatmata 1: vastutajata." in body
    assert _requests(first).get().recipient == here


def test_a_handover_moves_the_unread_request_to_the_new_owner(client, department_head) -> None:
    first = factories.UserFactory()
    second = factories.UserFactory()
    matter = factories.MatterFactory(owner=first)
    client.force_login(department_head)
    client.post(REVIEW, {"teemad": [str(matter.pk)]})

    assign_matter(matter=matter, owner=second, actor=department_head)

    assert not _personal(first), "«Vaata üle» left with a person who no longer owns the Teema"
    (item,) = _personal(second)
    assert item.label == "Vaata üle"
    (row,) = _requests(matter)
    assert row.recipient == second and row.requested_by == department_head


def test_anna_ule_moves_it_too(client, department_head) -> None:
    first = factories.UserFactory()
    second = factories.UserFactory()
    matter = factories.MatterFactory(owner=first)
    client.force_login(department_head)
    client.post(REVIEW, {"teemad": [str(matter.pk)]})

    client.post(HANDOVER, {"owner": str(second.pk), "teemad": [str(matter.pk)]})

    assert _requests(matter).get().recipient == second
    assert not _personal(first)


def test_a_read_request_stays_in_the_previous_owners_history(client, department_head) -> None:
    from app.notifications import personal

    first = factories.UserFactory()
    second = factories.UserFactory()
    matter = factories.MatterFactory(owner=first)
    client.force_login(department_head)
    client.post(REVIEW, {"teemad": [str(matter.pk)]})
    personal.mark_read(_requests(matter).get())

    assign_matter(matter=matter, owner=second, actor=department_head)

    assert _requests(matter).get().recipient == first


@pytest.mark.parametrize("taker", ["nobody", "the_sender", "inactive"])
def test_it_is_removed_where_nobody_could_take_it(client, department_head, taker) -> None:
    first = factories.UserFactory()
    matter = factories.MatterFactory(owner=first)
    client.force_login(department_head)
    client.post(REVIEW, {"teemad": [str(matter.pk)]})
    owner = {
        "nobody": None,
        "the_sender": department_head,
        "inactive": factories.UserFactory(is_active=False),
    }[taker]

    # An inactive owner is not one a colleague may choose; an operation (the
    # owner backfill, an import) may still record one.
    provenance = {"provenance_source": "test"} if taker == "inactive" else None
    assign_matter(matter=matter, owner=owner, actor=department_head, provenance=provenance)

    assert not _requests(matter).exists()
    assert not _personal(first)


def test_a_new_owner_with_one_waiting_keeps_just_one(department_head) -> None:
    first = factories.UserFactory()
    second = factories.UserFactory()
    matter = factories.MatterFactory(owner=first)
    request_review([matter], actor=department_head)
    # The new owner already has one from earlier on (an old row, from before
    # requests followed the Teema).
    PersonalReminder.objects.create(
        recipient=second, matter=matter, remind_on=matter.created_at.date(), requested_by=first
    )

    assign_matter(matter=matter, owner=second, actor=department_head)

    (row,) = _requests(matter)
    assert row.recipient == second


def test_request_review_reads_the_owner_under_the_teema_lock(department_head) -> None:
    """The read-then-create is serialised by the Matter row lock `assign_matter` takes too."""
    matter = factories.MatterFactory(owner=factories.UserFactory())

    with CaptureQueriesContext(connection) as queries:
        result = request_review([matter], actor=department_head)

    assert result.sent == [matter]
    locks = [q["sql"] for q in queries if "FOR NO KEY UPDATE" in q["sql"]]
    assert locks, "request_review must lock the Teema before reading its owner"
    first_lock = next(i for i, q in enumerate(queries) if "FOR NO KEY UPDATE" in q["sql"])
    first_check = next(
        i for i, q in enumerate(queries) if "notifications_personalreminder" in q["sql"]
    )
    assert first_lock < first_check
