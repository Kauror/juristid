"""Helper 2: «mida koda ütles», one line per sent opinion (docs/adr/0255 §3.2, §5).

The line must rest on a passage found word for word in the opinion; restricted
opinions never leave; contact details are removed before the text is sent; the
line is accepted at once and fills an empty Kokkuvõte, never a person's (owner,
16.12.2026). Every request goes to a fake client.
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
from app.documents.enums import DerivativeStatus, DocumentRole
from app.documents.models import DocumentVersion
from app.documents.services import add_evidence_version, create_document
from app.legacy_import.audit_corrections import MISSING_FILE_MARK, MISSING_FILE_TEXT
from app.submissions.models import SubmissionSentFile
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


def _read(version, text: str) -> None:
    derivative = DocumentDerivative.objects.create(
        version=version,
        kind="EXTRACTED_TEXT",
        generator="test",
        generator_version="1",
        status=DerivativeStatus.ACTIVE,
    )
    DocumentTextFragment.objects.create(derivative=derivative, ordinal=1, text=text)


def _sent(text: str = TEXT, **matter):
    actor = factories.UserFactory()
    submission = factories.send_opinion_through_services(factories.MatterFactory(**matter), actor)
    _read(submission.final_version, text)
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
def _waiting():
    """A line as the helper left it before the owner's 16.12.2026 change."""
    line = OpinionLine.objects.get()
    line.status = ProposalStatus.PENDING
    line.decided_at = None
    line.save()
    return line


def _clear(submission, summary=""):
    type(submission).objects.filter(pk=submission.pk).update(summary=summary)


@pytest.mark.django_db
def test_a_line_resting_on_a_real_passage_fills_an_empty_summary_without_a_person():
    submission = _sent()
    _clear(submission)
    result = koda_said.run(_on(), 5, False, _answer(submission))
    assert (result.sent, result.kept) == (1, 1)
    line = OpinionLine.objects.get()
    assert line.status == ProposalStatus.ACCEPTED and line.decided_by is None
    assert line.decided_at is not None
    submission.refresh_from_db()
    assert submission.summary == "Koda tegi ettepaneku jätta § 3 välja."
    assert koda_said.ai_written([submission]) == {submission.pk}


@pytest.mark.django_db
def test_a_summary_a_person_wrote_is_never_replaced():
    submission = _sent()
    _clear(submission, "Koda ei toeta eelnõud.")
    koda_said.run(_on(), 5, False, _answer(submission))
    submission.refresh_from_db()
    assert submission.summary == "Koda ei toeta eelnõud."
    assert koda_said.ai_written([submission]) == set()


@pytest.mark.django_db
def test_an_opinion_with_a_summary_is_not_sent_to_the_model():
    submission = _sent()
    _clear(submission, "Koda ei toeta eelnõud.")
    assert not koda_said.eligible(_on()).filter(pk=submission.pk).exists()
    _clear(submission, "  ")
    assert koda_said.eligible(_on()).filter(pk=submission.pk).exists()


@pytest.mark.django_db
def test_a_persons_edit_of_the_ai_summary_drops_the_mark():
    submission = _sent()
    _clear(submission)
    koda_said.run(_on(), 5, False, _answer(submission))
    _clear(submission, "Koda tegi ettepaneku jätta § 3 välja ja lühendada tähtaega.")
    submission.refresh_from_db()
    assert koda_said.ai_written([submission]) == set()


@pytest.mark.django_db
def test_the_one_off_step_accepts_waiting_lines_and_fills_empty_summaries():
    from io import StringIO

    from django.core.management import call_command

    submission = _sent()
    _clear(submission)
    koda_said.run(_on(), 5, False, _answer(submission))
    _clear(submission)
    _waiting()
    out = StringIO()
    call_command("fill_opinion_summaries", stdout=out)
    assert json.loads(out.getvalue()) == {"accepted": 1, "filled": 1}
    submission.refresh_from_db()
    assert submission.summary == "Koda tegi ettepaneku jätta § 3 välja."
    assert OpinionLine.objects.get().status == ProposalStatus.ACCEPTED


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
    line = _waiting()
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
    line = _waiting()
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
    _waiting()
    html = client.get(reverse("haldus:ai_helpers")).content.decode()
    assert "Koda tegi ettepaneku jätta § 3 välja." in html
    line = OpinionLine.objects.get()
    client.post(
        reverse("haldus:ai_helpers_koda_said_decide", kwargs={"pk": line.pk}),
        {"otsus": "kinnita", "rida": "Koda soovib § 3 välja jätta."},
    )
    line.refresh_from_db()
    assert line.status == ProposalStatus.ACCEPTED and line.line == "Koda soovib § 3 välja jätta."


