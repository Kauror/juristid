"""`opinion_archive status` and `verify`: what the archive holds, and whether it agrees."""

from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from app.legacy_import.opinion_archive import OpinionMatchCandidate, OpinionSubmissionImport
from app.legacy_import.opinion_enums import OpinionCandidateState, OpinionMatchClass
from tests import factories
from tests import synthetic_opinions as syn
from tests.opinion_archive_rows import archive_batch, filed_letter, held_letter

pytestmark = pytest.mark.django_db


@pytest.fixture
def filed(evidence_root):
    return filed_letter(
        syn.opinion(date="2024-04-10", recipient="Näidisministeerium", title="Arvamus"),
        matter=factories.ArchiveMatterFactory(),
        recipient_raw="Näidisministeerium",
    )


def _run(phase: str) -> str:
    out = StringIO()
    call_command("opinion_archive", phase, stdout=out)
    return out.getvalue()


def test_status_counts_waiting_filed_and_decided_apart(filed):
    batch = archive_batch()
    for number, state in enumerate(
        [OpinionCandidateState.PENDING, OpinionCandidateState.NOT_AN_OPINION]
    ):
        item = held_letter(
            syn.opinion(date=f"2024-07-0{number + 1}", recipient="Muu asutus", title="Arvamus"),
            batch=batch,
        )
        OpinionMatchCandidate.objects.create(
            item=item, batch=batch, match_class=OpinionMatchClass.UNMATCHED, state=state
        )

    tally = dict(line.rsplit(None, 1) for line in _run("status").strip().splitlines())
    tally = {label.strip(): int(value) for label, value in tally.items()}
    assert tally["sidumiskandidaate"] == 3
    assert tally["ülevaatust ootel"] == 1
    assert tally["rakendatud"] == 1
    assert tally["ülevaataja otsustatud"] == 1


def test_verify_accepts_records_that_agree(filed):
    assert "kõik kontrollid läbitud" in _run("verify")


def test_verify_reports_a_proposal_for_another_teema(filed):
    OpinionMatchCandidate.objects.update(matter=factories.ArchiveMatterFactory())
    with pytest.raises(CommandError, match="kontrolli viga"):
        _run("verify")


def test_verify_reports_an_applied_proposal_that_filed_nothing(filed):
    OpinionSubmissionImport.objects.update(candidate=None)
    with pytest.raises(CommandError, match="kontrolli viga"):
        _run("verify")


def test_the_loading_phases_are_gone():
    with pytest.raises(CommandError, match="invalid choice"):
        call_command("opinion_archive", "apply")


def test_coverage_refuses_a_workbook_this_database_never_read():
    with pytest.raises(CommandError, match="No register was imported"):
        call_command("reference_data", "coverage", expect_register_snapshot_sha256="c" * 64)
