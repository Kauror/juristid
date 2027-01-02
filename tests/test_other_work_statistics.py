"""No figure of Statistika counts a «Muud tööd» page or a file on one (docs/adr/0290).
A module of its own: `world` is built once for the whole module."""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_other_work import make_page

pytestmark = pytest.mark.django_db


def test_no_figure_of_statistika_moves(world, reporting_context, pdf_bytes):
    """Every metric, over all years and this year: the same with a page and without."""
    from app.reporting.metric_catalogue import CATALOGUE
    from app.reporting.services import compute

    def figures() -> dict[Any, Any]:
        found = {}
        for period in ("koik", "kaesolev"):
            for key in CATALOGUE:
                r = compute(key, reporting_context(world.martin, period=period))
                found[period, key] = (
                    r.value,
                    r.coverage_count,
                    r.coverage_denominator,
                    [(s.label, s.value) for s in r.segments],
                )
        return found

    before = figures()
    make_page(world.martin, pdf_bytes)
    make_page(world.martin, pdf_bytes, title="Lõpetatud küsitlus", ended=True)
    assert figures() == before
