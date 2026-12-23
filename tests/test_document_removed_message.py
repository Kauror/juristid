"""What a refused save says (owner's plan of 22.12.2026, run 3)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.documents.models import Document
from app.documents.services import remove_document
from app.matters.form_fields import MatterTitleField, StepTextField
from tests import factories

pytestmark = pytest.mark.django_db

SAID = "See dokument on vahepeal eemaldatud."


def test_renaming_a_document_a_colleague_removed_says_so(signed_in, normal_matter, specialist):
    document = factories.DocumentFactory(matter=normal_matter)
    remove_document(document=document, actor=specialist)

    response = signed_in.post(
        reverse("documents:rename", kwargs={"pk": document.pk}), {"title": "Uus"}, follow=True
    )

    assert response.status_code == 200
    assert SAID in response.content.decode()
    document.refresh_from_db()
    assert document.title != "Uus"


def test_a_removed_file_is_only_admitted_to_whoever_could_open_it(
    restricted_matter, specialist, administrator
):
    """The answer never says that a hidden file exists, or existed."""
    document = factories.DocumentFactory(matter=restricted_matter)
    remove_document(document=document, actor=specialist)

    assert Document.objects.removed_for(specialist).filter(pk=document.pk).exists()
    assert not Document.objects.removed_for(administrator).filter(pk=document.pk).exists()


@pytest.mark.parametrize(
    ("field", "limit", "said"),
    [
        (MatterTitleField(), 1000, "Pealkiri võib olla kuni 1000 tähemärki."),
        (StepTextField(), 2000, "Tegevuse tekst võib olla kuni 2000 tähemärki."),
    ],
)
def test_a_too_long_text_is_refused_and_never_cut(field, limit, said):
    from django.core.exceptions import ValidationError

    assert field.clean("a" * limit) == "a" * limit
    with pytest.raises(ValidationError) as refused:
        field.clean("a" * (limit + 1))
    assert refused.value.messages == [said]
    # `maxlength` in the box makes the browser cut a pasted text without a word.
    assert "maxlength" not in field.widget_attrs(field.widget)
