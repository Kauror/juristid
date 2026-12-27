"""Who the old letters are closed to, in the words the refusal uses."""

from __future__ import annotations

import pytest
from django.core.exceptions import PermissionDenied

from app.legacy_import.opinion_access import require_archive_reader

pytestmark = pytest.mark.django_db

SENTENCE = "Arhiivi kirjad on äriandmed: haldur näeb neid ainult kehtiva hädaligipääsuga."


def test_the_refusal_names_the_rule_that_refuses(administrator, specialist):
    with pytest.raises(PermissionDenied) as refused:
        require_archive_reader(administrator)
    assert str(refused.value) == SENTENCE
    require_archive_reader(specialist)
