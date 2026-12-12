"""Helper 2: «mida koda ütles», one line per sent opinion (docs/adr/0255 §3.2, §5).

The line must rest on a passage found word for word in the opinion; restricted
opinions never leave; contact details are removed before the text is sent; a
person accepts (as written, or edited) or dismisses. Every request goes to a
fake client.
"""

from __future__ import annotations

import json

import pytest
from django.urls import reverse

from app.ai_helpers import koda_said, switches
from app.ai_helpers.enums import Helper, ProposalStatus
from app.ai_helpers.models import OpinionLine
from app.core.enums import Visibility
from app.documents.derivatives import DocumentDerivative, DocumentTextFragment
from app.documents.enums import DerivativeStatus
from tests import factories
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified
from tests.refusals import refused
from tests.test_register_ai_call_characterization import FakeClient, response

TEXT = (
    "Eesti Kaubandus-Tööstuskoda teeb ettepaneku jätta eelnõust välja paragrahv 3, sest see "
    "suurendab ettevõtjate halduskoormust ilma selge kasuta. Kontakt: mari@koda.ee, tel 604 0060."
)
QUOTE = (
    "teeb ettepaneku jätta eelnõust välja paragrahv 3, sest see suurendab ettevõtjate "
    "halduskoormust"
)


@pytest.fixture(autouse=True)
def _gate(settings):
    return apply_admin_gate(settings)


def _sent(text: str = TEXT, **matter):
    actor = factories.UserFactory()
    submission = factories.send_opinion_through_services(factories.MatterFactory(**matter), actor)
    derivative = DocumentDerivative.objects.create(
        version=submission.final_version,
        kind="EXTRACTED_TEXT",
        generator="test",
        generator_version="1",
        status=DerivativeStatus.ACTIVE,
    )
    DocumentTextFragment.objects.create(derivative=derivative, ordinal=1, text=text)
    return submission


def _answer(submission, *, line="Koda tegi ettepaneku jätta § 3 välja.", quote=QUOTE):
    return FakeClient(
        lambda request: response(
            json.dumps({"items": [{"id": str(submission.pk), "line": line, "quote": quote}]})
        )
    )


def _on():
    return switches.update(
        Helper.KODA_SAID, enabled=True, matters=[], owners=[], batch_size=20, actor=None
    )


@pytest.mark.django_db
def test_a_line_resting_on_a_real_passage_waits_for_a_person():
    submission = _sent()
    client = _answer(submission)
    result = koda_said.run(_on(), 5, False, client)
    assert (result.sent, result.kept) == (1, 1)
    line = OpinionLine.objects.get()
    assert line.status == ProposalStatus.PENDING and line.submission == submission


@pytest.mark.django_db
def test_contact_details_are_removed_before_sending():
    submission = _sent()
    client = _answer(submission)
    koda_said.run(_on(), 5, False, client)
    prompt = client.requests[0]["messages"][0]["content"]
    assert "mari@koda.ee" not in prompt and "604 0060" not in prompt
    assert "halduskoormust" in prompt


@pytest.mark.django_db
def test_an_invented_passage_is_rejected_and_never_offered():
    submission = _sent()
    koda_said.run(
        _on(), 5, False, _answer(submission, quote="Koda toetab eelnõu täielikult ja tingimusteta.")
    )
    line = OpinionLine.objects.get()
    assert line.status == ProposalStatus.REJECTED
    assert koda_said.panel()["pending"] == []


@pytest.mark.django_db
def test_a_restricted_teema_or_opinion_is_never_sent():
    _sent(visibility=Visibility.RESTRICTED)
    restricted = _sent()
    document = restricted.final_version.document
    document.visibility_override = Visibility.RESTRICTED
    document.save(update_fields=["visibility_override"])
    restricted.visibility_override = Visibility.RESTRICTED
    restricted.save(update_fields=["visibility_override"])
    assert list(koda_said.eligible(_on())) == []


@pytest.mark.django_db
def test_an_opinion_without_text_is_skipped_until_it_has_some():
    submission = _sent()
    DocumentTextFragment.objects.all().delete()
    client = _answer(submission)
    result = koda_said.run(_on(), 5, False, client)
    assert result.considered == 0 and client.requests == []


@pytest.mark.django_db
def test_accepting_an_edited_line_keeps_the_models_own():
    person = factories.UserFactory()
    submission = _sent()
    koda_said.run(_on(), 5, False, _answer(submission))
    line = OpinionLine.objects.get()
    koda_said.accept(line, actor=person, text="Koda soovib § 3 välja jätta.")
    line.refresh_from_db()
    assert line.line == "Koda soovib § 3 välja jätta." and line.proposed_line.startswith(
        "Koda tegi"
    )
    assert line.status == ProposalStatus.ACCEPTED and line.decided_by == person
    with refused(koda_said.ALREADY):
        koda_said.dismiss(line, actor=person)


@pytest.mark.django_db
def test_an_empty_or_long_edit_is_refused():
    submission = _sent()
    koda_said.run(_on(), 5, False, _answer(submission))
    line = OpinionLine.objects.get()
    with refused(koda_said.EMPTY_LINE):
        koda_said.accept(line, actor=None, text="   ")
    with refused(koda_said.TOO_LONG):
        koda_said.accept(line, actor=None, text="x" * 241)


@pytest.mark.django_db
def test_the_scrub_leaves_sums_years_and_acts_alone():
    text = "Summa 500 000 eurot aastal 2026, RT I 2023, 12; tel 604 0060; +372 5123 4567; 51234567."
    assert koda_said.scrub(text) == (
        "Summa 500 000 eurot aastal 2026, RT I 2023, 12; [telefon]; [telefon]; [telefon]."
    )


@pytest.mark.django_db
def test_the_administrator_accepts_on_the_page(client):
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    submission = _sent()
    koda_said.run(_on(), 5, False, _answer(submission))
    html = client.get(reverse("haldus:ai_helpers")).content.decode()
    assert "Koda tegi ettepaneku jätta § 3 välja." in html
    line = OpinionLine.objects.get()
    client.post(
        reverse("haldus:ai_helpers_koda_said_decide", kwargs={"pk": line.pk}),
        {"otsus": "kinnita", "rida": "Koda soovib § 3 välja jätta."},
    )
    line.refresh_from_db()
    assert line.status == ProposalStatus.ACCEPTED and line.line == "Koda soovib § 3 välja jätta."
