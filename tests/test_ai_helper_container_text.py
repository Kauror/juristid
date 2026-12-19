"""An opinion sent as a signed container is read through to the letter inside.

A signed container's own text is the list of its files and who signed
(`documents.extraction.asic`). On 19.12.2026 the first run of «Koja ettepanekute
arvestamine» on production read eight of the ten newest opinions from that list alone
and settled them with no proposal. The helpers that read a sent opinion
(`koda_said.opinion_text`) now read the files inside the container instead, wait while
those are not read yet, and the listing reads an opinion once more when it gave no
proposal and its text has changed since.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.ai_helpers import koda_said, proposal_listing, runner, switches
from app.ai_helpers.enums import Helper, ListingState, ProposalStatus
from app.ai_helpers.models import HelperSwitch, KodaProposal, OpinionListing
from app.core.enums import Visibility
from app.documents.containers import SIGNED_CONTAINER_MIME_TYPE
from app.documents.derivatives import (
    DocumentDerivative,
    DocumentTextFragment,
    EmailAttachmentLink,
)
from app.documents.enums import DerivativeStatus
from app.submissions.services import (
    attach_final_evidence,
    create_submission,
    mark_submission_sent,
)
from tests import factories
from tests.admin_session import apply_admin_gate
from tests.synthetic_containers import signed_container
from tests.test_register_ai_call_characterization import FakeClient, response

pytestmark = pytest.mark.django_db

COVER = "Ümbrikus on 1 fail: arvamus.docx. Allkirjastanud: Mari Maasikas, 01.12.2026."
LETTER = (
    "Eesti Kaubandus-Tööstuskoda teeb ettepaneku jätta eelnõust välja paragrahv 3, sest see "
    "suurendab ettevõtjate halduskoormust ilma selge kasuta. Samuti palume pikendada aruande "
    "esitamise tähtaega kolmekümne päevani, et ettevõtjad jõuaksid andmed koguda."
)
QUOTE = (
    "teeb ettepaneku jätta eelnõust välja paragrahv 3, sest see suurendab ettevõtjate "
    "halduskoormust"
)
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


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


def _sent_container():
    """A sent opinion whose final file is a signed container, read to its cover text."""
    actor = factories.UserFactory()
    submission = create_submission(matter=factories.MatterFactory(), title="Arvamus", actor=actor)
    attach_final_evidence(
        submission=submission,
        content=signed_container(document=b"PK synthetic docx", document_name="arvamus.docx"),
        original_filename="arvamus.asice",
        mime_type=SIGNED_CONTAINER_MIME_TYPE,
        actor=actor,
    )
    submission.refresh_from_db()
    submission = mark_submission_sent(submission=submission, actor=actor)
    _read(submission.final_version, COVER)
    return submission


def _inside(capture_evidence, submission, *, ordinal: int = 1, name: str = "arvamus.docx", **kw):
    """One file the container holds, as the extraction worker registers it."""
    version = capture_evidence(
        submission.matter, f"PK synthetic {ordinal}".encode(), name, DOCX, **kw
    )
    EmailAttachmentLink.objects.create(
        parent_version=submission.final_version,
        attachment_version=version,
        ordinal=ordinal,
        declared_filename=name,
    )
    return version


def _on() -> HelperSwitch:
    return switches.update(
        Helper.OUTCOMES, enabled=True, matters=[], owners=[], batch_size=20, actor=None
    )


def _client(*rows: tuple[str, str, str]) -> FakeClient:
    items = [{"text": t, "provision": p, "quote": q} for t, p, q in rows]
    return FakeClient(lambda request: response(json.dumps({"items": items})))


def _run(switch: HelperSwitch, model: Any, *, dry_run: bool = False) -> runner.Result:
    result = runner.Result(Helper.OUTCOMES)
    proposal_listing.step(switch, 20, dry_run, model, result)
    return result


def test_a_signed_container_is_read_as_the_letter_inside_it(capture_evidence):
    submission = _sent_container()
    _read(_inside(capture_evidence, submission), LETTER)

    assert koda_said.opinion_text(submission) == LETTER


def test_a_container_whose_file_is_not_read_yet_gives_no_text_and_no_listing(capture_evidence):
    submission = _sent_container()
    _inside(capture_evidence, submission)
    client = _client()

    assert koda_said.opinion_text(submission) == ""
    result = _run(_on(), client)

    assert (result.considered, result.sent) == (0, 0)
    assert client.requests == []
    assert not OpinionListing.objects.exists()


def test_the_files_inside_are_read_in_the_containers_order(capture_evidence):
    submission = _sent_container()
    _read(_inside(capture_evidence, submission, ordinal=2, name="lisa.docx"), "Lisa tekst.")
    _read(_inside(capture_evidence, submission, ordinal=1), LETTER)

    assert koda_said.opinion_text(submission) == f"{LETTER}\n\nLisa tekst."


def test_a_restricted_file_inside_is_left_out(capture_evidence):
    submission = _sent_container()
    _read(_inside(capture_evidence, submission), LETTER)
    hidden = _inside(
        capture_evidence,
        submission,
        ordinal=2,
        name="piiratud.docx",
        visibility_override=Visibility.RESTRICTED,
    )
    _read(hidden, "Piiratud lisa tekst.")

    assert koda_said.opinion_text(submission) == LETTER


def test_a_file_sent_on_its_own_and_inside_the_container_is_read_once(capture_evidence):
    from app.submissions.models import SubmissionSentFile

    submission = _sent_container()
    inside = _inside(capture_evidence, submission)
    _read(inside, LETTER)
    SubmissionSentFile.objects.create(submission=submission, version=inside, position=2)

    assert koda_said.opinion_text(submission) == LETTER


def test_an_opinion_listed_from_the_cover_text_is_read_again_once_the_letter_is_there(
    capture_evidence,
):
    submission = _sent_container()
    switch = _on()
    # The state the first production run left: listed from the list of files, nothing found.
    OpinionListing.objects.create(
        submission=submission,
        state=ListingState.DONE,
        attempts=1,
        digest=proposal_listing._digest(koda_said.scrub(COVER)),
    )
    assert proposal_listing.changed(switch) == []  # nothing inside is read yet: it waits

    _read(_inside(capture_evidence, submission), LETTER)
    assert proposal_listing.changed(switch) == [submission]

    client = _client(("Koda teeb ettepaneku jätta § 3 välja.", "§ 3", QUOTE))
    result = _run(switch, client)

    assert (result.considered, result.sent, result.kept) == (1, 1, 1)
    assert LETTER in json.dumps(client.requests[0], ensure_ascii=False, default=str)
    assert COVER not in json.dumps(client.requests[0], ensure_ascii=False, default=str)
    proposal = KodaProposal.objects.get()
    assert (proposal.status, proposal.position) == (ProposalStatus.ACCEPTED, 1)
    listing = OpinionListing.objects.get(submission=submission)
    assert (listing.state, listing.attempts) == (ListingState.DONE, 2)
    assert listing.digest == proposal_listing._digest(LETTER)
    # Read from this text now: not a third time.
    assert proposal_listing.changed(switch) == []
    again = _client()
    assert _run(switch, again).sent == 0 and again.requests == []


@pytest.mark.parametrize("status", [ProposalStatus.ACCEPTED, ProposalStatus.DISMISSED])
def test_an_opinion_with_a_proposal_in_the_ledger_is_never_read_again(capture_evidence, status):
    submission = _sent_container()
    switch = _on()
    OpinionListing.objects.create(
        submission=submission, state=ListingState.DONE, attempts=1, digest="0" * 64
    )
    KodaProposal.objects.create(
        submission=submission,
        matter=submission.matter,
        position=1,
        text="Koda teeb ettepaneku jätta § 3 välja.",
        proposed_text="Koda teeb ettepaneku jätta § 3 välja.",
        quote=QUOTE,
        status=status,
    )
    _read(_inside(capture_evidence, submission), LETTER)
    client = _client()

    assert proposal_listing.changed(switch) == []
    assert _run(switch, client).sent == 0 and client.requests == []


def test_a_dry_run_counts_the_opinion_to_read_again_and_writes_nothing(capture_evidence):
    submission = _sent_container()
    switch = _on()
    OpinionListing.objects.create(
        submission=submission, state=ListingState.DONE, attempts=1, digest="0" * 64
    )
    _read(_inside(capture_evidence, submission), LETTER)
    client = _client()

    result = _run(switch, client, dry_run=True)

    assert (result.considered, result.sent) == (1, 0)
    assert client.requests == []
    assert OpinionListing.objects.get().digest == "0" * 64
