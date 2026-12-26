"""Deleting an opinion leaves a file that an e-mail on the Teema carried as well."""

from __future__ import annotations

import datetime as dt
import itertools
import zipfile

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.documents.email_intake import attachments_of
from app.documents.extraction.orchestrator import extract_document_version
from app.documents.models import Document
from app.documents.services import link_document_to_record
from app.matters.workspace import add_matter_koda_opinion
from app.submissions.models import Submission
from app.submissions.services import void_mistaken_registration
from tests import factories
from tests import synthetic_corpus as corpus
from tests.test_koda_proposal_create_flow import pdf, sent_fields
from tests.test_left_out_attachments import ASICE, EML, message, package

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("evidence_root")]


def _opinion(matter, author, files: dict[str, bytes]):
    return add_matter_koda_opinion(
        matter=matter,
        author=author,
        uploads=[SimpleUploadedFile(name, content) for name, content in files.items()],
        recipients=[factories.OrganisationFactory()],
        sent_on=timezone.localdate() - dt.timedelta(days=1),
    ).record


def _live(matter) -> set[str]:
    return set(
        Document.objects.filter(matter=matter, removed_at__isnull=True).values_list(
            "title", flat=True
        )
    )


def test_the_message_keeps_its_file(normal_matter, capture_evidence, specialist) -> None:
    opinion = _opinion(normal_matter, specialist, {"arvamus.pdf": corpus.government_pdf()})
    mail = capture_evidence(
        normal_matter, message({"arvamus.pdf": corpus.government_pdf()}), "kiri.eml", EML
    )
    extract_document_version(mail)

    void_mistaken_registration(submission=opinion, actor=specialist, with_files=True)

    assert _live(normal_matter) == {"arvamus.pdf", mail.document.title}
    assert attachments_of(mail, viewer=specialist).count() == 1


def test_a_container_sent_with_the_opinion_holds_nothing_back(normal_matter, specialist) -> None:
    letter = corpus.government_pdf()
    signed = package({"mimetype": ASICE.encode(), "arvamus.pdf": letter}, method=zipfile.ZIP_STORED)
    opinion = _opinion(
        normal_matter, specialist, {"arvamus.pdf": letter, "allkirjastatud.asice": signed}
    )
    (container,) = Document.objects.filter(matter=normal_matter, title="allkirjastatud.asice")
    extract_document_version(container.current_version)

    void_mistaken_registration(submission=opinion, actor=specialist, with_files=True)

    assert _live(normal_matter) == set()


def _signed(letter: bytes, *, extra: bytes = b"") -> bytes:
    files = {"mimetype": ASICE.encode(), "kiri.pdf": letter}
    if extra:
        files["lisa.pdf"] = extra
    return package(files, method=zipfile.ZIP_STORED)


def _filed_as_a_container(matter, author, content: bytes):
    """An opinion filed as a signed container, whose files have been read out of it."""
    opinion = _opinion(matter, author, {"arvamus.asice": content})
    extract_document_version(opinion.final_version)
    return opinion


def test_the_letter_inside_the_container_leaves_with_it(normal_matter, specialist) -> None:
    opinion = _filed_as_a_container(normal_matter, specialist, _signed(corpus.government_pdf()))
    assert _live(normal_matter) == {"arvamus.asice", "kiri.pdf"}

    void_mistaken_registration(submission=opinion, actor=specialist, with_files=True)

    assert _live(normal_matter) == set()
    # Removed, never destroyed.
    assert Document.objects.filter(matter=normal_matter, removed_at__isnull=False).count() == 2


@pytest.mark.parametrize("other", ["e-mail", "container"])
def test_the_letter_stays_when_something_else_carried_it(
    other, normal_matter, capture_evidence, specialist
) -> None:
    letter = corpus.government_pdf()
    opinion = _filed_as_a_container(normal_matter, specialist, _signed(letter))
    content, name, mime_type = (
        (message({"kiri.pdf": letter}), "saabunud.eml", EML)
        if other == "e-mail"
        else (_signed(letter, extra=letter + b"\n%2\n"), "teine.asice", ASICE)
    )
    source = capture_evidence(normal_matter, content, name, mime_type)
    extract_document_version(source)

    void_mistaken_registration(submission=opinion, actor=specialist, with_files=True)

    live = _live(normal_matter)
    assert "kiri.pdf" in live
    assert "arvamus.asice" not in live


