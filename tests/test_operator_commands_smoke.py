"""Two operator commands, run as an operator runs them (code QA W4-06, 18.12.2026).

`check_era_contracts` and `check_ocr_runtime` run in CI as steps; neither had a
test of its own branches. Each test here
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
