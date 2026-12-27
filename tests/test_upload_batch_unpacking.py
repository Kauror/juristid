"""The files of one save are opened within one count and one unpacking budget (docs/adr/0269)."""

from __future__ import annotations

import io
import os
import zipfile
from typing import Any

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from app.documents import uploads as upload_door
from app.documents.enums import DocumentRole
from app.documents.file_door import RefusalReason, UnpackingBudget, look_inside
from app.documents.models import Document
from app.documents.services import read_uploads
from app.documents.upload_body import BytesBody
from app.documents.uploads import ZIP_UNREADABLE_REFUSED, UploadRejected
from app.matters.intake import (
    MAX_INTAKE_FILES,
    TOO_MANY_INTAKE_FILES,
    read_incoming_files,
    validate_uploads,
)
from app.matters.models import Matter
from app.matters.workspace import add_matter_koda_opinion
from tests import factories

pytestmark = pytest.mark.django_db

#: What one packed file below unpacks to.
UNPACKED = 30_000


def package(name: str, *, nested: bool = False) -> SimpleUploadedFile:
    """A small ZIP with one PDF of :data:`UNPACKED` bytes in it."""
    content = b"%PDF-1.7\n" + os.urandom(1_000)
    member, content = "kiri.pdf", content.ljust(UNPACKED, b"\x00")
    for _ in range(2 if nested else 1):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(member, content)
        member, content = "sees.zip", buffer.getvalue()
    return SimpleUploadedFile(name, content, content_type="application/zip")


def pdf(name: str) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, b"%PDF-1.7 " + name.encode(), content_type="application/pdf")


@pytest.fixture
def room_for_two(settings):
    """A save may unpack 70 000 bytes: two of the packages above, not three."""
    settings.UPLOAD_MAX_REQUEST_BYTES = 35_000


@pytest.fixture
def opened(monkeypatch) -> list[str]:
    """The names of the files that were opened, in order."""
    names: list[str] = []
    real = upload_door.read_upload

    def counting(uploaded: Any, *args: Any) -> Any:
        names.append(uploaded.name)
        return real(uploaded, *args)

    monkeypatch.setattr(upload_door, "read_upload", counting)
    return names


THREE = ("esimene.zip", "teine.zip", "kolmas.zip")
NAMED = f"kolmas.zip — {ZIP_UNREADABLE_REFUSED}"


def said(response: Any) -> list[str]:
    return [str(message) for message in get_messages(response.wsgi_request)]


# -- the budget ----------------------------------------------------------------


def test_the_budget_is_twice_what_a_request_carries(settings):
    assert UnpackingBudget().left == 2 * settings.UPLOAD_MAX_REQUEST_BYTES


def test_a_zip_over_what_is_left_is_refused_and_not_counted():
    budget = UnpackingBudget(UNPACKED - 1)
    refusal = look_inside("application/zip", BytesBody(package("a.zip").read()), budget)
    assert refusal is not None and refusal.reason == RefusalReason.ZIP_UNREADABLE
    assert budget.left == UNPACKED - 1


def test_a_zip_in_a_zip_counts_at_both_levels():
    budget = UnpackingBudget(10 * UNPACKED)
    assert (
        look_inside("application/zip", BytesBody(package("a.zip", nested=True).read()), budget)
        is None
    )
    assert budget.left < 9 * UNPACKED


def test_a_zip_refused_for_the_budget_is_not_unpacked(monkeypatch):
    monkeypatch.setattr(
        "app.documents.file_door._read_member", lambda *a: pytest.fail("a member was unpacked")
    )
    assert look_inside("application/zip", BytesBody(package("a.zip").read()), UnpackingBudget(1))


# -- every door that takes several files ---------------------------------------


def test_files_added_to_a_teema_share_the_budget(room_for_two):
    with pytest.raises(UploadRejected) as refused:
        read_uploads([package(name) for name in THREE])
    assert str(refused.value) == NAMED
    assert len(read_uploads([package(name) for name in THREE[:2]])) == 2


def test_an_opinion_and_its_working_documents_share_the_budget(room_for_two, specialist):
    matter = factories.MatterFactory(owner=specialist)
    with pytest.raises(UploadRejected) as refused:
        add_matter_koda_opinion(
            matter=matter,
            author=specialist,
            recipients=[factories.OrganisationFactory()],
            sent_on=timezone.localdate(),
            uploads=[package(name) for name in THREE[:2]],
            working_uploads=[package(THREE[2])],
        )
    assert ZIP_UNREADABLE_REFUSED in str(refused.value)
    assert not Document.objects.filter(role=DocumentRole.KODA_SUBMISSION_FINAL).exists()


def test_incoming_files_share_the_budget(room_for_two):
    accepted, refusals = read_incoming_files([package(name) for name in THREE])
    assert [one.filename for one in accepted] == list(THREE[:2])
    assert refusals == [NAMED]
    with pytest.raises(UploadRejected):
        validate_uploads([package(name) for name in THREE])


def test_uus_teema_keeps_what_fits_and_names_the_rest(room_for_two, signed_in):
    response = signed_in.post(
        reverse("matters:matter_create"),
        {"title": "Uus eelnõu", "files": [package(name) for name in THREE]},
    )
    assert response.status_code == 400
    assert said(response) == [NAMED]
    page = response.content.decode()
    assert "esimene.zip" in page and "teine.zip" in page
    assert not Matter.objects.exists()


def test_staged_files_share_the_budget(room_for_two, signed_in):
    response = signed_in.post(
        reverse("matters:intake_stage"), {"files": [package(name) for name in THREE]}
    )
    assert response.status_code == 400
    assert NAMED in response.content.decode()
    session = response.context["intake_session"]
    assert [one.original_filename for one in session.files.order_by("ordinal")] == list(THREE[:2])


# -- the count -----------------------------------------------------------------


@pytest.mark.parametrize("door", ["matters:matter_create", "matters:intake_stage"])
def test_files_over_the_count_are_named_and_never_opened(door, signed_in, opened):
    names = [f"fail-{number:02}.pdf" for number in range(MAX_INTAKE_FILES + 2)]
    response = signed_in.post(
        reverse(door), {"title": "Uus eelnõu", "files": [pdf(name) for name in names]}
    )
    assert response.status_code == 400
    assert opened == names[:MAX_INTAKE_FILES]
    page = response.content.decode()
    for name in names[MAX_INTAKE_FILES:]:
        assert f"{name} — {TOO_MANY_INTAKE_FILES}" in page
    assert not Matter.objects.exists()


def test_as_many_files_as_the_form_says_are_filed(signed_in):
    files = [pdf(f"fail-{number:02}.pdf") for number in range(MAX_INTAKE_FILES)]
    response = signed_in.post(
        reverse("matters:matter_create"), {"title": "Uus eelnõu", "files": files}
    )
    assert response.status_code == 302
    assert Matter.objects.get().documents.count() == MAX_INTAKE_FILES
