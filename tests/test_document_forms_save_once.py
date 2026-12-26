"""«Lisa uus versioon» saves once per drawn form, and a title is never cut."""

from __future__ import annotations

import re

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from app.core.errors import DomainError
from app.documents.models import Document
from app.documents.services import (
    DOCUMENT_FORM_ALREADY_SAVED,
    SAME_FILE_AS_CURRENT_VERSION,
    link_working_document,
)

pytestmark = pytest.mark.django_db


def test_the_same_drawn_form_adds_one_version(client, normal_matter, specialist, capture_evidence):
    document = capture_evidence(
        normal_matter, b"%PDF-1.4 esimene", "kiri.pdf", "application/pdf"
    ).document
    client.force_login(specialist)
    page = client.get(reverse("documents:document_detail", args=[document.pk])).content.decode()
    form = page.split(reverse("documents:add_version", args=[document.pk]))[1].split("</form>")[0]
    token = re.search(r'name="salvestus" value="([^"]+)"', form).group(1)

    def press():
        return client.post(
            reverse("documents:add_version", args=[document.pk]),
            {
                "salvestus": token,
                "upload": SimpleUploadedFile("uus.pdf", b"%PDF-1.4 teine", "application/pdf"),
            },
        )

    press()
    again = press()

    assert document.versions.count() == 2
    assert str(list(get_messages(again.wsgi_request))[-1]) == DOCUMENT_FORM_ALREADY_SAVED


def test_a_working_documents_title_is_refused_rather_than_cut(normal_matter, specialist):
    with pytest.raises(DomainError, match="liiga pikk"):
        link_working_document(
            matter=normal_matter,
            title="a" * 401,
            web_url="https://example.invalid/fail",
            created_by=specialist,
        )
    assert not Document.objects.filter(matter=normal_matter).exists()


def test_the_file_the_document_already_has_is_not_added_again(
    client, normal_matter, specialist, capture_evidence
):
    content = b"%PDF-1.4 esimene"
    document = capture_evidence(normal_matter, content, "kiri.pdf", "application/pdf").document
    client.force_login(specialist)

    def add(body):
        response = client.post(
            reverse("documents:add_version", args=[document.pk]),
            {"upload": SimpleUploadedFile("uus.pdf", body, "application/pdf")},
        )
        return str(list(get_messages(response.wsgi_request))[-1])

    assert add(content) == ("See fail on sama mis kehtiv versioon. Uut versiooni ei lisatud.")
    assert document.versions.count() == 1

    # Another file, and then the first one again, are both new versions.
    add(content + b" teine")
    add(content)
    assert document.versions.count() == 3


def test_another_file_can_be_chosen_on_the_form_that_was_refused(
    client, normal_matter, specialist, capture_evidence
):
    content = b"%PDF-1.4 esimene"
    document = capture_evidence(normal_matter, content, "kiri.pdf", "application/pdf").document
    client.force_login(specialist)
    page = client.get(reverse("documents:document_detail", args=[document.pk])).content.decode()
    form = page.split(reverse("documents:add_version", args=[document.pk]))[1].split("</form>")[0]
    token = re.search(r'name="salvestus" value="([^"]+)"', form).group(1)

    def add(body):
        response = client.post(
            reverse("documents:add_version", args=[document.pk]),
            {
                "salvestus": token,
                "upload": SimpleUploadedFile("uus.pdf", body, "application/pdf"),
            },
        )
        return str(list(get_messages(response.wsgi_request))[-1])

    assert add(content) == SAME_FILE_AS_CURRENT_VERSION
    assert document.versions.count() == 1

    assert add(content + b" teine") == "Uus versioon on salvestatud."
    assert document.versions.count() == 2
    assert add(content + b" kolmas") == DOCUMENT_FORM_ALREADY_SAVED
    assert document.versions.count() == 2
