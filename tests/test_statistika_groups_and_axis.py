"""The group tables put each opinion in its groups once; a count's axis is whole numbers."""

from __future__ import annotations

from datetime import date

import pytest

from app.reporting import chart_svg, opinion_stats
from app.reporting.opinions import MatterFacts, OpinionFact

PERIOD = opinion_stats.year_period(2025, date(2026, 6, 1))


def _matter(index: int) -> MatterFacts:
    return MatterFacts(
        matter_id=index,
        reference=f"2025_{index}",
        title="Teema",
        year=2025,
        received=date(2025, 3, 1),
        owner="Peeter",
        is_eu=False,
        koda_initiative=False,
        instrument="Seadus",
        areas=tuple((f"ala-{n}", f"Ala {n}") for n in range(index % 7)),
    )


def test_a_group_table_asks_for_each_teemas_groups_a_fixed_number_of_times():
    matters = [_matter(index) for index in range(40)]
    facts = [OpinionFact(m, date(2025, 4, 1), date(2025, 4, 2), "imported") for m in matters]
    asked = 0

    def areas(matter: MatterFacts):
        nonlocal asked
        asked += 1
        return matter.areas

    rows = opinion_stats.by_group(facts, matters, {}, PERIOD, areas, "Märkimata")
    assert {row.key: (row.sent, row.received) for row in rows} == {
        **{
            f"ala-{n}": (count, count)
            for n in range(6)
            if (count := sum(1 for index in range(40) if index % 7 > n))
        },
        "": (6, 6),
    }
    # Twice for each opinion and each Teema, however many groups there are.
    assert asked <= 2 * (len(facts) + len(matters))


@pytest.mark.parametrize("top", [1, 2, 11, 12, 25, 120])
def test_the_axis_of_a_count_holds_whole_numbers(top):
    ticks = chart_svg._ticks(top)
    assert all(float(tick).is_integer() for tick in ticks)
    assert ticks[-1] >= top
    assert len(ticks) <= 7


def test_the_axis_of_a_measured_half_may_hold_halves():
    assert chart_svg._ticks(11.5) == [0, 2.5, 5, 7.5, 10, 12.5]
