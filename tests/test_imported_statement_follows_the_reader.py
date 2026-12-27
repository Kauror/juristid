"""The imported statement of a sent opinion follows what the reader may see.

It has no visibility of its own and does not say which opinion it is about, so
every count of sent opinions leaves it out for a reader who may not see one of
the Teema's own sent opinions (`reporting.opinions.opinion_facts`).
"""

from __future__ import annotations

import datetime as dt
import uuid

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from app.core.authorization import without_restricted
from app.core.enums import Visibility
from app.legacy_import.lovable_sync_models import (
    LovableOpinionOutcome,
    LovableSyncRun,
    OpinionOutcome,
    SyncMode,
    SyncTrigger,
)
from app.mcp_server import readers
from app.reporting import opinions
from app.submissions.enums import SubmissionStatus
from tests import factories

pytestmark = pytest.mark.django_db

DAY = dt.date(2026, 6, 1)


@pytest.fixture
def teemad(capture_evidence):
    """One Teema with a «Piiratud» opinion, one with an ordinary one, one with none."""
    run = LovableSyncRun.objects.create(
        run_key="arvamuste-seis",
        mode=SyncMode.APPLY,
        trigger=SyncTrigger.SCHEDULED,
        started_at=timezone.now(),
        mapping_version="lovable-sync/test",
    )

    def build(title, visibility=None, status=SubmissionStatus.SENT):
        matter = factories.MatterFactory(title=title, reporting_year=2026, reference_year=2026)
        if visibility is not None:
            factories.SubmissionFactory(
                matter=matter,
                status=status,
                sent_at=dt.datetime(2026, 6, 1, 9, tzinfo=dt.UTC),
                final_version=capture_evidence(
                    matter,
                    f"%PDF-1.4 {title}".encode(),
                    "arvamus.pdf",
                    "application/pdf",
                    visibility_override=visibility,
                ),
                visibility_override=visibility,
            )
        LovableOpinionOutcome.objects.create(
            matter=matter,
            source_id=uuid.uuid4(),
            outcome=OpinionOutcome.SENT,
            sent_on=DAY,
            run=run,
            source_snapshot_sha256="0" * 64,
            recorded_at=timezone.now(),
        )
        return matter

    return build


def _counted(user, matters=None):
    return sorted(
        (fact.matter.title, fact.source) for fact in opinions.opinion_facts(user, matters)
    )


@pytest.mark.parametrize(
    "status", [SubmissionStatus.SENT, SubmissionStatus.WITHDRAWN, SubmissionStatus.SUPERSEDED]
)
def test_the_statement_is_counted_only_beside_opinions_the_reader_sees(specialist, teemad, status):
    limited = teemad("Piiratud arvamusega", Visibility.RESTRICTED, status)
    teemad("Tavalise arvamusega", Visibility.NORMAL)
    teemad("Ilma arvamuseta")
    everything = [
        ("Ilma arvamuseta", opinions.SOURCE_IMPORTED),
        ("Piiratud arvamusega", opinions.SOURCE_SUBMISSION),
        ("Tavalise arvamusega", opinions.SOURCE_SUBMISSION),
    ]
    assert _counted(specialist) == everything
    with without_restricted():
        assert _counted(specialist) == [row for row in everything if row[0] != limited.title]
        one = opinions.matter_facts(specialist, only=[limited.pk])
        assert list(one) == [limited.pk]
        assert _counted(specialist, one) == []
    assert _counted(specialist) == everything


def test_the_tools_count_the_same_opinions(specialist, teemad, settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"
    limited = teemad("Piiratud arvamusega", Visibility.RESTRICTED)
    teemad("Ilma arvamuseta")

    def counts():
        return readers.matter_snapshot(specialist, str(limited.pk))["counts"]

    assert counts()["opinions_sent"] == 1
    with without_restricted():
        assert counts()["opinions_sent"] == 0


def test_a_reader_of_everything_pays_no_extra_statement(specialist, teemad, monkeypatch):
    teemad("Tavalise arvamusega", Visibility.NORMAL)
    with CaptureQueriesContext(connection) as now:
        opinions._opinion_facts(specialist)
    monkeypatch.setattr(opinions, "_teemad_with_unseen_opinions", lambda user, scope: set())
    with CaptureQueriesContext(connection) as without:
        opinions._opinion_facts(specialist)
    assert len(now) == len(without)
