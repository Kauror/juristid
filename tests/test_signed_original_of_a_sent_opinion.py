"""A sent opinion keeps its signed original (docs/adr/0286).

`add_signed_original` is the one way a file joins an opinion after the send, and it
takes one thing only: a signed container that holds the letter itself, byte for byte.
Asserted here: what it adds and leaves alone, every refusal, that the ordinary route is
still shut after the send, and that `remove_signed_original` takes back this and nothing
else. All files are made up.
"""

from __future__ import annotations

import pathlib
import threading

import pytest
from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.audit.visibility import READER_LINE_EVENT_TYPES, change_log_event_types
from app.core.enums import Visibility
from app.core.errors import DomainError
from app.documents.containers import DDOC_MIME_TYPE, SIGNED_CONTAINER_MIME_TYPE
from app.documents.enums import DocumentRole
from app.documents.extraction import orchestrator
from app.documents.extraction.isolation import ParserUnavailable
from app.documents.models import Document, DocumentVersion
from app.documents.services import (
    evidence_storage,
    link_document_to_record,
    removal_refusal,
    remove_document,
)
from app.matters.closure_services import close_matter
from app.matters.timeline import matter_timeline
from app.reporting.opinions import opinion_facts
from app.submissions import services
from app.submissions.enums import SubmissionStatus
from app.submissions.models import Submission, SubmissionRecipient, SubmissionSentFile
from app.submissions.opinions import opinion_rail, unregistered_opinion_documents
from app.submissions.services import (
    ALREADY_A_SENT_FILE,
    CONTAINER_HOLDS_ANOTHER_FILE,
    FILE_IS_A_DRAFTS_LETTER,
    NOT_A_SIGNED_CONTAINER,
    NOT_ADDED_AS_SIGNED_ORIGINAL,
    REMOVED_DOCUMENT_IS_NOT_EVIDENCE,
    SENT_FILES_ONLY_BEFORE_SENDING,
    SIGNED_CONTAINER_UNREADABLE,
    SIGNED_ORIGINAL_ONLY_AFTER_SENDING,
    WORKING_DOCUMENT_IS_NOT_EVIDENCE,
    add_signed_original,
    bind_further_sent_files,
    create_submission,
    register_sent_opinion,
    remove_signed_original,
    select_final_evidence,
    withdraw_submission,
)
from tests import factories
from tests.synthetic_containers import plain_zip, signed_container
from tests.test_ddoc_container import ddoc

pytestmark = pytest.mark.django_db

LETTER = b"%PDF-1.4 arvamus"  # what `factories.send_opinion_through_services` sends

SIGNED_ORIGINAL_EVENTS = frozenset(
    {
        ChangeEventType.SUBMISSION_SIGNED_ORIGINAL_ADDED,
        ChangeEventType.SUBMISSION_SIGNED_ORIGINAL_REMOVED,
    }
)


@pytest.fixture
def matter(specialist):
    return factories.MatterFactory(owner=specialist, stage=None)


@pytest.fixture
def opinion(matter, specialist, evidence_root):
    return factories.send_opinion_through_services(matter, specialist)


@pytest.fixture
def container(matter, capture_evidence):
    def make(content: bytes | None = None, **kwargs) -> DocumentVersion:
        return capture_evidence(
            kwargs.pop("matter", matter),
            signed_container(document=LETTER) if content is None else content,
            kwargs.pop("filename", "arvamus.asice"),
            kwargs.pop("mime_type", SIGNED_CONTAINER_MIME_TYPE),
            role=DocumentRole.LEGACY_MATERIAL,
            **kwargs,
        )

    return make


def _row(instance) -> dict:
    return type(instance)._base_manager.filter(pk=instance.pk).values().get()


def _refused(opinion, version, why) -> None:
    """Refused for this reason, with no row, no event and the opinion as it was."""
    before, events = _row(opinion), ChangeEvent.objects.count()
    rows = SubmissionSentFile.objects.count()
    with pytest.raises(DomainError) as refusal, transaction.atomic():
        add_signed_original(submission=opinion, version=version)
    assert str(refusal.value) == why
    assert SubmissionSentFile.objects.count() == rows
    assert ChangeEvent.objects.count() == events
    assert _row(opinion) == before


# -- what it does ----------------------------------------------------------


