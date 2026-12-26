"""Deleting an opinion leaves a file that an e-mail on the Teema carried as well."""

from __future__ import annotations

import datetime as dt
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


def test_an_opinion_added_later_still_takes_its_file(normal_matter, specialist) -> None:
    """The Teema's own save is told by its moment; a minute later is another save."""
    ChangeEvent.objects.create(
        event_type=ChangeEventType.MATTER_CREATED,
        matter=normal_matter,
        occurred_at=timezone.now() - dt.timedelta(minutes=1),
    )
    opinion = _opinion(normal_matter, specialist, {"teine.pdf": corpus.government_pdf()})

    void_mistaken_registration(submission=opinion, actor=specialist, with_files=True)

    assert _live(normal_matter) == set()
