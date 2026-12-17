"""«Osakaal» of a breakdown whose groups overlap is a share of the Teemad (QA w2-02).

A Teema can sit in several valdkonnad, so the groups of «Teemad valdkonna
järgi» add up to more than the Teemad. The ring already refuses such a
breakdown (r153); the table's «Osakaal», the block CSV and the chart text
divided by the sum of the groups, so production read Keskkond 41 of 291
Teemad as 13,4 % (41 of 306 group memberships) instead of 14,1 %.

No database.
"""

from __future__ import annotations

from app.reporting import charts
from app.reporting import metric_catalogue as keys
from app.reporting.exports import block_csv
from app.reporting.metric_types import MetricResult, Segment


def _overlapping() -> MetricResult:
    # 4 Teemad: 3 in Keskkond, 2 in Maksud (one Teema in both).
    return MetricResult(
        definition=keys.CATALOGUE[keys.MATTERS_BY_POLICY_AREA],
        population_count=4,
        segments=(Segment(label="Keskkond", value=3), Segment(label="Maksud", value=2)),
    )


def _disjoint() -> MetricResult:
    return MetricResult(
        definition=keys.CATALOGUE[keys.MATTERS_BY_POLICY_AREA],
        population_count=5,
        segments=(Segment(label="Keskkond", value=3), Segment(label="Maksud", value=2)),
    )


def test_the_table_share_is_of_the_teemad_when_groups_overlap():
    assert [bar.share_text for bar in charts.bars(_overlapping())] == ["75,0%", "50,0%"]


def test_the_chart_text_totals_the_teemad_when_groups_overlap():
    sentence = charts.summarise(_overlapping())
    assert "kokku 4." in sentence, sentence
    assert "Keskkond 3 (75%)" in sentence, sentence


def _body(response) -> bytes:
    return b"".join(response.streaming_content)


def test_the_block_csv_share_is_of_the_teemad_when_groups_overlap():
    body = _body(block_csv(_overlapping(), trend=False)).decode("utf-8-sig")
    assert body.splitlines()[1:] == ["Keskkond;3;75,0", "Maksud;2;50,0"]


def test_groups_that_do_not_overlap_keep_the_share_of_their_sum():
    assert [bar.share_text for bar in charts.bars(_disjoint())] == ["60,0%", "40,0%"]
    assert "kokku 5." in charts.summarise(_disjoint())


def test_a_result_without_a_population_keeps_the_share_of_its_groups():
    result = MetricResult(
        definition=keys.CATALOGUE[keys.MATTERS_BY_POLICY_AREA],
        segments=(Segment(label="A", value=1), Segment(label="B", value=3)),
    )
    assert [bar.share_text for bar in charts.bars(result)] == ["25,0%", "75,0%"]
