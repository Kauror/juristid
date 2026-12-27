"""«Kuude lõikes» with more than eight lawyers: each has a colour of their own."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from django.conf import settings

from app.reporting import chart_spec, chart_svg, opinion_stats
from app.reporting.charts import PALETTE_SIZE
from app.reporting.opinions import MatterFacts, OpinionFact

PERIOD = opinion_stats.year_period(2025, date(2026, 6, 1))
OWNERS = [f"Jurist {chr(ord('A') + index)}" for index in range(12)]


def _month_chart():
    facts = [
        OpinionFact(
            MatterFacts(
                matter_id=index,
                reference=f"2025_{index}",
                title="Teema",
                year=2025,
                received=date(2025, 3, 1),
                owner=owner,
                is_eu=False,
                koda_initiative=False,
                instrument="Seadus",
            ),
            date(2025, 4, 1),
            None,
            "imported",
        )
        for index, owner in enumerate(OWNERS)
    ]
    bars, owners = opinion_stats.monthly(facts, PERIOD)
    return bars, chart_spec.monthly(bars, owners, PERIOD, "", sent=len(facts))


def test_twelve_lawyers_have_twelve_slots_and_the_legend_agrees_with_the_column():
    bars, spec = _month_chart()
    legend = {series.name: series.slot for series in spec.series}
    assert len(set(legend.values())) == len(OWNERS)
    april = next(bar for bar in bars if bar.total)
    assert {segment.owner: str(segment.slot) for segment in april.segments} == legend


def test_every_slot_has_a_colour_on_the_page_and_in_the_picture():
    css = (Path(settings.BASE_DIR) / "static/css/app.css").read_text(encoding="utf-8")
    slots = [str(index) for index in range(PALETTE_SIZE)]
    on_page = {}
    for prefix, name in (("statseries", "background"), ("statview__s", "--statview-colour")):
        found = re.findall(rf"^\.{prefix}--(\d+) {{ {name}: (.+); }}$", css, re.M)
        on_page[prefix] = dict(found)
        assert sorted(on_page[prefix], key=int) == slots
    # The columns, the lines and the legend draw one lawyer in one colour.
    assert on_page["statseries"] == on_page["statview__s"]
    assert len({chart_svg.SERIES[slot] for slot in slots}) == PALETTE_SIZE

    _, spec = _month_chart()
    picture = chart_svg.render(spec, generated=date(2026, 6, 1))
    for series in spec.series:
        # Once in the legend and once in the month's column.
        assert picture.count(f'fill="{chart_svg.SERIES[series.slot]}"') >= 2