@pytest.mark.django_db
def test_the_one_off_ask_takes_open_teemad_only(monkeypatch):
    from io import StringIO

    from django.core.management import call_command

    open_one = _sent()
    closed = _sent()
    from django.utils import timezone

    type(closed.matter).objects.filter(pk=closed.matter_id).update(
        is_open=False, closed_at=timezone.now(), disposition="COMPLETED"
    )
    for s in (open_one, closed):
        _clear(s)
    _on()
    asked: list = []

    def fake_run(switch, limit, dry_run, client=None, *, open_only=False):
        asked.append(
            set(koda_said.eligible(switch, open_only=open_only).values_list("pk", flat=True))
        )
        return koda_said.runner.Result(Helper.KODA_SAID)

    monkeypatch.setattr(koda_said, "ask", fake_run)
    call_command("fill_opinion_summaries", "--ask-open-teemad", "100", stdout=StringIO())
    assert asked == [{open_one.pk}]


@pytest.mark.django_db
def test_the_ai_summary_is_written_into_the_teemas_history_without_a_person():
    """Through the audited correction service: a `SUBMISSION_CORRECTED` event with no
    actor, as for the other helpers' writes (code QA w3-03)."""
    from app.audit.enums import ChangeEventType
    from app.audit.models import ChangeEvent

    submission = _sent()
    _clear(submission)
    before = set(ChangeEvent.objects.values_list("pk", flat=True))

    koda_said.run(_on(), 5, False, _answer(submission))

    (event,) = ChangeEvent.objects.exclude(pk__in=before).filter(object_id=submission.pk)
    assert event.event_type == ChangeEventType.SUBMISSION_CORRECTED
    assert event.actor is None and event.matter_id == submission.matter_id
    assert set(event.payload["to"]) == {"summary"}


@pytest.mark.django_db
def test_filling_never_replaces_a_summary_a_person_wrote_after_the_line():
    """The guard in `fill_summary` itself: the nightly run never reaches it for such an
    opinion (`eligible` skips it), but `apply_waiting` re-fills every accepted line
    (code QA w3-05)."""
    from app.audit.models import ChangeEvent

    submission = _sent()
    _clear(submission)
    koda_said.run(_on(), 5, False, _answer(submission))
    _clear(submission, "Koda ei toeta eelnõud.")
    line = OpinionLine.objects.get()
    events = ChangeEvent.objects.count()

    assert koda_said.fill_summary(line) is False
    assert koda_said.apply_waiting() == {"accepted": 0, "filled": 0}

    submission.refresh_from_db()
    assert submission.summary == "Koda ei toeta eelnõud."
    assert ChangeEvent.objects.count() == events


def _missing_file_note():
    """An opinion whose only file is the note Juristid wrote in place of a lost letter."""
    note = MISSING_FILE_TEXT.format(
        kirja_id="V2014-0074", day="10.03.2014", recipient="Rahandusministeerium", title="Arvamus"
    )
    submission = _sent(note)
    DocumentVersion.objects.filter(pk=submission.final_version_id).update(
        source_identifier=f"postipoiss:V2014-0074{MISSING_FILE_MARK}"
    )
    _clear(submission)
    return submission


@pytest.mark.django_db
def test_an_opinion_whose_only_file_says_the_letter_is_missing_is_not_asked_about():
    submission = _missing_file_note()
    result = koda_said.run(_on(), 5, False, _answer(submission))
    assert (result.considered, result.sent) == (0, 0)
    assert not OpinionLine.objects.exists()


@pytest.mark.django_db
def test_missing_file_notes_take_no_place_among_the_nights_items():
    """`ask` looks at three times the limit, so notes left in the list would hide older letters."""
    letter = _sent()
    _clear(letter)
    for _ in range(3):
        _missing_file_note()
    result = koda_said.run(_on(), 1, False, _answer(letter))
    assert (result.sent, result.kept) == (1, 1)


@pytest.mark.django_db
def test_a_letter_that_speaks_of_a_missing_file_is_still_read():
    submission = _sent(f"Koja arvamus: fail puudub. {TEXT}")
    _clear(submission)
    assert koda_said.run(_on(), 5, False, _answer(submission)).kept == 1


@pytest.mark.django_db
def test_a_letter_added_beside_the_note_is_read():
    submission = _missing_file_note()
    document = create_document(
        matter=submission.matter, title="Kiri", role=DocumentRole.KODA_SUBMISSION_FINAL
    )
    version = add_evidence_version(
        document=document,
        content=b"%PDF-1.4 kiri",
        original_filename="kiri.pdf",
        mime_type="application/pdf",
    )
    _read(version, TEXT)
    SubmissionSentFile.objects.create(submission=submission, version=version, position=2)
    assert koda_said.run(_on(), 5, False, _answer(submission)).kept == 1
