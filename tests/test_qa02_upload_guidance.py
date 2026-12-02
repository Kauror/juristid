"""QA-02 / QA01-N2, QA01-N3, R28-01: upload limits said before, and accurately after.

* **R28-01** — every evidence form says its limits under the file control, from
  the settings themselves: each file, how many at once, the whole send — three
  ceilings said apart, and none of them promised past the proxy in front.
* **QA01-N2 / N3** — the page carries the same three ceilings on `<body>` for
  static/js/ux.js to check a selection before it is sent (browser-verified in
  the QA-02 rehearsal run; the markup contract is held here).
* **The no-script refusal** — still a 413 before any view (docs/adr/0182), now
  headed by the limit it is about, and honest that the form is gone: a page
  cannot put typed text or files back into another page's form.

Limits are lowered to meet small generated files; every record is synthetic.
"""

from __future__ import annotations

import re

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from app.documents.models import Document, DocumentVersion
from app.documents.upload_limits import FAILURE_KIND
from app.documents.uploads import (
    batch_too_large_refusal,
    limit_size_label,
    too_many_files_refusal,
    upload_limits_hint,
)
from app.matters.intake import MAX_INTAKE_FILES
from app.matters.models import Matter
from tests import factories

pytestmark = pytest.mark.django_db

SAABUNUD = reverse("matters:intake")
CREATE = reverse("matters:matter_create")
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


def pdf(name: str, size: int = 0) -> SimpleUploadedFile:
    body = PDF + b"%" * max(0, size - len(PDF))
    return SimpleUploadedFile(name, body, content_type="application/pdf")


@pytest.fixture
def reduced(settings):
    settings.UPLOAD_MAX_FILES_PER_REQUEST = 3
    settings.MAX_EVIDENCE_UPLOAD_BYTES = 2 * 1024 * 1024
    settings.UPLOAD_MAX_REQUEST_BYTES = 5 * 1024 * 1024
    return settings


def test_the_guidance_says_the_three_limits_apart_from_settings(reduced):
    assert upload_limits_hint() == (
        "Korraga kuni 3 faili, iga fail kuni 2 MB; ühe saatmise kogumaht kuni 5 MB."
    )
    assert upload_limits_hint(multiple=False) == "Fail kuni 2 MB."


def test_the_production_limits_read_as_the_owner_set_them(settings):
    settings.UPLOAD_MAX_FILES_PER_REQUEST = 100
    settings.MAX_EVIDENCE_UPLOAD_BYTES = 100 * 1024 * 1024
    settings.UPLOAD_MAX_REQUEST_BYTES = 512 * 1024 * 1024

    assert upload_limits_hint() == (
        "Korraga kuni 100 faili, iga fail kuni 100 MB; ühe saatmise kogumaht kuni 512 MB."
    )


def test_a_limit_below_a_megabyte_is_not_rounded_to_zero():
    assert limit_size_label(1500) == "1 KB"
    assert limit_size_label(900) == "900 B"
    assert limit_size_label(3 * 1024 * 1024) == "3 MB"


def test_every_page_carries_the_ceilings_the_server_enforces(signed_in, reduced):
    html = signed_in.get(CREATE).content.decode()

    body = re.search(r"<body[^>]*>", html).group(0)
    assert 'data-upload-max-files="3"' in body
    assert f'data-upload-max-file-bytes="{2 * 1024 * 1024}"' in body
    assert f'data-upload-max-total-bytes="{5 * 1024 * 1024}"' in body


def test_the_multi_file_forms_say_all_three_limits(signed_in, specialist, reduced):
    hint = upload_limits_hint()
    matter = factories.MatterFactory(owner=specialist)

    # The shared drop box every «Lisa teemale» panel includes.
    detail = signed_in.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
    assert hint in detail.content.decode()


