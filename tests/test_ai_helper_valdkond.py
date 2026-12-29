"""Helper 1: Valdkond and Menetlusliik proposals (docs/adr/0255 §3.1, §5).

The model sees only sendable Teemad (never «Piiratud» or TEST), proposes only from
the offered lists, and nothing reaches a Teema until a person confirms it.
No external model is called: every request goes to a fake client.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.urls import reverse

from app.ai_helpers import runner, switches, valdkond
from app.ai_helpers.enums import Helper, ProposalStatus
from app.ai_helpers.models import ValdkondProposal
from app.ai_usage.models import AiOperation
from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.enums import Visibility
from app.taxonomy.vocabulary import selectable_policy_areas
from app.workflow.enums import Track
from tests import factories
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified
from tests.refusals import refused
from tests.test_register_ai_call_characterization import FakeClient, response


@pytest.fixture(autouse=True)
def _gate(settings):
    return apply_admin_gate(settings)


def _area_key() -> str:
    return selectable_policy_areas().first().key


def _answer(matters, *, areas=None, track="DOMESTIC", confidence="h"):
    def reply(request):
        items = [
            {
                "id": str(m.pk),
                "areas": areas if areas is not None else [_area_key()],
                "track": track,
                "confidence": confidence,
                "reason": "Pealkiri räägib maksudest.",
            }
            for m in matters
        ]
        return response(json.dumps({"items": items}))

    return FakeClient(reply)


def _on(**scope):
    return switches.update(
        Helper.VALDKOND,
        enabled=True,
        matters=scope.get("matters", []),
        owners=scope.get("owners", []),
        batch_size=scope.get("batch", 20),
        actor=None,
    )


@pytest.mark.django_db
def test_a_restricted_or_filed_teema_is_never_sent():
    open_one = factories.MatterFactory(title="Maksuseaduse muudatus")
    factories.MatterFactory(title="Salajane teema", visibility=Visibility.RESTRICTED)
    filed = factories.MatterFactory(title="Valmis teema", track=Track.DOMESTIC)
    filed.policy_areas.set([selectable_policy_areas().first()])
    client = _answer([open_one])
    result = valdkond.run(_on(), 20, False, client)
    prompt = client.requests[0]["messages"][0]["content"]
    assert "Maksuseaduse muudatus" in prompt
    assert "Salajane teema" not in prompt and "Valmis teema" not in prompt
    assert result.sent == 1 and result.kept == 1
    assert ValdkondProposal.objects.get().matter == open_one


@pytest.mark.django_db
def test_the_proposal_writes_nothing_to_the_teema_and_is_in_the_ledger():
    matter = factories.MatterFactory()
    valdkond.run(_on(), 20, False, _answer([matter]))
    matter.refresh_from_db()
    assert matter.track == "" and not matter.policy_areas.exists()
    assert AiOperation.objects.filter(service="ai_helper_valdkond").count() == 1


@pytest.mark.django_db
def test_values_outside_the_lists_are_dropped_and_koja_algatus_is_never_proposed():
    matter = factories.MatterFactory()
    valdkond.run(
        _on(), 20, False, _answer([matter], areas=["no-such-area"], track=Track.KODA_INITIATIVE)
    )
    proposal = ValdkondProposal.objects.get()
    assert proposal.status == ProposalStatus.REJECTED
    assert proposal.policy_area_keys == [] and proposal.track == ""


@pytest.mark.django_db
def test_a_teema_is_asked_once():
    matter = factories.MatterFactory()
    valdkond.run(_on(), 20, False, _answer([matter]))
    second = _answer([matter])
    assert valdkond.run(_on(), 20, False, second).considered == 0
    assert second.requests == []


@pytest.mark.django_db
def test_the_scope_and_the_batch_decide_what_is_sent():
    chosen = factories.MatterFactory()
    factories.MatterFactory()
    switch = _on(matters=[chosen])
    assert list(valdkond.eligible(switch)) == [chosen]
    switch = _on(batch=1)
    assert valdkond.run(switch, 1, True, None).considered == 1


@pytest.mark.django_db
def test_a_failed_request_stores_nothing_and_is_asked_again():
    matter = factories.MatterFactory()
    result = valdkond.run(_on(), 20, False, FakeClient(fail=RuntimeError("down")))
    assert result.failed == 1 and not ValdkondProposal.objects.exists()
    assert list(valdkond.eligible(_on())) == [matter]


@pytest.mark.django_db
def test_confirming_adds_the_areas_and_sets_the_track_as_the_person():
    person = factories.UserFactory()
    matter = factories.MatterFactory()
    valdkond.run(_on(), 20, False, _answer([matter]))
    valdkond.accept(ValdkondProposal.objects.get(), actor=person)
    matter.refresh_from_db()
    assert matter.track == Track.DOMESTIC
    assert [a.key for a in matter.policy_areas.all()] == [_area_key()]
    event = ChangeEvent.objects.get(matter=matter, event_type=ChangeEventType.MATTER_TRACK_CHANGED)
    assert event.actor == person
    assert ValdkondProposal.objects.get().status == ProposalStatus.ACCEPTED


@pytest.mark.django_db
def test_confirming_never_overwrites_a_track_set_meanwhile_and_decides_once():
    person = factories.UserFactory()
    matter = factories.MatterFactory()
    valdkond.run(_on(), 20, False, _answer([matter], track=Track.STRATEGY))
    matter.track = Track.OTHER
    matter.save(update_fields=["track"])
    proposal = ValdkondProposal.objects.get()
    valdkond.accept(proposal, actor=person)
    matter.refresh_from_db()
    assert matter.track == Track.OTHER
    with refused(valdkond.ALREADY):
        valdkond.dismiss(proposal, actor=person)


@pytest.mark.django_db
def test_the_administrator_confirms_on_the_page(client):
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    matter = factories.MatterFactory(title="Kliimaseaduse eelnõu")
    _on()
    valdkond.run(switches.switch_for(Helper.VALDKOND), 20, False, _answer([matter]))
    html = client.get(reverse("haldus:ai_helpers")).content.decode()
    assert "Kliimaseaduse eelnõu" in html and "Pealkiri räägib maksudest." in html
    proposal = ValdkondProposal.objects.get()
    client.post(
        reverse("haldus:ai_helpers_valdkond_decide", kwargs={"pk": proposal.pk}),
        {"otsus": "kinnita"},
    )
    proposal.refresh_from_db()
    assert proposal.status == ProposalStatus.ACCEPTED and proposal.decided_by == tech


@pytest.mark.django_db
def test_the_runner_finds_the_helper():
    runner._load()
    assert Helper.VALDKOND in runner.RUNNERS and Helper.VALDKOND in runner.PANELS


# -- a Teema that has its fields already asks nothing (owner, 26.12.2026) ---------------


def _proposed(**teema: Any) -> tuple[Any, ValdkondProposal]:
    """A Teema with a proposal of both a Valdkond and a Menetlusliik waiting."""
    matter = factories.MatterFactory(**teema)
    valdkond.run(_on(), 20, False, _answer([matter]))
    return matter, ValdkondProposal.objects.get(matter=matter)


def _other_area() -> Any:
    return selectable_policy_areas()[1]


def _waiting() -> list[ValdkondProposal]:
    return list(valdkond.waiting(ValdkondProposal.objects.all()))


@pytest.mark.django_db
def test_a_proposal_waits_only_while_the_teema_lacks_something_it_proposes():
    matter, proposal = _proposed()
    assert _waiting() == [proposal]
    matter.policy_areas.add(_other_area())
    assert _waiting() == [proposal]  # the Menetlusliik is still missing
    matter.track = Track.OTHER
    matter.save(update_fields=["track"])
    assert _waiting() == []
    proposal.refresh_from_db()
    assert proposal.status == ProposalStatus.PENDING and proposal.decided_by is None
    matter.policy_areas.clear()  # emptied later: it asks again
    assert _waiting() == [proposal]


@pytest.mark.django_db
def test_a_missing_field_the_proposal_does_not_fill_keeps_nothing_waiting():
    matter, proposal = _proposed()
    ValdkondProposal.objects.filter(pk=proposal.pk).update(track="")
    matter.policy_areas.add(_other_area())
    assert _waiting() == []


@pytest.mark.django_db
def test_confirming_fills_only_the_missing_field():
    matter, proposal = _proposed()
    held = _other_area()
    matter.policy_areas.add(held)
    valdkond.accept(proposal, actor=factories.UserFactory())
    matter.refresh_from_db()
    assert matter.track == Track.DOMESTIC and list(matter.policy_areas.all()) == [held]


@pytest.mark.django_db
def test_confirming_on_a_teema_filled_meanwhile_changes_nothing():
    matter, proposal = _proposed(track=Track.OTHER)
    held = _other_area()
    matter.policy_areas.add(held)
    with refused(valdkond.NOTHING):
        valdkond.accept(proposal, actor=factories.UserFactory())
    assert list(matter.policy_areas.all()) == [held]


@pytest.mark.django_db
def test_haldus_lists_and_counts_only_what_still_asks():
    matter, proposal = _proposed()
    panel = valdkond.panel()
    assert (
        panel["counts"]["pending"] == 1 and panel["rows"][0]["areas"] and panel["rows"][0]["track"]
    )
    matter.policy_areas.add(_other_area())
    (row,) = valdkond.panel()["rows"]
    assert row["proposal"] == proposal and row["areas"] == [] and row["track"]
    matter.track = Track.OTHER
    matter.save(update_fields=["track"])
    panel = valdkond.panel()
    assert panel["rows"] == [] and panel["counts"]["pending"] == 0


@pytest.mark.django_db
def test_the_teemas_tab_shows_and_counts_only_what_still_asks(specialist):
    from app.ai_helpers import teema as ai_teema

    matter, _proposal = _proposed()
    assert ai_teema.tab_badge(specialist, matter) == 1
    matter.policy_areas.add(_other_area())
    (section,) = ai_teema.panels(specialist, matter)
    assert section["pending"][0]["areas"] == [] and section["pending"][0]["track"]
    matter.track = Track.OTHER
    matter.save(update_fields=["track"])
    (section,) = ai_teema.panels(specialist, matter)
    assert section["pending"] == []
    # Nothing waits and nothing was decided: no tab for it.
    assert ai_teema.tab_badge(specialist, matter) is None


@pytest.mark.django_db
def test_the_helpers_areas_are_asked_under_valdkond_in_ootab_otsust():
    matter = factories.MatterFactory()
    valdkond.run(_on(), 20, False, _answer([matter]))
    proposal = ValdkondProposal.objects.get()
    question = matter.classification_suggestion
    assert question.policy_area_keys == proposal.policy_area_keys != []
    assert question.ai_reason == proposal.reason
