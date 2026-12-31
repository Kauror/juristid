"""No figure of Statistika counts the closed archive Teemad made from OneNote pages
(docs/adr/0285). A module of its own: `world` is built once for the whole module."""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_onenote_archive_surfaces import TITLE, make

pytestmark = pytest.mark.django_db


def test_no_figure_of_statistika_moves(world, reporting_context):
    """Every metric, over all years and this year: the same with them and without."""
    from app.reporting import metric_catalogue as keys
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
    # The two OneNote-only Teemad of the world are older ones, and stay counted.
    assert before["koik", keys.ONENOTE_ONLY_MATTERS][0] == 2
    make(TITLE, "Teine leht", "Kolmas leht")
    assert figures() == before
