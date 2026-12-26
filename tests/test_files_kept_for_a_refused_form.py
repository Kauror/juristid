"""A refused form keeps so many files, and says so about the rest."""

from __future__ import annotations

import pytest

from app.documents import pending
from app.documents.uploads import AcceptedUpload
from tests.test_intake_staging_quotas import _messages, _refused_post

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("evidence_root")]

TOO_MANY = "Vormi juurde mahub kuni 25 faili. Ülejäänud failid vali salvestamisel uuesti."


def _files(count):
    return [
        AcceptedUpload(content=b"%PDF-1.4", filename=f"{at}.pdf", mime_type="application/pdf")
        for at in range(count)
    ]


@pytest.mark.parametrize(("chosen", "said"), [(25, []), (26, [TOO_MANY])])
def test_the_files_over_the_limit_are_named_as_left_out(client, chosen, said):
    refusals: list[str] = []

    held = pending.hold(client.session, _files(chosen), refusals=refusals)

    assert len(held) == 25
    assert refusals == said


def test_a_store_that_is_full_is_the_one_reason_given(client, settings):
    settings.PENDING_UPLOAD_MAX_HELD_BYTES = 1
    refusals: list[str] = []

    assert pending.hold(client.session, _files(26), refusals=refusals) == []
    assert refusals == [pending.HOLD_REFUSED]


def test_the_form_shows_it(signed_in, monkeypatch):
    monkeypatch.setattr(pending, "MAX_HELD_FILES", 1)

    response = _refused_post(signed_in, "a.pdf", "b.pdf")

    assert len(response.context["held_files"]) == 1
    assert pending.TOO_MANY_TO_HOLD in _messages(response)
