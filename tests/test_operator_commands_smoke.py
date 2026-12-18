"""Three operator commands, run as an operator runs them (code QA W4-06, 18.12.2026).

`check_era_contracts` and `check_ocr_runtime` run in CI as steps, and
`fix_koda_style` is the documented repair for rows saved before the house style
(docs/koda-house-style.md); none had a test of its own branches. Each test here
calls the command through `call_command` and holds the branch an operator relies
on: the refusal that must be loud, and the run that must do what it says.
"""

from __future__ import annotations

import io

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from app.documents.extraction import ocr
from app.legacy_import.management.commands import check_era_contracts
from app.matters.services import create_matter
from app.register_watch.house_style import fix
from app.register_watch.models import TargetOrigin, WatchFinding, WatchSource, WatchTarget

# --- check_era_contracts -------------------------------------------------------


def test_check_era_contracts_check_passes_on_the_committed_overview() -> None:
    out = io.StringIO()
    call_command("check_era_contracts", "--check", stdout=out)


def test_check_era_contracts_check_fails_when_the_overview_is_stale(monkeypatch) -> None:
    real = check_era_contracts.render_overview
    monkeypatch.setattr(
        check_era_contracts, "render_overview", lambda contracts: real(contracts) + "\nmuudetud\n"
    )
    with pytest.raises(CommandError):
        call_command("check_era_contracts", "--check", stdout=io.StringIO())


# --- check_ocr_runtime ---------------------------------------------------------


def test_check_ocr_runtime_switched_off_warns_and_refuses_when_required(settings) -> None:
    settings.EXTRACTION_OCR_ENABLED = False
    out = io.StringIO()
    call_command("check_ocr_runtime", stdout=out)
    assert "EXTRACTION_OCR_ENABLED=0" in out.getvalue()
    with pytest.raises(CommandError, match="switched off"):
        call_command("check_ocr_runtime", "--required", stdout=io.StringIO())


def test_check_ocr_runtime_fails_without_the_engine(settings, monkeypatch) -> None:
    settings.EXTRACTION_OCR_ENABLED = True

    def unavailable() -> str:
        raise ocr.OcrUnavailable("tesseract not found")

    monkeypatch.setattr(ocr, "ocr_engine_version", unavailable)
    with pytest.raises(CommandError, match="engine is not usable"):
        call_command("check_ocr_runtime", stdout=io.StringIO())


def test_check_ocr_runtime_fails_on_a_missing_language(settings, monkeypatch) -> None:
    settings.EXTRACTION_OCR_ENABLED = True
    monkeypatch.setattr(ocr, "ocr_engine_version", lambda: "tesseract 5.5.0")
    monkeypatch.setattr(ocr, "missing_languages", lambda: ["est"])
    with pytest.raises(CommandError, match="missing language data for est"):
        call_command("check_ocr_runtime", stdout=io.StringIO())


def test_check_ocr_runtime_names_the_engine_and_its_languages(settings, monkeypatch) -> None:
    settings.EXTRACTION_OCR_ENABLED = True
    monkeypatch.setattr(ocr, "ocr_engine_version", lambda: "tesseract 5.5.0")
    monkeypatch.setattr(ocr, "missing_languages", lambda: [])
    monkeypatch.setattr(ocr, "configured_languages", lambda: ["est", "eng"])
    out = io.StringIO()
    call_command("check_ocr_runtime", "--required", stdout=out)
    assert "tesseract 5.5.0, languages est+eng" in out.getvalue()


# --- fix_koda_style ------------------------------------------------------------


@pytest.mark.django_db
def test_fix_koda_style_dry_run_changes_nothing_and_a_run_saves_the_fix(specialist) -> None:
    matter = create_matter(owner=specialist, actor=specialist, title="Kojastiil")
    target = WatchTarget.objects.create(
        matter=matter, source=WatchSource.ADR_JDM, identifier="kojastiil", origin=TargetOrigin.TITLE
    )
    before = "Ministeerium küsis Kaubandus- ja Tööstuskoja arvamust."
    after = fix(before)
    assert after != before  # the world gives the command something to do
    finding = WatchFinding.objects.create(
        target=target, matter=matter, external_id="1", title="Eelnõu", ai_note=before
    )
    clean = WatchFinding.objects.create(
        target=target, matter=matter, external_id="2", title="Eelnõu", ai_note=after
    )

    out = io.StringIO()
    call_command("fix_koda_style", "--dry-run", stdout=out)
    assert "DRY-RUN changed=1" in out.getvalue()
    finding.refresh_from_db()
    assert finding.ai_note == before

    out = io.StringIO()
    call_command("fix_koda_style", stdout=out)
    assert "DONE changed=1" in out.getvalue()
    finding.refresh_from_db()
    clean.refresh_from_db()
    assert finding.ai_note == after
    assert clean.ai_note == after
