"""«Arvamuse adressaadid»: a sent opinion's empty addressees, from its letter (owner, 17.12.2026).

Written only when the model is sure, every name is in the letter word for word and
every name is exactly one organisation of the catalogue; Teadmiseks is kept; an
opinion with addressees is never asked about. Every request goes to a fake client.
"""

from __future__ import annotations

import json

import pytest

from app.ai_helpers import addressees, runner, switches
from app.ai_helpers.enums import Helper, ProposalStatus
from app.ai_helpers.models import AddresseeFill
from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.documents.derivatives import DocumentDerivative, DocumentTextFragment
from app.documents.enums import DerivativeStatus
from app.organisations.models import Organisation
from app.submissions.enums import RecipientRole
from app.submissions.models import SubmissionRecipient
from tests import factories
from tests.test_register_ai_call_characterization import FakeClient, response

pytestmark = pytest.mark.django_db

LETTER = (
    "Rahandusministeerium\nSuur-Ameerika 1, Tallinn\n\nMeie 15.12.2026 nr 1-2/100\n\n"
    "Arvamus käibemaksuseaduse muutmise eelnõu kohta\n\nLugupeetud minister\n\n"
    "Eesti Kaubandus-Tööstuskoda teeb ettepaneku jätta eelnõust välja paragrahv 3."
)


def _sent(text: str = LETTER):
    submission = factories.send_opinion_through_services(
        factories.MatterFactory(), factories.UserFactory()
    )
    SubmissionRecipient.objects.filter(submission=submission).delete()
    derivative = DocumentDerivative.objects.create(
        version=submission.final_version,
        kind="EXTRACTED_TEXT",
        generator="test",
        generator_version="1",
        status=DerivativeStatus.ACTIVE,
    )
    DocumentTextFragment.objects.create(derivative=derivative, ordinal=1, text=text)
    return submission


def _answer(submission, *, sure=True, names=(("Rahandusministeerium", "Rahandusministeerium"),)):
    rows = [{"name": n, "quote": q} for n, q in names]
    return FakeClient(
        lambda request: response(
            json.dumps({"items": [{"id": str(submission.pk), "sure": sure, "addressees": rows}]})
        )
    )


def _on():
    return switches.update(
        Helper.ADDRESSEES, enabled=True, matters=[], owners=[], batch_size=20, actor=None
    )


def _addressees(submission):
    return list(
        SubmissionRecipient.objects.filter(
            submission=submission, role=RecipientRole.ADDRESSEE
        ).values_list("organisation__name", flat=True)
    )


def test_a_sure_answer_in_the_letter_and_the_catalogue_fills_the_addressees():
    ministry = Organisation.objects.create(name="Rahandusministeerium")
    copy = Organisation.objects.create(name="Riigikogu majanduskomisjon")
    submission = _sent()
    SubmissionRecipient.objects.create(
        submission=submission, organisation=copy, role=RecipientRole.FOR_INFORMATION
    )

    result = addressees.run(_on(), 5, False, _answer(submission))

    assert (result.sent, result.kept) == (1, 1)
    assert _addressees(submission) == [ministry.name]
    assert SubmissionRecipient.objects.filter(
        submission=submission, organisation=copy, role=RecipientRole.FOR_INFORMATION
    ).exists(), "Teadmiseks is kept"
    fill = AddresseeFill.objects.get()
    assert fill.status == ProposalStatus.ACCEPTED and list(fill.organisations.all()) == [ministry]
    assert ChangeEvent.objects.filter(
        event_type=ChangeEventType.SUBMISSION_RECIPIENTS_CHANGED, actor=None
    ).exists()


@pytest.mark.parametrize(
    ("sure", "names", "why"),
    [
        (False, (("Rahandusministeerium", "Rahandusministeerium"),), addressees.NOT_SURE),
        (True, (), addressees.NONE_FOUND),
        (True, (("Rahandusministeerium", "Lugupeetud rahandusminister"),), "tsitaati"),
        (True, (("Kliimaministeerium", "Rahandusministeerium"),), "tsitaati"),
    ],
    ids=["not-sure", "none", "quote-not-in-letter", "name-not-in-quote"],
)
def test_anything_short_of_sure_and_checked_writes_nothing(sure, names, why):
    Organisation.objects.create(name="Rahandusministeerium")
    submission = _sent()

    addressees.run(_on(), 5, False, _answer(submission, sure=sure, names=names))

    assert _addressees(submission) == []
    fill = AddresseeFill.objects.get()
    assert fill.status == ProposalStatus.REJECTED and why in fill.rejected_why


def test_a_name_outside_the_catalogue_is_never_created():
    submission = _sent()

    addressees.run(_on(), 5, False, _answer(submission))

    assert _addressees(submission) == []
    assert not Organisation.objects.filter(name="Rahandusministeerium").exists()
    assert addressees.NOT_IN_CATALOGUE in AddresseeFill.objects.get().rejected_why


def test_an_opinion_with_addressees_or_already_asked_is_not_sent():
    ministry = Organisation.objects.create(name="Rahandusministeerium")
    has_one = _sent()
    SubmissionRecipient.objects.create(
        submission=has_one, organisation=ministry, role=RecipientRole.ADDRESSEE
    )
    asked = _sent()
    AddresseeFill.objects.create(submission=asked, status=ProposalStatus.REJECTED)

    eligible = addressees.eligible(_on())

    assert not eligible.filter(pk__in=[has_one.pk, asked.pk]).exists()


def test_it_runs_with_the_nightly_helpers_and_is_off_until_switched_on():
    assert Helper.ADDRESSEES in runner.NIGHTLY
    (result,) = runner.run(Helper.ADDRESSEES)
    assert result.state == runner.OFF


@pytest.mark.historical_migration
def test_the_addressees_migration_reverses_and_reapplies_over_a_fill_and_switched_on_helpers():
    """`ai_helpers/0007` over rows: reversed, it takes only its own switch (with its log)
    and its table; applied again, that switch comes back off and the others are untouched."""
    from app.ai_helpers.models import HelperSwitch
    from tests.test_ai_helpers_switches import _migrate_switches_to

    Organisation.objects.create(name="Rahandusministeerium")
    submission = _sent()
    other = switches.update(
        Helper.VALDKOND, enabled=True, matters=[], owners=[], batch_size=9, actor=None
    )
    addressees.run(_on(), 5, False, _answer(submission))
    assert AddresseeFill.objects.count() == 1
    try:
        _migrate_switches_to(("ai_helpers", "0006_the_survey_switch"))
        _migrate_switches_to(("ai_helpers", "0007_addressees"))
    finally:
        _migrate_switches_to(("ai_helpers", "0007_addressees"))

    assert HelperSwitch.objects.get(helper=Helper.ADDRESSEES).enabled is False
    assert AddresseeFill.objects.count() == 0
    other.refresh_from_db()
    assert other.enabled is True and other.batch_size == 9