def test_a_letter_somebody_had_added_themselves_stays(
    normal_matter, capture_evidence, specialist
) -> None:
    letter = corpus.government_pdf()
    own = capture_evidence(normal_matter, letter, "kiri.pdf", "application/pdf")
    opinion = _filed_as_a_container(normal_matter, specialist, _signed(letter))

    void_mistaken_registration(submission=opinion, actor=specialist, with_files=True)

    assert list(Document.objects.filter(matter=normal_matter, removed_at__isnull=True)) == [
        own.document
    ]


def test_a_letter_another_record_uses_stays(normal_matter, specialist) -> None:
    opinion = _filed_as_a_container(normal_matter, specialist, _signed(corpus.government_pdf()))
    letter = Document.objects.get(matter=normal_matter, title="kiri.pdf")
    entry = factories.EntryFactory(matter=normal_matter, author=specialist)
    link_document_to_record(document=letter, record=entry, actor=specialist)

    void_mistaken_registration(submission=opinion, actor=specialist, with_files=True)

    assert _live(normal_matter) == {"kiri.pdf"}


def test_files_added_with_a_new_teema_stay(client, specialist) -> None:
    ministry = factories.OrganisationFactory()
    client.force_login(specialist)
    client.post(
        reverse("matters:matter_create"),
        sent_fields("Oma pöördumine", ministry, files=[pdf("kiri.pdf"), pdf("lisa.pdf", "Lisa")]),
    )
    opinion = Submission.objects.get(matter__title="Oma pöördumine")
    before = _live(opinion.matter)
    assert len(before) == 2

    void_mistaken_registration(submission=opinion, actor=specialist, with_files=True)

    assert _live(opinion.matter) == before


def test_files_recorded_long_after_their_new_teema_stay(client, specialist, monkeypatch) -> None:
    """A large file or a slow disk: every row is written a minute after the one before."""
    start = timezone.now()
    minutes = itertools.count()
    monkeypatch.setattr(
        ChangeEvent._meta.get_field("occurred_at"),
        "_get_default",
        lambda: start + dt.timedelta(minutes=next(minutes)),
    )
    ministry = factories.OrganisationFactory()
    client.force_login(specialist)
    client.post(
        reverse("matters:matter_create"),
        sent_fields("Oma pöördumine", ministry, files=[pdf("kiri.pdf"), pdf("lisa.pdf", "Lisa")]),
    )
    opinion = Submission.objects.get(matter__title="Oma pöördumine")
    before = _live(opinion.matter)
    assert len(before) == 2
    events = ChangeEvent.objects.filter(matter=opinion.matter).order_by("occurred_at")
    created = events.get(event_type=ChangeEventType.MATTER_CREATED)
    filed = events.filter(event_type=ChangeEventType.DOCUMENT_CREATED).first()
    assert filed.occurred_at - created.occurred_at >= dt.timedelta(minutes=1)
    # «Teema loodud» names the files' save and is still a row of its own.
    assert created.operation_id is None
    assert created.payload["files_operation_id"] == str(filed.operation_id)

    # An opinion added to the same Teema afterwards still takes its own file.
    later = _opinion(opinion.matter, specialist, {"teine.pdf": corpus.government_pdf()})
    void_mistaken_registration(submission=later, actor=specialist, with_files=True)
    assert _live(opinion.matter) == before

    void_mistaken_registration(submission=opinion, actor=specialist, with_files=True)
    assert _live(opinion.matter) == before


def test_an_opinion_added_later_still_takes_its_file(normal_matter, specialist) -> None:
    """An older «Teema loodud» names no save: the moment tells, and a minute later is another."""
    ChangeEvent.objects.create(
        event_type=ChangeEventType.MATTER_CREATED,
        matter=normal_matter,
        occurred_at=timezone.now() - dt.timedelta(minutes=1),
    )
    opinion = _opinion(normal_matter, specialist, {"teine.pdf": corpus.government_pdf()})

    void_mistaken_registration(submission=opinion, actor=specialist, with_files=True)

    assert _live(normal_matter) == set()
