"""A scan the form had no time to read is still read at night."""

from __future__ import annotations

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from app.documents.enums import ExtractionState
from app.documents.extraction import isolation
from app.documents.models import DocumentVersion
from app.matters import intake_staging
from app.matters.models import MatterIntakeFile, MatterIntakeSession
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("code", "state"),
    [
        (isolation.TIMEOUT, ExtractionState.PENDING),
        (isolation.CPU_LIMIT, ExtractionState.PENDING),
        (isolation.CRASHED, ExtractionState.FAILED),
    ],
)
def test_a_file_stopped_by_the_forms_time_limit_stays_owed(signed_in, evidence_root, code, state):
    signed_in.post(
        reverse("matters:intake_stage"),
        {"files": SimpleUploadedFile("skann.pdf", b"%PDF-1.4 skann", "application/pdf")},
    )
    session = MatterIntakeSession.objects.get()
    note = isolation.failure_note(code, isolation.limits_for(isolation.INTAKE))
    MatterIntakeFile.objects.filter(session=session).update(
        extraction_state=ExtractionState.FAILED, extraction_note=note
    )

    intake_staging.promote_intake_files(
        session=session, matter=factories.MatterFactory(), actor=session.owner
    )

    version = DocumentVersion.objects.get(original_filename="skann.pdf")
    assert version.extraction_state == state
    assert version.extraction_note == ("" if state == ExtractionState.PENDING else note)
