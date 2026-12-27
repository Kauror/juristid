"""The nightly ``documents`` step: new files are read into search every night, bounded.

Held here: waiting files are read and the queue empties; the per-night limit and the step's
deadline are kept (the rest waits for the next night); a dry run reads nothing; an unreadable
file is counted, never the step's failure; the reader being unavailable is FAILED; the outcome
is classified from the command's own line; and the step is wired into the schedule and the
cycle script like the other in-container steps.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import time
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import call_command

from app.core import nightly_outcome, nightly_schedule
from app.documents.enums import ExtractionState
from app.documents.extraction import orchestrator
from app.documents.extraction.orchestrator import pending_versions
from app.documents.management.commands import nightly_read_documents as step
from tests import synthetic_corpus as corpus

pytestmark = pytest.mark.django_db

PDF = "application/pdf"
SINCE = dt.datetime(2026, 12, 11, 22, tzinfo=dt.UTC)


@pytest.fixture
def waiting(normal_matter, capture_evidence):
    """``n`` stored PDFs waiting to be read."""

    def make(n: int):
        return [
            capture_evidence(normal_matter, corpus.government_pdf(), f"kiri-{i}.pdf", PDF)
            for i in range(n)
        ]

    return make


def _outcome(out: str) -> dict:
    line = next(x for x in out.splitlines() if x.startswith(step.OUTCOME_PREFIX))
    return json.loads(line.removeprefix(step.OUTCOME_PREFIX))


def _run(*args: str) -> tuple[dict, int]:
    out = io.StringIO()
    code = 0
    try:
        call_command(
            "nightly_read_documents", "--outcome-json", *args, stdout=out, stderr=io.StringIO()
        )
    except SystemExit as exc:
        code = int(exc.code or 0)
    return _outcome(out.getvalue()), code


def test_waiting_files_are_read_and_the_queue_empties(waiting) -> None:
    versions = waiting(3)
    reported, code = _run()
    assert code == 0
    assert reported["status"] == "ok" and reported["stopped"] == step.EMPTY
    assert reported["read"] >= 3 and reported["done"] >= 3
    assert reported["pending_left"] == 0
    for version in versions:
        version.refresh_from_db()
        assert version.extraction_state == ExtractionState.DONE
    # A second night finds nothing new.
    again, _ = _run()
    assert again["read"] == 0 and again["pending_before"] == 0


def test_the_limit_leaves_the_rest_for_the_next_night(waiting) -> None:
    waiting(3)
    before = pending_versions().count()
    reported, code = _run("--limit", "2")
    assert code == 0
    assert reported["read"] == 2 and reported["stopped"] == step.LIMIT
    assert reported["pending_left"] == before - 2


def test_the_default_limit_comes_from_the_settings(waiting, settings) -> None:
    waiting(2)
    settings.NIGHTLY_DOCUMENTS_LIMIT = 1
    reported, _ = _run()
    assert reported["read"] == 1 and reported["stopped"] == step.LIMIT


def test_no_new_file_is_started_near_the_deadline(waiting, monkeypatch) -> None:
    waiting(2)
    monkeypatch.setenv(step.STEP_DEADLINE_ENV, f"{time.time() + step.MARGIN_SECONDS - 5:.3f}")
    reported, code = _run()
    assert code == 0
    assert reported["read"] == 0 and reported["stopped"] == step.DEADLINE
    assert reported["status"] == "ok"


def test_an_unreadable_deadline_is_spent_never_unbounded(waiting, monkeypatch) -> None:
    waiting(1)
    monkeypatch.setenv(step.STEP_DEADLINE_ENV, "not-a-number")
    reported, _ = _run()
    assert reported["read"] == 0 and reported["stopped"] == step.DEADLINE


def test_a_dry_run_reads_nothing(waiting) -> None:
    versions = waiting(2)
    reported, code = _run("--dry-run")
    assert code == 0 and reported["dry_run"] is True and reported["read"] == 0
    assert reported["pending_before"] >= 2
    versions[0].refresh_from_db()
    assert versions[0].extraction_state == ExtractionState.PENDING


def test_an_unreadable_file_is_counted_not_the_steps_failure(
    normal_matter, capture_evidence
) -> None:
    capture_evidence(normal_matter, b"%PDF-1.4 this is not a real pdf", "katki.pdf", PDF)
    reported, code = _run()
    assert code == 0 and reported["status"] == "ok"
    assert reported["read"] == 1
    assert reported["done"] + reported["not_applicable"] + reported["failed_files"] == 1


def test_the_reader_unavailable_stops_the_step_as_failed(waiting, monkeypatch) -> None:
    waiting(1)

    def unavailable(claimed, **limits):
        return orchestrator.ExtractionReport(
            claimed.pk, orchestrator.PARSER_UNAVAILABLE, 0, 0, 0, 0.0
        )

    monkeypatch.setattr(orchestrator, "extract_document_version", unavailable)
    reported, code = _run()
    assert code == 1
    assert reported["status"] == "failed" and reported["stopped"] == step.PARSER
    assert reported["read"] == 0


def test_a_file_another_reader_holds_is_skipped_not_retried_forever(waiting, monkeypatch) -> None:
    """No deadline (a run by hand) and every claim refused: the run still ends."""
    waiting(2)
    monkeypatch.delenv("JURISTID_STEP_DEADLINE", raising=False)
    monkeypatch.setattr(orchestrator, "claim_version", lambda pk: None)
    reported, code = _run()
    assert code == 0
    assert (reported["stopped"], reported["read"], reported["skipped"]) == (step.EMPTY, 0, 2)
    assert reported["pending_left"] == 2


def test_a_claim_lost_mid_read_is_skipped_not_retried_forever(waiting, monkeypatch) -> None:
    waiting(2)
    monkeypatch.delenv("JURISTID_STEP_DEADLINE", raising=False)

    def lost(claimed, **limits):
        return orchestrator.ExtractionReport(claimed.pk, orchestrator.CLAIM_LOST, 0, 0, 0, 0.0)

    monkeypatch.setattr(orchestrator, "extract_document_version", lost)
    reported, code = _run()
    assert code == 0
    assert (reported["stopped"], reported["read"], reported["skipped"]) == (step.EMPTY, 0, 2)


def test_an_error_stops_the_step_as_failed_without_its_message(
    waiting, monkeypatch, caplog
) -> None:
    waiting(1)

    def broken(claimed):
        raise RuntimeError("salajane-failinimi.pdf")

    monkeypatch.setattr(orchestrator, "extract_document_version", broken)
    reported, code = _run()
    assert code == 1 and reported["stopped"] == step.ERROR
    assert "salajane" not in caplog.text and "salajane" not in json.dumps(reported)


# -- the verdict ------------------------------------------------------------------------


def _classify(reported: dict | None, rc: int = 0) -> nightly_outcome.StepOutcome:
    return nightly_outcome.classify("documents", since=SINCE, rc=rc, reported=reported)


def test_the_verdict_comes_from_the_commands_own_line() -> None:
    ok = {
        "status": "ok",
        "stopped": "empty",
        "read": 4,
        "done": 3,
        "failed_files": 1,
        "pending_left": 0,
    }
    assert _classify(ok).outcome == nightly_outcome.SUCCEEDED
    more = dict(ok, stopped="limit", pending_left=120)
    found = _classify(more)
    assert found.outcome == nightly_outcome.SUCCEEDED and "120" in found.reason
    none = {"status": "ok", "stopped": "empty", "read": 0, "pending_left": 0}
    assert _classify(none).outcome == nightly_outcome.SUCCEEDED_NO_NEW
    assert _classify({"status": "failed", "stopped": "parser_unavailable"}, rc=1).outcome == (
        nightly_outcome.FAILED
    )
    assert _classify(None, rc=1).outcome == nightly_outcome.FAILED
    assert _classify(ok, rc=1).outcome == nightly_outcome.FAILED


# -- the wiring -------------------------------------------------------------------------


def test_the_step_is_wired_like_the_other_in_container_steps() -> None:
    assert "documents" in nightly_outcome.STEPS and "documents" in nightly_outcome.NEW_STEPS
    assert nightly_schedule.EXECUTION_BUDGET["documents"] == dt.timedelta(minutes=30)
    budget = nightly_schedule.EXECUTION_BUDGET["documents"] + nightly_schedule.TERMINATION
    assert budget <= nightly_schedule.STEP_ALLOWANCE["documents"]
    assert nightly_schedule.FINISH_BY["documents"] <= nightly_schedule.CYCLE_COMPLETE_BY
    text = (Path(settings.BASE_DIR) / "scripts" / "deploy" / "juristid-nightly-cycle.sh").read_text(
        encoding="utf-8"
    )
    # The AI helpers follow the documents inside their lane (ADR 0255 amendment 15.12.2026).
    assert "(\n  run_step documents - || true\n  run_step ai-helpers - || true\n) &" in text
    assert "bounded documents nightly_read_documents --outcome-json" in text
    assert "documents) seconds=1800 ;;" in text
    line = next(x for x in text.splitlines() if x.startswith("BOUNDED_STEPS=("))
    assert "documents" in line.removeprefix("BOUNDED_STEPS=(").removesuffix(")").split()
