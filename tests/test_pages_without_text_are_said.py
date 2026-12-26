"""The document page says how many pages of a PDF gave no text."""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.documents.derivatives import DocumentDerivative
from app.documents.enums import DerivativeStatus, ExtractionState
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("metadata", "state", "said"),
    [
        ({"page_count": 10, "pages_with_text": 7}, ExtractionState.DONE, True),
        ({"page_count": 10, "pages_with_text": 10}, ExtractionState.DONE, False),
        ({"page_count": 10, "pages_with_text": 7}, ExtractionState.FAILED, False),
        ({"paragraphs": 4}, ExtractionState.DONE, False),
    ],
)
def test_the_page_counts_them(signed_in, capture_evidence, metadata, state, said) -> None:
    version = capture_evidence(
        factories.MatterFactory(), b"%PDF-1.4 a", "a.pdf", "application/pdf", title="A"
    )
    type(version).objects.filter(pk=version.pk).update(extraction_state=state)
    DocumentDerivative.objects.create(
        version=version,
        kind="EXTRACTED_TEXT",
        generator="test",
        generator_version="1",
        status=DerivativeStatus.ACTIVE,
        metadata=metadata,
    )

    body = signed_in.get(
        reverse("documents:document_detail", kwargs={"pk": version.document_id})
    ).content.decode()

    assert ("3 lehelt 10-st teksti ei leitud." in body) is said
    assert ("teksti ei leitud" in body) is said
