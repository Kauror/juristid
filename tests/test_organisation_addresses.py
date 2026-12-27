"""An institution is recorded through the forms that name it, not at an address of its own."""

from __future__ import annotations

import pytest
from django.urls import Resolver404, resolve


def test_there_is_no_separate_create_address():
    with pytest.raises(Resolver404):
        resolve("/organisatsioonid/kiirlisa/")
