"""`get_metric`: the Statistika figures an AI client asks for by name (docs/adr/0249).

Nothing is counted here. A figure is whatever `app.reporting.services.compute` answers for the
same `ReportingContext` the Statistika pages build, so the number a lawyer reads in ChatGPT is
the number on the page, with the page's own population rules (visible real records only, the
metric's own time basis, its own minimum population and coverage). A metric the selector grades
INSUFFICIENT_DATA or NOT_APPLICABLE is returned without a value, as the page prints no number
for it (`MetricResult.has_value`).

The filters are the page's: the period, and the record mode, origin, track, stage and Valdkond.
Each is checked against the page's own vocabulary and refused when unknown, because the selectors
treat an unknown key as an empty population and a zero is not an answer to a typo.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from django.utils import timezone

from app.matters.enums import MatterOrigin, RecordMode
from app.reporting import context as ctx
from app.reporting import services
from app.reporting.archive_access import ArchiveMetricWithheld
from app.reporting.metric_catalogue import CATALOGUE
from app.reporting.metric_types import MetricResult
from app.taxonomy.vocabulary import selectable_policy_areas
from app.workflow.enums import Track
from app.workflow.models import StageVocabulary

#: The page's quick periods, under names an English-speaking client can type.
PERIOD_NAMES = {
    "current": ctx.PERIOD_CURRENT,
    "previous": ctx.PERIOD_PREVIOUS,
    "last5": ctx.PERIOD_LAST_FIVE,
    "all": ctx.PERIOD_ALL,
}
_YEARS = re.compile(r"^\d{4}(-\d{4})?$")

CAVEAT = (
    "These are Statistika's own figures, computed by the page's functions for the records you "
    "may see (real data only). A metric marked INSUFFICIENT_DATA or NOT_APPLICABLE has no value "
    "on purpose. «Period» is read against each metric's own time basis, which is named in the "
    "metric; metrics with respects_period false cover the whole archive whatever the period."
)


class MetricError(ValueError):
    """The request cannot be answered as asked; the message is for the caller."""


@dataclass(frozen=True)
class Filters:
    period: str
    record_mode: str
    origin: str
    track: str
    stage: str
    valdkond: str


def _definition_row(key: str) -> dict[str, Any]:
    definition = CATALOGUE[key]
    return {
        "metric": key,
        "label": definition.label_et,
        "description": definition.description_et,
        "population": definition.source_population_et,
        "time_basis": definition.time_basis.label,
        "unit": definition.unit.label,
        "respects_period": definition.respects_period,
        "earliest_reliable_year": definition.earliest_reliable_period,
        "version": definition.version,
    }


def _catalogue_row(key: str) -> dict[str, Any]:
    """The short form: enough to choose a metric; the full definition comes with its answer."""
    definition = CATALOGUE[key]
    description = definition.description_et.strip()
    if len(description) > 110:
        description = description[:109].rstrip() + "…"
    return {
        "metric": key,
        "label": definition.label_et,
        "description": description,
        "time_basis": definition.time_basis.label,
        "respects_period": definition.respects_period,
    }


def catalogue() -> dict[str, Any]:
    """Every metric the page can compute, with what it counts and over which clock."""
    rows = [_catalogue_row(key) for key in sorted(CATALOGUE)]
    return {
        "metrics": rows,
        "total": len(rows),
        "periods": [*PERIOD_NAMES, "YYYY", "YYYY-YYYY"],
        "note": CAVEAT,
    }


def _period(raw: str | None, today: Any) -> ctx.Period:
    value = (raw or "current").strip()
    if value in PERIOD_NAMES:
        return ctx.parse_period(PERIOD_NAMES[value], today)
    if not _YEARS.match(value):
        raise MetricError(
            "period must be one of: current, previous, last5, all, a year (2025) or a range of "
            "years (2023-2025)."
        )
    period = ctx.parse_period(value, today)
    if period.key != value:
        # `parse_period` falls back to the default for a span it cannot read.
        raise MetricError("That period cannot be read: the years must be in order and valid.")
    return period


def _checked(filters: Filters) -> None:
    if filters.record_mode and filters.record_mode not in RecordMode.values:
        raise MetricError(f"record_mode must be one of: {', '.join(RecordMode.values)}.")
    if filters.origin and filters.origin not in MatterOrigin.values:
        raise MetricError(f"origin must be one of: {', '.join(MatterOrigin.values)}.")
    if filters.track and filters.track not in Track.values:
        raise MetricError(f"track must be one of: {', '.join(Track.values)}.")
    if (
        filters.stage
        and not StageVocabulary.objects.filter(key=filters.stage, is_active=True).exists()
    ):
        raise MetricError("stage is not a known stage key.")
    if filters.valdkond and not selectable_policy_areas().filter(key=filters.valdkond).exists():
        raise MetricError("valdkond is not a known Valdkond key.")


def _segments(result: MetricResult) -> list[dict[str, Any]]:
    return [
        {
            "label": segment.label,
            "value": segment.value,
            "unknown_bucket": segment.is_unknown,
            "note": segment.note or None,
        }
        for segment in result.segments
    ]


def _matrix(result: MetricResult) -> dict[str, Any] | None:
    matrix = result.matrix
    if matrix is None or matrix.is_empty:
        return None
    return {
        "row_header": matrix.row_header,
        "column_header": matrix.column_header,
        "columns": list(matrix.columns),
        "rows": [
            {
                "label": row.label,
                "cells": [None if cell.missing else cell.value for cell in row.cells],
                "total": row.total,
            }
            for row in matrix.rows
        ],
        "column_totals": list(matrix.column_totals),
        "grand_total": matrix.grand_total,
        "note": matrix.folded_note or None,
    }


def _distribution(result: MetricResult) -> dict[str, Any] | None:
    shape = result.distribution
    if shape is None or shape.is_empty:
        return None
    return {
        "n": shape.n,
        "median": shape.median,
        "p75": shape.p75,
        "p90": shape.p90,
        "p95": shape.p95,
        "maximum": shape.maximum,
        "total": shape.total,
    }


def _comparison(result: MetricResult) -> dict[str, Any] | None:
    comparison = result.comparison
    if comparison is None:
        return None
    return {
        "current": {"period": comparison.current_period_label, "value": comparison.current_value},
        "previous": {
            "period": comparison.previous_period_label,
            "value": comparison.previous_value,
        },
        "change": comparison.absolute_change,
        "change_percent": (
            None if comparison.percent_change is None else round(comparison.percent_change, 1)
        ),
        "measured_up_to": (
            comparison.coverage_cutoff.isoformat() if comparison.coverage_cutoff else None
        ),
        "cutoff_note": comparison.cutoff_note or None,
    }


def answer(user: Any, key: str, filters: Filters) -> dict[str, Any]:
    """One metric, exactly as the page computes it for this reader."""
    if key not in CATALOGUE:
        raise MetricError("Unknown metric: call get_metric with no metric to list them.")
    _checked(filters)
    today = timezone.localdate()
    period = _period(filters.period, today)
    context = ctx.ReportingContext(
        viewer=user,
        period=period,
        today=today,
        now=timezone.now(),
        record_mode=filters.record_mode,
        origin=filters.origin,
        track=filters.track,
        stage_key=filters.stage,
        policy_area_key=filters.valdkond,
    )
    if services.withheld(key, context):
        raise LookupError(key)
    try:
        result = services.compute(key, context)
    except ArchiveMetricWithheld as exc:
        raise LookupError(key) from exc

    coverage = None
    if result.coverage_denominator is not None:
        percent = result.coverage_percentage
        coverage = {
            "counted": result.coverage_count or 0,
            "out_of": result.coverage_denominator,
            "percent": None if percent is None else round(percent, 1),
        }
    return {
        **_definition_row(key),
        "period": {
            "label": period.label,
            "from_year": period.start_year,
            "to_year": period.end_year,
            "applies": CATALOGUE[key].respects_period,
        },
        "filters": {
            name: value
            for name, value in {
                "record_mode": filters.record_mode,
                "origin": filters.origin,
                "track": filters.track,
                "stage": filters.stage,
                "valdkond": filters.valdkond,
            }.items()
            if value
        },
        "status": result.status.value,
        "value": result.value if result.has_value else None,
        "records_in_scope": result.population_count,
        "records_counted": result.eligible_count,
        "coverage": coverage,
        "segments": _segments(result),
        "matrix": _matrix(result),
        "distribution": _distribution(result),
        # Withheld with the value: the earlier side may be a 0 nobody measured.
        "comparison": _comparison(result) if result.has_value else None,
        "notes": list(result.notes),
        "caveat": CAVEAT,
    }
