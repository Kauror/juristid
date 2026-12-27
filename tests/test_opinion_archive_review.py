"""Retiring proposals, linking several Matters, and reading the letters.

The three pieces of Stage 2H.2 that change what the reconciliation *believes*,
as opposed to what it holds. Each has one rule that carries most of the weight:

* a proposal is retired only from PENDING, so an importer rerun can never
  overwrite what a person answered or what an apply already did;
* a link is a weaker claim than a Submission, and the surface that records it
  must not be able to unmake one;
* the second pass reads the letters and files nothing, because its precision on
  the real corpus has never been measured.
"""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from app.core.errors import DomainError
from app.legacy_import.opinion_archive import (
    OpinionArchiveBatch,
    OpinionArchiveItem,
    OpinionMatchCandidate,
)
from app.legacy_import.opinion_binary import OpinionArchiveBinary, OpinionArchiveMatterLink
from app.legacy_import.opinion_enums import (
    ArchiveLinkBasis,
    OpinionCandidateState,
    OpinionMatchClass,
)
from app.legacy_import.opinion_links import (
    LinkRefused,
    link_matter,
    links_for,
    unlink_matter,
)
from app.legacy_import.opinion_supersede import superseded_findings
from tests import factories

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def batch(db):
    return OpinionArchiveBatch.objects.create(
        archive_sha256="a" * 64,
        importer_version="test/0",
        started_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
    )


@pytest.fixture
def binary(db):
    return OpinionArchiveBinary.objects.create(
        sha256="b" * 64,
        size_bytes=512,
        mime_type="application/pdf",
        storage_key="opinion-archive/bb/bb/" + "b" * 64,
        source_archive_sha256="a" * 64,
        materialized_at=timezone.now(),
    )


def grant_break_glass(user):
    """An active break-glass grant for `user`.

    Since docs/adr/0181 an administrator reads no business content without one,
    so filing a letter onto a Matter — which reads the archive and the Matter —
    needs it (`may_manage_archive_links`). Without it the screen refuses (403).
    """
    from datetime import timedelta

    from app.accounts.models import BreakGlassGrant

    return BreakGlassGrant.objects.create(
        user=user,
        granted_by=factories.DepartmentHeadFactory(),
        reason="Arhiivi ülevaatus",
        starts_at=timezone.now() - timedelta(minutes=1),
        expires_at=timezone.now() + timedelta(hours=1),
    )


@pytest.fixture
def break_glass(administrator):
    return grant_break_glass(administrator)


@pytest.fixture
def item(batch, binary):
    return OpinionArchiveItem.objects.create(
        batch=batch,
        archive_sha256="a" * 64,
        archive_relative_path="Opinions/naidis.pdf",
        original_filename="naidis.pdf",
        sha256=binary.sha256,
        size_bytes=512,
        detected_type="application/pdf",
        filename_date=datetime.date(2024, 4, 10),
        filename_recipient="Naidisministeerium",
        filename_title="Naidisarvamus",
        binary=binary,
    )


def candidate(item, *, matter=None, klass=OpinionMatchClass.UNMATCHED, state=None):
    """A proposal, always naming the run that produced it.

    `batch` is not nullable, and that is the point: a queue row a reader cannot
    trace back to a reconciliation run is a row nobody can audit a year later.
    The item's own batch is the honest answer in a fixture.
    """
    return OpinionMatchCandidate.objects.create(
        item=item,
        matter=matter,
        batch=item.batch,
        match_class=klass,
        state=state or OpinionCandidateState.PENDING,
    )


# ---------------------------------------------------------------------------
# Supersession
# ---------------------------------------------------------------------------


def supersede(*, superseded, replacement) -> None:
    """A replaced proposal, as the archive's load left it."""
    superseded.state = OpinionCandidateState.SUPERSEDED
    superseded.superseded_by = replacement
    superseded.superseded_at = timezone.now()
    superseded.supersession_reason = "uuem tõend"
    superseded.save()


def test_a_retired_proposal_is_out_of_the_default_queue(client, administrator, item, normal_matter):
    old = candidate(item, klass=OpinionMatchClass.UNMATCHED)
    new = candidate(item, matter=normal_matter, klass=OpinionMatchClass.REVIEW_REQUIRED)
    supersede(superseded=old, replacement=new)

    client.force_login(administrator)
    response = client.get(reverse("legacy_import:opinion_queue"))
    body = response.content.decode()
    assert str(old.pk) not in body


def test_an_inconsistent_chain_is_a_finding(item, normal_matter):
    old = candidate(item, klass=OpinionMatchClass.UNMATCHED)
    new = candidate(item, matter=normal_matter, klass=OpinionMatchClass.REVIEW_REQUIRED)
    supersede(superseded=old, replacement=new)

    OpinionMatchCandidate.objects.filter(pk=old.pk).update(state=OpinionCandidateState.PENDING)
    assert any("ASENDATUD" in finding for finding in superseded_findings())


# ---------------------------------------------------------------------------
# Multi-Matter links
# ---------------------------------------------------------------------------


def test_one_letter_may_concern_two_matters(binary, normal_matter, administrator):
    other = factories.ArchiveMatterFactory(title="Teine teema")
    link_matter(
        binary=binary, matter=normal_matter, basis=ArchiveLinkBasis.REVIEWED, actor=administrator
    )
    link_matter(binary=binary, matter=other, basis=ArchiveLinkBasis.REVIEWED, actor=administrator)
    assert len(links_for(binary)) == 2


