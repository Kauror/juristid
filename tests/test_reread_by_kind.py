"""`rebuild_document_derivatives --kind`: older Word and PowerPoint files read again.

A new text changes what search finds and nothing else: no AI helper asks again, no
document, version, Teema or audit row moves, and a file that gives nothing keeps its text.
"""

from __future__ import annotations

import io
import signal

import pytest
from django.apps import apps
from django.core.management import CommandError, call_command

from app.ai_helpers import koda_said, proposal_listing, switches
from app.ai_helpers.enums import Helper, ListingState
from app.ai_helpers.models import OpinionListing
from app.documents import rereading
from app.documents.containers import SIGNED_CONTAINER_MIME_TYPE
from app.documents.derivatives import (
    DocumentDerivative,
    DocumentTextFragment,
    EmailAttachmentLink,
)
from app.documents.enums import DerivativeStatus, ExtractionState
from app.documents.extraction import orchestrator
from app.documents.extraction.isolation import ParserUnavailable
from app.search.indexing import refresh_document_version
from app.search.models import SearchDocument
from app.submissions.services import attach_final_evidence, create_submission, mark_submission_sent
from tests import factories
from tests import synthetic_corpus as corpus
from tests.synthetic_containers import signed_container

pytestmark = pytest.mark.django_db

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
PDF = "application/pdf"
OLD_TEXT = "Koja märkused eelnõu kohta."


def _as_read_before(version) -> None:
    """The version's text as the reader's earlier version left it: shorter, and marked 1."""
    held = version.derivatives.get(kind="EXTRACTED_TEXT", status=DerivativeStatus.ACTIVE)
    held.fragments.all().delete()
    DocumentTextFragment.objects.create(
        derivative=held, ordinal=1, text=OLD_TEXT, character_count=len(OLD_TEXT)
    )
    DocumentDerivative.objects.filter(pk=held.pk).update(
        generator_version="1", character_count=len(OLD_TEXT), fragment_count=1
    )
    refresh_document_version(version)


@pytest.fixture
def older(normal_matter, capture_evidence, extract):
    """One Word and one PowerPoint file read by the earlier reader, and a PDF."""
    made = {}
    for name, content, mime in (
        ("kiri.docx", corpus.draft_docx(), DOCX),
        ("esitlus.pptx", corpus.briefing_pptx(), PPTX),
        ("kiri.pdf", corpus.government_pdf(), PDF),
    ):
        version = capture_evidence(normal_matter, content, name, mime)
        assert extract(version).state == ExtractionState.DONE
        _as_read_before(version)
        version.refresh_from_db()
        made[name.rsplit(".", 1)[1]] = version
    return made


def _run(*args: str) -> str:
    out = io.StringIO()
    call_command("rebuild_document_derivatives", *args, stdout=out)
    return out.getvalue()


def _text(version) -> str:
    return "\n".join(
        DocumentTextFragment.objects.filter(
            derivative__version=version, derivative__status=DerivativeStatus.ACTIVE
        )
        .order_by("ordinal")
        .values_list("text", flat=True)
    )


def _rows(version) -> list:
    return list(DocumentDerivative.objects.filter(version=version).order_by("pk").values()) + list(
        type(version).objects.filter(pk=version.pk).values()
    )


def test_a_dry_run_counts_and_changes_nothing(older):
    before = [_rows(v) for v in older.values()]

    said = _run("--kind", "docx", "--kind", "pptx", "--dry-run")

    assert "docx: 1 files, 1 to read again" in said
    assert "pptx: 1 files, 1 to read again" in said
    assert [_rows(v) for v in older.values()] == before


def test_only_the_chosen_kinds_are_read_and_search_finds_the_new_words(older):
    said = _run("--kind", "docx", "--kind", "pptx")

    assert "longer: 2" in said and "Still on an earlier reader: 0" in said
    assert corpus.ONLY_IN_DOCX_TABLE in _text(older["docx"])
    assert corpus.ONLY_ON_PPTX_SLIDE_3 in _text(older["pptx"])
    assert _text(older["pdf"]) == OLD_TEXT
    for kind, word in (("docx", corpus.ONLY_IN_DOCX_TABLE), ("pptx", corpus.ONLY_ON_PPTX_SLIDE_3)):
        assert SearchDocument.objects.filter(
            document_version=older[kind], body_text__contains=word
        ).exists()
        assert older[kind].derivatives.exclude(status=DerivativeStatus.ACTIVE).count() == 0