@pytest.mark.parametrize(
    ("filename", "mime_type", "content"),
    [
        ("a.asice", SIGNED_CONTAINER_MIME_TYPE, signed_container(document=LETTER)),
        ("a.bdoc", SIGNED_CONTAINER_MIME_TYPE, signed_container(document=LETTER)),
        ("a.ddoc", DDOC_MIME_TYPE, ddoc({"kiri.pdf": LETTER, "lisa.txt": b"lisa"})),
    ],
)
def test_the_container_joins_the_letter_and_nothing_else_moves(
    matter, opinion, specialist, organisation, container, filename, mime_type, content
):
    SubmissionRecipient.objects.create(submission=opinion, organisation=organisation)
    version = container(content, filename=filename, mime_type=mime_type)
    before, letter = _row(opinion), _row(opinion.final_version)
    stored, matter_row = _row(version), _row(matter)
    facts = opinion_facts(specialist)
    recipients = list(SubmissionRecipient.objects.values())
    known = set(ChangeEvent.objects.values_list("pk", flat=True))

    row = add_signed_original(submission=opinion, version=version, actor=specialist)

    assert (row.submission_id, row.version_id, row.position) == (opinion.pk, version.pk, 1)
    assert _row(opinion) == before and _row(opinion.final_version) == letter
    assert _row(version) == stored and _row(matter) == matter_row
    assert opinion_facts(specialist) == facts
    assert list(SubmissionRecipient.objects.values()) == recipients
    event = ChangeEvent.objects.exclude(pk__in=known).get()
    assert event.event_type == ChangeEventType.SUBMISSION_SIGNED_ORIGINAL_ADDED
    assert (event.object_id, event.actor, event.matter) == (opinion.pk, specialist, matter)
    assert event.payload == {
        "sent_file": str(row.pk),
        "version": str(version.pk),
        "sha256": version.sha256,
        "position": 1,
    }


def test_a_reader_sees_one_opinion_with_both_files(matter, opinion, specialist, container):
    version = container()
    add_signed_original(submission=opinion, version=version)

    (line,) = opinion_rail(matter, viewer=specialist)
    assert line.document.pk == opinion.final_version.document_id
    assert [document.pk for document in line.further] == [version.document_id]
    assert unregistered_opinion_documents(matter, viewer=specialist) == []
    sends = [i for i in matter_timeline(matter=matter, user=specialist)[0] if i.submission]
    assert len(sends) == 1 and len(sends[0].files) == 2
    assert removal_refusal(version.document)


def test_it_takes_the_place_after_the_files_the_letter_went_out_with(
    matter, specialist, organisation, capture_evidence, container
):
    letter = capture_evidence(matter, LETTER, "kiri.pdf", "application/pdf")
    annex = capture_evidence(matter, b"%PDF-1.4 lisa", "lisa.pdf", "application/pdf")
    opinion = register_sent_opinion(
        document=letter.document,
        version=letter,
        title="Arvamus",
        actor=specialist,
        recipients=[organisation],
        sent_at=timezone.now(),
        sent_at_precision="DATE",
        further_versions=[annex],
    )
    assert add_signed_original(submission=opinion, version=container()).position == 2


def test_a_closed_matter_is_not_refused(matter, opinion, specialist, container):
    version = container()
    close_matter(matter=matter, disposition="COMPLETED", actor=specialist)
    before = _row(matter)
    assert add_signed_original(submission=opinion, version=version).pk
    assert _row(matter) == before and before["is_open"] is False


def test_no_history_says_it_came(matter, opinion, specialist, container, client):
    """The file is simply there (owner, 2.1.2027): recorded for the undo, shown nowhere."""
    version = container()
    client.force_login(specialist)
    pages = [reverse(f"matters:{n}", args=[matter.pk]) for n in ("matter_detail", "matter_changes")]
    add_signed_original(submission=opinion, version=version)
    remove_signed_original(submission=opinion, version=version)
    add_signed_original(submission=opinion, version=version)
    kept = ChangeEvent.objects.filter(event_type__in=SIGNED_ORIGINAL_EVENTS)
    assert kept.count() == 3
    assert not SIGNED_ORIGINAL_EVENTS & (change_log_event_types() | READER_LINE_EVENT_TYPES)
    for url in pages:
        text = client.get(url).content.decode()
        assert not [e.get_event_type_display() for e in kept if e.get_event_type_display() in text]


# -- what it refuses -------------------------------------------------------


