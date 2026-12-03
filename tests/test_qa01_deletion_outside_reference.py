"""QA-01 validation (test-only): shared evidence cannot be pulled out from under another Teema.

The QA brief asks that «shared evidence is not destroyed while still referenced». The
permanent-deletion suite proves shared *bytes* survive (an archive binary naming the same
object, `test_evidence_bytes_another_record_still_names_are_not_deleted`) and that a
background citation from another Teema refuses the deletion as a straddling row
(`test_deletion_stays_inside_its_matter`). This file pins the remaining row-level case:
a sent opinion on Teema Y cannot stand on a document version of Teema X at all — the
database refuses that link — so deleting X can never remove evidence Y's opinion stands on.
X's deletion afterwards removes X's own rows only and leaves Y's opinion and its evidence.

Every record here is synthetic. No application code is changed by QA-01.
"""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from app.documents.models import DocumentVersion
from app.matters.deletion import permanently_delete_matter, plan_matter_deletion
from app.submissions.models import Submission
from tests import factories
from tests.follow_ups import day, send_koja_arvamus
from tests.test_permanent_deletion import _stored, doomed, head  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db


def test_another_teemas_opinion_cannot_stand_on_this_teemas_evidence_and_survives_its_deletion(
    doomed,  # noqa: F811  (fixture imported above)
    head,  # noqa: F811
    specialist,
    django_capture_on_commit_callbacks,
):
    other = factories.MatterFactory(owner=specialist, title="Teine sünteetiline teema")
    theirs = send_koja_arvamus(
        other, specialist, [factories.OrganisationFactory(name="Teine ministeerium")], day(0)
    )
    their_version = Submission.objects.get(pk=theirs.pk).final_version
    assert their_version is not None and their_version.document.matter_id == other.pk
    doomed_version = DocumentVersion.objects.filter(document__matter=doomed).order_by("pk").first()

    with pytest.raises(
        IntegrityError, match="Final evidence must belong to the submission's Matter"
    ):
        with transaction.atomic():
            Submission.objects.filter(pk=theirs.pk).update(final_version=doomed_version)

    with django_capture_on_commit_callbacks(execute=True):
        permanently_delete_matter(
            matter=doomed, actor=head, confirmation=plan_matter_deletion(doomed).digest
        )

    survivor = Submission.objects.get(pk=theirs.pk)
    assert survivor.final_version_id == their_version.pk
    assert _stored(DocumentVersion.objects.get(pk=their_version.pk).storage_key)
