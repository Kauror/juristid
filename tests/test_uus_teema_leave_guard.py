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
