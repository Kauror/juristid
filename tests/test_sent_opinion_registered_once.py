"""Two overlapping presses of «Registreeri saatmine» record one sent opinion."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from app.core.errors import DomainError
from app.documents.enums import DocumentRole
from app.submissions.enums import SentAtPrecision
from app.submissions.models import Submission
from app.submissions.services import (
    register_sent_opinion_on_open_matter,
    void_mistaken_registration,
)
from tests import factories
from tests import synthetic_corpus as corpus

pytestmark = pytest.mark.django_db


def test_a_second_press_that_waited_for_the_first_is_refused(
    normal_matter, capture_evidence, specialist
) -> None:
    version = capture_evidence(
        normal_matter,
        corpus.government_pdf(),
        "arvamus.pdf",
        "application/pdf",
        role=DocumentRole.KODA_SUBMISSION_FINAL,
    )
    ministry = factories.OrganisationFactory()

    def press() -> Submission:
        """What the view calls once its own look at the page's list has passed."""
        return register_sent_opinion_on_open_matter(
            document=version.document,
            version=version,
            title="Arvamus",
            actor=specialist,
            recipients=[ministry],
            sent_at=timezone.now() - timedelta(days=1),
            sent_at_precision=SentAtPrecision.DATE,
        )

    first = press()
    with pytest.raises(DomainError, match="Arvamus on juba saadetud"):
        press()
    assert list(Submission.objects.filter(matter=normal_matter)) == [first]

    # A registration taken back does not stand in the way of the right one.
    void_mistaken_registration(submission=first, actor=specialist)
    assert press().pk != first.pk