def test_a_stopped_run_continues_where_it_was(older, monkeypatch):
    assert "Stopped: limit. Still on an earlier reader: 1" in _run(
        "--kind", "docx", "--kind", "pptx", "--limit", "1"
    )
    read = []
    kept = rereading.reread
    monkeypatch.setattr(rereading, "reread", lambda pk, kinds: read.append(pk) or kept(pk, kinds))

    assert "Still on an earlier reader: 0" in _run("--kind", "docx", "--kind", "pptx")
    assert len(read) == 1
    assert "Read again: none" in _run("--kind", "docx", "--kind", "pptx")


def test_a_request_to_stop_ends_the_run_after_the_file_it_is_on(older, monkeypatch):
    kept = rereading.reread

    def asked_meanwhile(pk, kinds):
        signal.raise_signal(signal.SIGTERM)
        return kept(pk, kinds)

    before = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(rereading, "reread", asked_meanwhile)
    said = _run("--kind", "docx", "--kind", "pptx")

    assert "longer: 1" in said
    assert "Stopped: asked to stop. Still on an earlier reader: 1" in said
    assert signal.getsignal(signal.SIGTERM) == before


@pytest.mark.parametrize("trouble", ["fails", "no text"])
def test_a_file_that_gives_nothing_is_left_exactly_as_it_was(older, monkeypatch, trouble):
    version = older["docx"]
    type(version).objects.filter(pk=version.pk).update(extraction_note="varasem märkus")
    before = _rows(version)
    indexed = SearchDocument.objects.filter(document_version=version).count()

    def nothing(**kwargs):
        if trouble == "fails":
            return orchestrator.ParseOutcome(
                state=ExtractionState.FAILED, note="katki", error_code="unreadable_docx"
            )
        from app.documents.extraction.base import DerivativePayload, ParseResult, registry

        return orchestrator.ParseOutcome(
            state=ExtractionState.DONE,
            parser=registry.for_mime_type(DOCX),
            result=ParseResult(derivatives=(DerivativePayload(kind="EXTRACTED_TEXT"),)),
        )

    monkeypatch.setattr(orchestrator, "parse_source", nothing)
    said = _run("--kind", "docx")

    assert "kept: 1" in said
    assert _rows(version) == before
    assert _text(version) == OLD_TEXT
    assert SearchDocument.objects.filter(document_version=version).count() == indexed


def test_an_unavailable_reader_stops_the_run_and_queues_nothing(older, monkeypatch):
    before = [_rows(v) for v in older.values()]

    def down(*args, **kwargs):
        raise ParserUnavailable("parser service did not answer")

    monkeypatch.setattr(orchestrator, "parse_isolated", down)
    with pytest.raises(CommandError, match="not available"):
        _run("--kind", "docx", "--kind", "pptx")

    assert [_rows(v) for v in older.values()] == before
    assert not orchestrator.pending_versions().exists()


def test_a_removed_file_is_not_read(older):
    from django.utils import timezone

    document = older["docx"].document
    type(document).objects.filter(pk=document.pk).update(removed_at=timezone.now())

    assert "docx: 0 files, 0 to read again" in _run("--kind", "docx")
    assert rereading.reread(older["docx"].pk, ["docx"]).outcome == rereading.SKIPPED
    assert _text(older["docx"]) == OLD_TEXT


def test_the_run_options_need_a_kind(older):
    with pytest.raises(CommandError, match="need --kind"):
        _run("--all", "--limit", "1")