def test_a_draft_is_refused(matter, specialist, container):
    draft = create_submission(matter=matter, title="Mustand", actor=specialist)
    _refused(draft, container(), SIGNED_ORIGINAL_ONLY_AFTER_SENDING)


def test_a_withdrawn_opinion_is_refused(opinion, specialist, container):
    withdraw_submission(submission=opinion, actor=specialist, reason="näidis")
    _refused(opinion, container(), SIGNED_ORIGINAL_ONLY_AFTER_SENDING)


def test_an_opinion_without_a_letter_is_refused(opinion, container, monkeypatch):
    """The database refuses such a row, so the locked one is made up here."""

    def without_letter(pk):
        found = Submission.objects.get(pk=pk)
        found.final_version = None
        return found

    monkeypatch.setattr(services, "lock_submission_for_evidence_integrity", without_letter)
    _refused(opinion, container(), SIGNED_ORIGINAL_ONLY_AFTER_SENDING)


def test_a_container_on_another_matter_is_refused(opinion, container):
    version = container(matter=factories.MatterFactory())
    _refused(opinion, version, "Tõend peab kuuluma sama teema juurde.")


def test_a_removed_file_is_refused(opinion, specialist, container):
    version = container()
    remove_document(document=version.document, actor=specialist)
    _refused(opinion, version, REMOVED_DOCUMENT_IS_NOT_EVIDENCE)


def test_a_working_document_is_refused(opinion, container):
    version = container()
    link_document_to_record(document=version.document, record=opinion)
    _refused(opinion, version, WORKING_DOCUMENT_IS_NOT_EVIDENCE)


def test_a_file_less_restricted_than_the_opinion_is_refused(opinion, container):
    Document.objects.filter(pk=opinion.final_version.document_id).update(
        visibility_override=Visibility.RESTRICTED
    )
    Submission.objects.filter(pk=opinion.pk).update(visibility_override=Visibility.RESTRICTED)
    with pytest.raises(DomainError, match="vähem piiratud"):
        add_signed_original(submission=opinion, version=container())
    assert not SubmissionSentFile.objects.exists()
    version = container(visibility_override=Visibility.RESTRICTED)
    assert add_signed_original(submission=opinion, version=version).pk


@pytest.mark.parametrize(
    ("filename", "mime_type", "content"),
    [
        ("kiri.pdf", "application/pdf", LETTER),  # the very bytes, but no container
        ("pakk.zip", "application/zip", plain_zip()),
        ("kiri.asice", "application/pdf", signed_container(document=LETTER)),
    ],
)
def test_what_is_not_a_container_is_refused(opinion, container, filename, mime_type, content):
    version = container(content, filename=filename, mime_type=mime_type)
    _refused(opinion, version, NOT_A_SIGNED_CONTAINER)


def test_another_letter_inside_is_refused_whatever_its_name(opinion, container):
    content = signed_container(document=LETTER + b" ", document_name="arvamus.pdf")
    _refused(opinion, container(content), CONTAINER_HOLDS_ANOTHER_FILE)


@pytest.mark.parametrize(
    ("filename", "mime_type", "content"),
    [
        ("katki.asice", SIGNED_CONTAINER_MIME_TYPE, signed_container(document=LETTER)[:200]),
        ("vale.asice", SIGNED_CONTAINER_MIME_TYPE, signed_container(media_type=b"application/x")),
        ("katki.ddoc", DDOC_MIME_TYPE, ddoc({"kiri.pdf": LETTER})[:-20]),
    ],
)
def test_an_unreadable_container_is_refused(opinion, container, filename, mime_type, content):
    version = container(content, filename=filename, mime_type=mime_type)
    _refused(opinion, version, SIGNED_CONTAINER_UNREADABLE)


@pytest.mark.parametrize(
    "ceiling", ["EXTRACTION_MAX_ARCHIVE_MEMBERS", "EXTRACTION_MAX_UNCOMPRESSED_BYTES"]
)
def test_a_container_over_the_readers_limits_is_refused(opinion, container, settings, ceiling):
    version = container()
    setattr(settings, ceiling, 1)
    _refused(opinion, version, SIGNED_CONTAINER_UNREADABLE)


def test_a_reader_that_cannot_be_reached_is_a_refusal(opinion, container, monkeypatch):
    def gone(*args, **kwargs):
        raise ParserUnavailable("näidis")

    monkeypatch.setattr(orchestrator, "parse_isolated", gone)
    _refused(opinion, container(), SIGNED_CONTAINER_UNREADABLE)


