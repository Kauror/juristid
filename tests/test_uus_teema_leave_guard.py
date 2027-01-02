"""«Uus teema» carries the marks its leave question reads (owner, 2026-12-14).

`data-leave-guard` makes the browser ask before a half-filled form is left;
`data-draft-refused` says the page is a refused save, whose answers are drawn
back as the defaults and so would otherwise read as nothing typed
(`holdsUnsavedPage`, static/js/app.js). The browser half is
e2e/test_uus_teema_leave_guard.py.
"""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from tests import factories

pytestmark = pytest.mark.django_db

CREATE = reverse("matters:matter_create")


def _form_tag(html: str) -> str:
    match = re.search(r'<form class="form createform"[^>]*>', html)
    assert match, "the create form is not on the page"
    return match.group(0)


def test_an_opened_form_is_guarded_and_not_refused(signed_in):
    tag = _form_tag(signed_in.get(CREATE).content.decode())

    assert "data-leave-guard" in tag
    assert "data-draft-refused" not in tag


def test_a_refused_save_marks_the_form_refused(signed_in):
    response = signed_in.post(CREATE, {"title": ""})

    assert response.status_code == 400
    tag = _form_tag(response.content.decode())
    assert "data-leave-guard" in tag
    assert "data-draft-refused" in tag


def test_muuda_teemat_is_guarded_the_same_way(signed_in, specialist):
    """Owner, 2.1.2027: an edit left half done asks too. The typed text is not put
    back on a reload there: the record may have moved on in the meantime."""
    matter = factories.MatterFactory(owner=specialist)
    url = reverse("matters:matter_edit", kwargs={"pk": matter.pk})

    opened = _form_tag(signed_in.get(url).content.decode())
    refused = signed_in.post(url, {"title": ""})

    assert "data-leave-guard" in opened
    assert "data-draft-refused" not in opened
    assert "data-draft-text" not in opened
    assert refused.status_code == 400
    assert "data-draft-refused" in _form_tag(refused.content.decode())


def test_uus_teema_keeps_its_text_on_a_reload(signed_in):
    assert "data-draft-text" in _form_tag(signed_in.get(CREATE).content.decode())