def test_nothing_but_the_text_and_its_search_rows_moves(older):
    """Every other table is row for row what it was: no notification, audit row or date."""
    ours = {"DocumentDerivative", "DocumentTextFragment", "SearchDocument"}

    def everything() -> dict:
        held = {
            model._meta.label: sorted(map(repr, model._base_manager.values_list()))
            for model in apps.get_models()
            if model._meta.managed and not model._meta.proxy and model.__name__ not in ours
        }
        held["documents.DocumentVersion"] = sorted(
            repr({k: v for k, v in row.items() if k != "updated_at"})
            for row in type(older["docx"])._base_manager.values()
        )
        return held

    before = everything()
    _run("--kind", "docx", "--kind", "pptx")
    after = everything()

    assert {label for label in before if before[label] != after[label]} == set()


# -- an opinion's listing keeps up with its text ----------------------------------------


@pytest.fixture
def listed_opinion(extract):
    """A sent opinion, read by the earlier reader and listed with no proposal found."""
    actor = factories.UserFactory()
    submission = create_submission(matter=factories.MatterFactory(), title="Arvamus", actor=actor)
    attach_final_evidence(
        submission=submission,
        content=corpus.draft_docx(),
        original_filename="arvamus.docx",
        mime_type=DOCX,
        actor=actor,
    )
    submission.refresh_from_db()
    submission = mark_submission_sent(submission=submission, actor=actor)
    assert extract(submission.final_version).state == ExtractionState.DONE
    _as_read_before(submission.final_version)
    OpinionListing.objects.create(
        submission=submission,
        state=ListingState.DONE,
        attempts=1,
        digest=proposal_listing._digest(proposal_listing._sendable(submission)),
    )
    return submission


@pytest.fixture
def switch():
    return switches.update(
        Helper.OUTCOMES, enabled=True, matters=[], owners=[], batch_size=20, actor=None
    )


def test_a_new_reading_sends_no_opinion_to_the_model_again(listed_opinion, switch):
    said = _run("--kind", "docx")

    assert corpus.ONLY_IN_DOCX_TABLE in koda_said.opinion_text(listed_opinion)
    assert "Opinion listings kept up with their text: 1" in said
    assert proposal_listing.changed(switch) == []
    assert not proposal_listing.eligible(switch).exists()


def test_without_it_the_opinion_would_have_been_sent_again(listed_opinion, switch, extract):
    extract(listed_opinion.final_version)

    assert proposal_listing.changed(switch) == [listed_opinion]


def test_an_opinion_whose_text_had_changed_already_still_waits(listed_opinion, switch):
    OpinionListing.objects.update(digest="0" * 64)

    assert "kept up with their text: 0" in _run("--kind", "docx")
    assert proposal_listing.changed(switch) == [listed_opinion]


def test_a_letter_inside_a_sent_container_counts_too(switch, capture_evidence, extract):
    actor = factories.UserFactory()
    submission = create_submission(matter=factories.MatterFactory(), title="Arvamus", actor=actor)
    attach_final_evidence(
        submission=submission,
        content=signed_container(document=corpus.draft_docx(), document_name="arvamus.docx"),
        original_filename="arvamus.asice",
        mime_type=SIGNED_CONTAINER_MIME_TYPE,
        actor=actor,
    )
    submission.refresh_from_db()
    submission = mark_submission_sent(submission=submission, actor=actor)
    letter = capture_evidence(submission.matter, corpus.draft_docx(), "arvamus.docx", DOCX)
    EmailAttachmentLink.objects.create(
        parent_version=submission.final_version,
        attachment_version=letter,
        ordinal=1,
        declared_filename="arvamus.docx",
    )
    assert extract(letter).state == ExtractionState.DONE
    _as_read_before(letter)
    assert koda_said.opinion_text(submission) == OLD_TEXT
    OpinionListing.objects.create(
        submission=submission,
        state=ListingState.DONE,
        attempts=1,
        digest=proposal_listing._digest(proposal_listing._sendable(submission)),
    )

    assert "kept up with their text: 1" in _run("--kind", "docx")
    assert corpus.ONLY_IN_DOCX_TABLE in koda_said.opinion_text(submission)
    assert proposal_listing.changed(switch) == []