def test_stored_bytes_that_are_not_the_recorded_ones_are_refused(opinion, container):
    version = container(signed_container(document=b"%PDF-1.4 muu"))
    path = pathlib.Path(evidence_storage().path(version.storage_key))
    path.chmod(0o644)
    path.write_bytes(signed_container(document=LETTER))
    _refused(opinion, version, SIGNED_CONTAINER_UNREADABLE)


def test_a_missing_stored_file_is_refused(opinion, container):
    version = container()
    path = pathlib.Path(evidence_storage().path(version.storage_key))
    path.chmod(0o644)
    path.unlink()
    _refused(opinion, version, SIGNED_CONTAINER_UNREADABLE)


def test_a_container_already_bound_is_refused(matter, opinion, specialist, container):
    version = container()
    add_signed_original(submission=opinion, version=version)
    _refused(opinion, version, ALREADY_A_SENT_FILE)
    second = factories.send_opinion_through_services(matter, specialist)
    _refused(second, version, ALREADY_A_SENT_FILE)


def test_a_container_that_is_itself_a_sent_letter_is_refused(
    matter, opinion, specialist, organisation, container
):
    version = container()
    register_sent_opinion(
        document=version.document,
        version=version,
        title="Teine",
        actor=specialist,
        recipients=[organisation],
        sent_at=timezone.now(),
        sent_at_precision="DATE",
    )
    _refused(opinion, version, ALREADY_A_SENT_FILE)


def test_a_drafts_chosen_letter_is_refused(matter, opinion, specialist, container):
    version = container()
    draft = create_submission(matter=matter, title="Mustand", actor=specialist)
    select_final_evidence(submission=draft, version=version, actor=specialist)
    _refused(opinion, version, FILE_IS_A_DRAFTS_LETTER)


def test_the_ordinary_route_is_still_shut_after_the_send(opinion, container):
    with pytest.raises(DomainError, match=SENT_FILES_ONLY_BEFORE_SENDING):
        bind_further_sent_files(submission=opinion, versions=[container()])
    assert not SubmissionSentFile.objects.exists()


# -- taking it back --------------------------------------------------------


def test_taking_it_back_leaves_the_opinion_and_the_file(opinion, specialist, container):
    version = container()
    before = _row(opinion)
    row = add_signed_original(submission=opinion, version=version)

    remove_signed_original(submission=opinion, version=version, actor=specialist)

    assert not SubmissionSentFile.objects.exists()
    assert _row(opinion) == before
    assert not Document.objects.get(pk=version.document_id).is_removed
    event = ChangeEvent.objects.get(event_type=ChangeEventType.SUBMISSION_SIGNED_ORIGINAL_REMOVED)
    assert event.payload["sent_file"] == str(row.pk) and event.actor == specialist
    with pytest.raises(DomainError, match=NOT_ADDED_AS_SIGNED_ORIGINAL):
        remove_signed_original(submission=opinion, version=version)
    assert add_signed_original(submission=opinion, version=version).position == 1


def test_a_file_recorded_with_the_send_cannot_be_taken_off_this_way(
    matter, specialist, organisation, capture_evidence, container
):
    letter = capture_evidence(matter, LETTER, "kiri.pdf", "application/pdf")
    version = container()
    opinion = register_sent_opinion(
        document=letter.document,
        version=letter,
        title="Arvamus",
        actor=specialist,
        recipients=[organisation],
        sent_at=timezone.now(),
        sent_at_precision="DATE",
        further_versions=[version],
    )
    for sent in (version, letter):
        with pytest.raises(DomainError, match=NOT_ADDED_AS_SIGNED_ORIGINAL):
            remove_signed_original(submission=opinion, version=sent)
    assert SubmissionSentFile.objects.count() == 1


# -- two at once -----------------------------------------------------------


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_two_at_once_add_it_once(opinion, container):
    version, results, barrier = container(), [], threading.Barrier(2)

    def add():
        try:
            barrier.wait(timeout=10)
            add_signed_original(submission=opinion, version=version)
            results.append("added")
        except DomainError as refusal:
            results.append(str(refusal))
        finally:
            connection.close()

    threads = [threading.Thread(target=add) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(results) == sorted(["added", ALREADY_A_SENT_FILE])
    assert SubmissionSentFile.objects.count() == 1
    assert Submission.objects.get(pk=opinion.pk).status == SubmissionStatus.SENT
