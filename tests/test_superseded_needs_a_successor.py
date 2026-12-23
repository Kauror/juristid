"""`Jätkub teise teema all` names the Matter it continues under (ENG-065, HAF-04).

`Disposition.SUPERSEDED` is the one closure reason that asserts a continuation,
and `Matter.superseded_by` is where the continuation is recorded. The composer
leaves the choice out rather than post a null successor, because «work continues
under another Matter» naming none is worse than not offering it
(`CLOSURE_CHOICES`). But `close_matter` only refused the reverse — a successor
with another reason — so a direct call, or the legacy `POST /teemad/<pk>/sulge/`
that offered every disposition and no successor field, could close a file as
SUPERSEDED into nothing.

The rule now lives in the service, and the route that had no UI and no
documented reason to exist is retired. `DUPLICATE` is untouched: no ADR ties it
to a successor, and inventing that rule here would be a product decision.

A refused closure leaves the Matter open, its current step open, and writes no
`MATTER_CLOSED` or other event.
"""

from __future__ import annotations

import importlib

import pytest
from django.urls import NoReverseMatch, resolve, reverse
from django.urls.exceptions import Resolver404
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.enums import Visibility
from app.core.errors import DomainError
from app.matters import closure_services
from app.matters.closure_services import close_matter
from app.matters.models import Matter
from app.workflow.enums import ActionStatus, Disposition
from app.workflow.models import NextAction
from app.workflow.services import set_next_action
from tests import factories
from tests.code_names import matter_form_files, matter_view_files
from tests.marge import file_marge
from tests.refusals import refused

pytestmark = pytest.mark.django_db


def _events(matter) -> list[str]:
    return list(ChangeEvent.objects.filter(matter=matter).values_list("event_type", flat=True))


@pytest.fixture
def working_matter(specialist):
    matter = factories.MatterFactory(owner=specialist)
    set_next_action(matter=matter, text="Vaatan eelnõu üle", actor=specialist)
    return matter


def _assert_still_open(matter, events_before):
    matter.refresh_from_db()
    assert matter.is_open
    assert matter.disposition == ""
    assert matter.superseded_by_id is None
    assert matter.closed_at is None
    assert NextAction.objects.filter(matter=matter, status=ActionStatus.OPEN).count() == 1
    assert _events(matter) == events_before
    assert ChangeEventType.MATTER_CLOSED not in _events(matter)


def test_superseded_without_a_successor_is_refused(working_matter, specialist):
    before = _events(working_matter)

    with pytest.raises(DomainError) as refusal:
        close_matter(
            matter=working_matter,
            disposition=Disposition.SUPERSEDED,
            actor=specialist,
            reason="Töö jätkub uues teemas",
        )

    assert str(refusal.value) == closure_services.SUPERSEDED_NEEDS_A_SUCCESSOR
    _assert_still_open(working_matter, before)


def test_superseded_with_a_successor_closes_and_points_at_it(working_matter, specialist):
    successor = factories.MatterFactory(owner=specialist)

    close_matter(
        matter=working_matter,
        disposition=Disposition.SUPERSEDED,
        actor=specialist,
        successor=successor,
        follow_ups_confirmed=True,
    )

    working_matter.refresh_from_db()
    assert not working_matter.is_open
    assert working_matter.superseded_by_id == successor.pk
    closed = ChangeEvent.objects.get(
        matter=working_matter, event_type=ChangeEventType.MATTER_CLOSED
    )
    assert closed.payload["successor"] == str(successor.pk)


def test_a_matter_cannot_continue_under_itself(working_matter, specialist):
    before = _events(working_matter)

    with refused("Teema ei saa jätkuda iseenda all."):
        close_matter(
            matter=working_matter,
            disposition=Disposition.SUPERSEDED,
            actor=specialist,
            successor=Matter.objects.get(pk=working_matter.pk),
        )

    _assert_still_open(working_matter, before)


def test_a_deleted_successor_is_refused(working_matter, specialist):
    """A tombstone (docs/adr/0096) is not somewhere work can continue."""
    successor = factories.MatterFactory(owner=specialist)
    Matter.all_objects.filter(pk=successor.pk).update(deleted_at=timezone.now())
    before = _events(working_matter)

    with pytest.raises(DomainError) as refusal:
        close_matter(
            matter=working_matter,
            disposition=Disposition.SUPERSEDED,
            actor=specialist,
            successor=Matter.all_objects.get(pk=successor.pk),
        )

    assert str(refusal.value) == closure_services.SUCCESSOR_DELETED_REFUSAL
    _assert_still_open(working_matter, before)


def test_a_successor_the_closer_cannot_read_is_refused_as_if_absent(working_matter, administrator):
    """The service's own statement of the rule, whoever calls it. The routes
    already refuse a `READER` any closure; the refusal here names nothing about
    the restricted file, so it is the same sentence a missing one gets.

    Since docs/adr/0181 a READER can read the successor; the closer who cannot
    is an outsider (ADMINISTRATOR without a grant)."""
    hidden = factories.MatterFactory(
        owner=factories.UserFactory(), visibility=Visibility.RESTRICTED
    )
    before = _events(working_matter)

    with refused(closure_services.SUCCESSOR_DELETED_REFUSAL) as refusal:
        close_matter(
            matter=working_matter,
            disposition=Disposition.SUPERSEDED,
            actor=administrator,
            successor=hidden,
        )

    assert str(refusal.value) == closure_services.SUCCESSOR_DELETED_REFUSAL
    assert hidden.title not in str(refusal.value)
    _assert_still_open(working_matter, before)


