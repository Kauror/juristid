"""The health answer says live or test; the OneNote status counts failed pages and files apart."""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.legacy_import import onenote_coverage, onenote_diagnostics
from app.legacy_import.onenote_coverage_models import PageState
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("role", "said"),
    [("live", "live"), (" TEST ", "test"), ("", "unknown"), ("liev", "unknown")],
)
def test_the_health_answer_says_which_instance_this_is(client, settings, role, said):
    settings.JURISTID_INSTANCE_ROLE = role

    answer = client.get("/healthz")

    assert answer.status_code == 200 and answer.json()["instance"] == said


def test_failed_pages_and_failed_files_are_two_numbers(client, settings, monkeypatch):
    apply_admin_gate(settings)
    summary = onenote_coverage.coverage_summary()
    summary["operational"]["states"][PageState.FAILED] = 41
    summary["operational"]["attachments_failed"] = 57
    monkeypatch.setattr(onenote_coverage, "coverage_summary", lambda: summary)

    rows = onenote_diagnostics.diagnostics()["rows"]
    assert (rows["failed_pages"], rows["failed_files"]) == (41, 57)

    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    page = client.get(reverse("haldus:processing")).content.decode()
    assert "<dt>Ebaõnnestunud lehti</dt><dd>41</dd>" in page
    assert "<dt>Ebaõnnestunud faile</dt><dd>57</dd>" in page
