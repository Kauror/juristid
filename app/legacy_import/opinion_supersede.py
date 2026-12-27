"""Whether the chain of replaced proposals still holds together.

A later run of the archive load could reclassify a letter. The old proposal then stayed,
marked SUPERSEDED, with a pointer to the one that replaced it and the reason. The load is
gone (docs/adr/0019, amendment 2026-12-27); the rows and this check stay.
"""

from __future__ import annotations

from django.db import models

from app.legacy_import.opinion_archive import OpinionMatchCandidate
from app.legacy_import.opinion_enums import OpinionCandidateState


def superseded_findings() -> list[str]:
    """Aggregate integrity checks over the supersession chain."""
    findings: list[str] = []

    dangling = OpinionMatchCandidate.objects.filter(
        state=OpinionCandidateState.SUPERSEDED, superseded_by__isnull=True
    ).count()
    if dangling:
        findings.append(f"{dangling} asendatud kandidaadil puudub asendaja")

    unreasoned = OpinionMatchCandidate.objects.filter(
        state=OpinionCandidateState.SUPERSEDED, supersession_reason=""
    ).count()
    if unreasoned:
        findings.append(f"{unreasoned} asendatud kandidaadil puudub põhjus")

    # A pointer set on a row that is not in the SUPERSEDED state: the two ways
    # of saying the same thing have come apart, and a queue filtering on state
    # would show a retired proposal as live.
    inconsistent = (
        OpinionMatchCandidate.objects.filter(superseded_by__isnull=False)
        .exclude(state=OpinionCandidateState.SUPERSEDED)
        .count()
    )
    if inconsistent:
        findings.append(f"{inconsistent} kandidaadil on asendaja, kuid olek ei ole ASENDATUD")

    crossed = (
        OpinionMatchCandidate.objects.filter(superseded_by__isnull=False)
        .exclude(superseded_by__item_id=models.F("item_id"))
        .count()
    )
    if crossed:
        findings.append(f"{crossed} kandidaadi asendaja käib teise arhiivikirje kohta")

    return findings