def test_a_successor_with_another_reason_is_still_refused(working_matter, specialist):
    before = _events(working_matter)

    with refused("Järglase saab määrata ainult siis, kui töö jätkub teise teema all."):
        close_matter(
            matter=working_matter,
            disposition=Disposition.COMPLETED,
            actor=specialist,
            successor=factories.MatterFactory(owner=specialist),
        )

    _assert_still_open(working_matter, before)


@pytest.mark.parametrize(
    "disposition",
    [value for value in Disposition.values if value != Disposition.SUPERSEDED],
)
def test_every_other_reason_closes_without_a_successor(specialist, disposition):
    """Ordinary closure is unaffected — `DUPLICATE` included: no ADR ties a
    duplicate to a successor, so none is demanded."""
    matter = factories.MatterFactory(owner=specialist)

    close_matter(matter=matter, disposition=disposition, actor=specialist)

    matter.refresh_from_db()
    assert not matter.is_open
    assert matter.disposition == disposition
    assert matter.superseded_by_id is None


# ---------------------------------------------------------------------------
# The legacy route is gone
# ---------------------------------------------------------------------------


def test_the_legacy_close_route_is_retired():
    """`matters:close` had no template, no script, no test of its own behaviour
    and no documented compatibility reason; it was the one door that offered
    `SUPERSEDED` with nowhere to name the successor (HAF-04)."""
    with pytest.raises(NoReverseMatch):
        reverse("matters:close", kwargs={"pk": "00000000-0000-0000-0000-000000000000"})
    with pytest.raises(Resolver404):
        resolve("/teemad/00000000-0000-0000-0000-000000000000/sulge/")

    # The view would be in one of several files; none of them may carry it.
    for path in matter_view_files():
        module = importlib.import_module(f"app.matters.{path.stem}")
        assert not hasattr(module, "close"), module.__name__
    for path in matter_form_files():
        module = importlib.import_module(f"app.matters.{path.stem}")
        assert not hasattr(module, "CloseMatterForm"), module.__name__


def test_a_crafted_post_to_the_old_address_closes_nothing(signed_in, working_matter):
    before = _events(working_matter)

    response = signed_in.post(
        f"/teemad/{working_matter.pk}/sulge/",
        {"disposition": Disposition.SUPERSEDED, "reason": ""},
    )

    assert response.status_code == 404
    _assert_still_open(working_matter, before)


def test_the_live_closure_still_closes(signed_in, specialist):
    """The live closure is a `Hetkeseis` since docs/adr/0131 §10–§11."""
    from app.workflow.models import StageVocabulary

    matter = factories.MatterFactory(owner=specialist)

    # Through the `Märge` form and use case; the route `add_note` is gone (INV-04).
    filed = file_marge(
        matter=matter,
        author=specialist,
        data={"title": "", "stage": str(StageVocabulary.objects.get(key="in_force").pk)},
    )

    assert filed.stored, filed.errors or filed.error
    matter.refresh_from_db()
    assert not matter.is_open
    assert matter.disposition == Disposition.COMPLETED


def test_seotud_names_both_ends_of_the_chain_to_a_reader_and_none_to_an_outsider(
    client, specialist, reader, administrator
):
    """`Seotud` reads both ends through the reader's own scope.

    Closing a file as superseded checks the successor against the closing
    person's sight only, so a NORMAL Matter can continue under a RESTRICTED one.
    A reader of the earlier file then gets 404 on the later one, and the rail
    must not print its title on the way there — nor, read the other way, the
    title of a restricted file this one continued.

    Since docs/adr/0181 the READER opens both ends and sees the chain as the
    owner does; an outsider (ADMINISTRATOR without a grant) opens neither file
    and reads no title.
    """
    hidden = "Konfidentsiaalne jätkuteema"
    earlier = factories.MatterFactory(owner=specialist, title="Avalik varasem teema")
    later = factories.MatterFactory(
        owner=specialist, visibility=Visibility.RESTRICTED, title=hidden
    )
    close_matter(
        matter=earlier, disposition=Disposition.SUPERSEDED, actor=specialist, successor=later
    )
    shown = factories.MatterFactory(owner=specialist, title="Avalik jätkuteema")
    secret_earlier = factories.MatterFactory(
        owner=specialist, visibility=Visibility.RESTRICTED, title="Konfidentsiaalne eelkäija"
    )
    close_matter(
        matter=secret_earlier,
        disposition=Disposition.SUPERSEDED,
        actor=specialist,
        successor=shown,
    )

    client.force_login(reader)
    assert client.get(f"/teemad/{later.pk}/").status_code == 200
    assert client.get(f"/teemad/{secret_earlier.pk}/").status_code == 200
    for page, hidden_matter, hidden_title, label in (
        # «Jätkub teemas», the header's words since docs/adr/0207 (was «Jätkub teemana»).
        (earlier, later, hidden, "Jätkub teemas"),
        (shown, secret_earlier, "Konfidentsiaalne eelkäija", "Eelnev teema"),
    ):
        response = client.get(f"/teemad/{page.pk}/")
        assert response.status_code == 200
        body = response.content.decode()
        assert hidden_title in body
        assert f"/teemad/{hidden_matter.pk}/" in body
        assert label in body

    client.force_login(administrator)
    for page in (earlier, later, shown, secret_earlier):
        response = client.get(f"/teemad/{page.pk}/")
        assert response.status_code == 404
        body = response.content.decode()
        # Neither its title, nor a link to it, nor the row that would say one
        # exists.
        assert hidden not in body
        assert "Konfidentsiaalne eelkäija" not in body
        assert '<span class="railcard__label">Seotud</span>' not in body

    # The person who may read both still sees the chain.
    client.force_login(specialist)
    assert hidden in client.get(f"/teemad/{earlier.pk}/").content.decode()
    assert "Konfidentsiaalne eelkäija" in client.get(f"/teemad/{shown.pk}/").content.decode()