def test_linking_twice_records_one_relationship(binary, normal_matter, administrator):
    _, created_first = link_matter(
        binary=binary, matter=normal_matter, basis=ArchiveLinkBasis.REVIEWED, actor=administrator
    )
    _, created_again = link_matter(
        binary=binary, matter=normal_matter, basis=ArchiveLinkBasis.REVIEWED, actor=administrator
    )
    assert created_first is True
    assert created_again is False
    assert OpinionArchiveMatterLink.objects.count() == 1


def test_a_person_confirming_a_derived_link_upgrades_it(binary, normal_matter, administrator):
    link_matter(binary=binary, matter=normal_matter, basis=ArchiveLinkBasis.EXACT_BINARY)
    link, _ = link_matter(
        binary=binary, matter=normal_matter, basis=ArchiveLinkBasis.REVIEWED, actor=administrator
    )
    assert link.basis == ArchiveLinkBasis.REVIEWED
    assert link.linked_by_id == administrator.pk


def test_a_later_derivation_never_un_reviews_a_decision(binary, normal_matter, administrator):
    link_matter(
        binary=binary, matter=normal_matter, basis=ArchiveLinkBasis.REVIEWED, actor=administrator
    )
    link, _ = link_matter(binary=binary, matter=normal_matter, basis=ArchiveLinkBasis.EXACT_BINARY)
    assert link.basis == ArchiveLinkBasis.REVIEWED


def test_a_reviewed_link_needs_a_person_behind_it(binary, normal_matter):
    with pytest.raises(LinkRefused):
        link_matter(binary=binary, matter=normal_matter, basis=ArchiveLinkBasis.REVIEWED)


def test_a_link_that_a_submission_stands_on_is_not_withdrawn_here(
    binary, normal_matter, administrator
):
    link_matter(binary=binary, matter=normal_matter, basis=ArchiveLinkBasis.APPLIED_SUBMISSION)
    with pytest.raises(LinkRefused):
        unlink_matter(binary=binary, matter=normal_matter, actor=administrator)
    assert OpinionArchiveMatterLink.objects.count() == 1


def test_a_reviewer_may_withdraw_their_own_link(binary, normal_matter, administrator):
    link_matter(
        binary=binary, matter=normal_matter, basis=ArchiveLinkBasis.REVIEWED, actor=administrator
    )
    unlink_matter(binary=binary, matter=normal_matter, actor=administrator)
    assert OpinionArchiveMatterLink.objects.count() == 0


def test_the_link_screen_never_creates_a_matter(client, administrator, break_glass, binary):
    from app.matters.models import Matter

    before = Matter.objects.count()
    client.force_login(administrator)
    response = client.post(
        reverse("legacy_import:opinion_archive_link", kwargs={"pk": binary.pk}),
        {"action": "link", "viide": "1999_999"},
        follow=True,
    )
    assert Matter.objects.count() == before
    assert OpinionArchiveMatterLink.objects.count() == 0
    assert "ei leitud" in response.content.decode()


def test_a_specialist_may_not_link_anything(client, specialist, binary, normal_matter):
    client.force_login(specialist)
    response = client.post(
        reverse("legacy_import:opinion_archive_link", kwargs={"pk": binary.pk}),
        {"action": "link", "viide": normal_matter.display_reference},
    )
    assert response.status_code == 403
    assert OpinionArchiveMatterLink.objects.count() == 0


def test_linking_from_the_screen_records_a_reviewed_link(
    client, administrator, binary, normal_matter
):
    client.force_login(administrator)
    url = reverse("legacy_import:opinion_archive_link", kwargs={"pk": binary.pk})
    # docs/adr/0181: without a break-glass grant the administrator reads neither
    # the archive nor the Matter, so it files nothing.
    response = client.post(url, {"action": "link", "viide": normal_matter.display_reference})
    assert response.status_code == 403
    assert not OpinionArchiveMatterLink.objects.exists()

    grant_break_glass(administrator)
    client.post(
        reverse("legacy_import:opinion_archive_link", kwargs={"pk": binary.pk}),
        {"action": "link", "viide": normal_matter.display_reference, "markus": "Kuulub siia."},
        follow=True,
    )
    link = OpinionArchiveMatterLink.objects.get()
    assert link.basis == ArchiveLinkBasis.REVIEWED
    assert link.linked_by_id == administrator.pk
    assert link.note == "Kuulub siia."


def test_a_link_to_a_matter_without_a_reference_can_still_be_withdrawn(
    client, administrator, break_glass, binary
):
    """The register holds archive rows with no reference at all.

    The withdraw button used to post the reference, so those links could be
    added and never removed — the interface offering a control that could not
    work.
    """
    unreferenced = factories.ArchiveMatterFactory(
        title="Viiteta arhiivikirje", reference_year=None, reference_number=None
    )
    link_matter(
        binary=binary, matter=unreferenced, basis=ArchiveLinkBasis.REVIEWED, actor=administrator
    )

    client.force_login(administrator)
    client.post(
        reverse("legacy_import:opinion_archive_link", kwargs={"pk": binary.pk}),
        {"action": "unlink", "teema": str(unreferenced.pk)},
        follow=True,
    )
    assert OpinionArchiveMatterLink.objects.count() == 0


def test_linking_creates_no_submission(client, administrator, break_glass, binary, normal_matter):
    from app.submissions.models import Submission

    client.force_login(administrator)
    client.post(
        reverse("legacy_import:opinion_archive_link", kwargs={"pk": binary.pk}),
        {"action": "link", "viide": normal_matter.display_reference},
        follow=True,
    )
    # The grant makes the link real (docs/adr/0181), so the absence is meaningful.
    assert OpinionArchiveMatterLink.objects.count() == 1
    assert Submission.objects.count() == 0


def test_a_domain_refusal_is_a_domain_error():
    assert issubclass(LinkRefused, DomainError)