def test_uus_teema_and_saabunud_say_their_own_lower_count(signed_in, settings):
    """Both forms take at most `MAX_INTAKE_FILES` (20), below the request's 100:
    the sentence and the script's check use that count, not the request's."""
    settings.UPLOAD_MAX_FILES_PER_REQUEST = 100
    settings.MAX_EVIDENCE_UPLOAD_BYTES = 100 * 1024 * 1024
    settings.UPLOAD_MAX_REQUEST_BYTES = 512 * 1024 * 1024
    expected = "Korraga kuni 20 faili, iga fail kuni 100 MB; ühe saatmise kogumaht kuni 512 MB."

    assert MAX_INTAKE_FILES == 20
    for page, input_id in ((CREATE, "id_files"), (SAABUNUD, "id_intake_files")):
        html = signed_in.get(page).content.decode()
        assert expected in html, page
        control = re.search(rf'<input[^>]*id="{input_id}"[^>]*>', html, re.S).group(0)
        assert 'data-upload-max-files="20"' in control, page
    assert upload_limits_hint(max_files=MAX_INTAKE_FILES) == expected
    assert upload_limits_hint(max_files=500).startswith("Korraga kuni 100 faili")


def test_the_single_file_forms_say_the_per_file_limit(signed_in, specialist, reduced):
    matter = factories.MatterFactory(owner=specialist)
    document = factories.DocumentFactory(matter=matter)

    documents = signed_in.get(reverse("matters:matter_documents", kwargs={"pk": matter.pk}))
    version = signed_in.get(reverse("documents:document_detail", kwargs={"pk": document.pk}))

    assert "Fail kuni 2 MB." in documents.content.decode()
    if "Lisa uus versioon" in version.content.decode():
        assert "Fail kuni 2 MB." in version.content.decode()


def test_too_many_files_without_script_names_the_count_and_the_lost_form(signed_in, settings):
    settings.UPLOAD_MAX_FILES_PER_REQUEST = 2
    documents_before = Document.objects.count()

    response = signed_in.post(
        SAABUNUD,
        {"title": "Sünt liiga palju", "uploads": [pdf(f"{n}.pdf", 2048) for n in range(3)]},
    )
    html = response.content.decode()

    assert response.status_code == 413
    assert "<h1" in html and "Liiga palju faile korraga" in html
    assert too_many_files_refusal() in html
    assert "«Tagasi»" in html and "failid tuleb valida uuesti" in html
    assert not Matter.objects.filter(title="Sünt liiga palju").exists()
    assert Document.objects.count() == documents_before


def test_a_send_over_the_total_without_script_names_the_total(signed_in, settings):
    settings.UPLOAD_MAX_REQUEST_BYTES = 8 * 1024
    versions_before = DocumentVersion.objects.count()

    response = signed_in.post(
        SAABUNUD, {"title": "Sünt liiga suur", "uploads": pdf("suur.pdf", 20 * 1024)}
    )
    html = response.content.decode()

    assert response.status_code == 413
    assert "Failid on kokku liiga suured" in html
    assert batch_too_large_refusal() in html
    assert not Matter.objects.filter(title="Sünt liiga suur").exists()
    assert DocumentVersion.objects.count() == versions_before


def test_the_staging_refusal_stays_a_sentence_for_the_page_to_place(signed_in, settings):
    """Uus teema's staging reads this 413 and says it beside the files (app.js)."""
    settings.UPLOAD_MAX_FILES_PER_REQUEST = 1

    response = signed_in.post(
        reverse("matters:intake_stage"),
        {"files": [pdf("a.pdf"), pdf("b.pdf")]},
        HTTP_HX_REQUEST="true",
    )

    assert response.status_code == 413
    assert response["X-Juristid-Failure"] == FAILURE_KIND
    assert response.content.decode() == too_many_files_refusal()


def test_a_normal_upload_is_untouched(signed_in, reduced):
    response = signed_in.post(
        SAABUNUD,
        {"title": "Sünt paras pakk", "uploads": [pdf(f"{n}.pdf", 4096) for n in range(3)]},
    )

    assert response.status_code == 302
    matter = Matter.objects.get(title="Sünt paras pakk")
    assert DocumentVersion.objects.filter(document__matter=matter).count() == 3
