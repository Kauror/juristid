"""«Ootel ülevaatuseks» on the status page is the number of items in the list it opens."""

from __future__ import annotations

import pytest

from app.legacy_import import onenote_coverage as cov
from app.legacy_import import onenote_diagnostics
from app.legacy_import.onenote_coverage_models import PageState
from tests.test_ls_d_onenote_coverage import enabled, world  # noqa: F401

pytestmark = pytest.mark.django_db


def test_a_page_waiting_for_its_files_is_not_one_more_item(world):  # noqa: F811
    waiting = cov.coverage_summary()["operational"]["states"][PageState.AWAITING_ASSOCIATION]
    held = cov.held_counts()["open"]
    assert waiting == 1 and held > 0

    assert onenote_diagnostics.diagnostics()["rows"]["held"] == held
