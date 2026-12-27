"""Haldus → OneNote → Ootel kirjed: a shared page's new file goes to every Teema of the page."""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.documents.models import Document
from app.legacy_import.onenote_coverage_models import HoldDecisionKind, OneNoteHoldDecision
from tests import test_ls2_c_onenote_holds as holds

world, people, gate, signed = holds.world, holds.people, holds.gate, holds.signed

pytestmark = pytest.mark.django_db

URL = "haldus:onenote_holds"


def test_the_form_puts_the_file_on_every_teema(signed, world, people):
    client = signed["client"]
    item = holds._item("shared:", people["reader"])
    page = client.get(reverse(URL), {"kirje": item.key})
    text = page.content.decode()
    assert "Seotud kõigi teemadega" in text
    assert "Fail lisatakse kõigi lehega seotud teemade dokumendiks tavalise impordi kaudu" in text
    assert "Vali üks teema" not in text and "faili ei saa" not in text
    assert 'name="koik" value="1"' in text

    response = client.post(
        reverse(URL),
        {
            "kirje": item.key,
            "decision": HoldDecisionKind.ASSOCIATE,
            "koik": "1",
            "reason": holds.REASON,
            "token": page.context["token"],
        },
        follow=True,
    )
    # Nothing of the item is held any more, so the list is where it leads.
    assert response.redirect_chain == [(reverse(URL), 302)]
    assert response.status_code == 200
    assert "Otsus on salvestatud." in response.content.decode()
    for matter in (world["a"], world["b"]):
        assert Document.objects.filter(matter=matter, title="jagatud.pdf").count() == 1
    assert OneNoteHoldDecision.objects.count() == 1
