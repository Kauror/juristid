"""The Arvamused foot note to a reader the old letters are closed to."""

from __future__ import annotations

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db

SENTENCE = "Arhiivi kirjad on äriandmed: haldur näeb neid ainult kehtiva hädaligipääsuga."


def test_the_note_says_who_may_read_them(client, administrator, specialist):
    client.force_login(administrator)
    shown = client.get(reverse("submissions:sent")).content.decode()
    assert SENTENCE in shown
    assert "tavakasutajale" not in shown
    client.force_login(specialist)
    assert SENTENCE not in client.get(reverse("submissions:sent")).content.decode()
