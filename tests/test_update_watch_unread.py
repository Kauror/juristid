"""What the update watch and the shard report could not look at is said, not passed over."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(settings.BASE_DIR)


def _load(path: str):
    name = Path(path).stem
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


uw = _load("tools/update_watch.py")
health = _load("scripts/ci/report_shard_health.py")


def test_a_package_the_auditor_skipped_is_an_error_of_the_run(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n', encoding="utf-8")
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    audit = tmp_path / "audit.json"
    audit.write_text(
        json.dumps(
            {
                "dependencies": [
                    {"name": "fine", "version": "1.0", "vulns": []},
                    {"name": "left-out", "skip_reason": "Dependency not found on PyPI:\n left-out"},
                ]
            }
        ),
        encoding="utf-8",
    )
    for check in ("check_packages", "check_images"):
        monkeypatch.setattr(uw, check, lambda *_args, **_options: None)
    findings = uw.collect(tmp_path, [audit], pypi_releases_of=lambda _name: [])
    assert findings.errors == [
        "pip-audit could not check left-out: Dependency not found on PyPI: left-out"
    ]


def test_an_image_a_workflow_runs_is_a_pin_like_the_others() -> None:
    pins = {pin.repository: pin for pin in uw.image_pins(ROOT)}
    where = {path.replace("\\", "/") for path in pins["aquasec/trivy"].where}
    assert where == {".github/workflows/ci.yml", ".github/workflows/release-image.yml"}


@pytest.mark.parametrize(
    "line",
    [
        "FROM {}",
        "    image: {}",
        '    image: "{}"',
        "          TRIVY_IMAGE: {}",
    ],
)
def test_every_way_a_pin_is_written_is_read(tmp_path: Path, line: str) -> None:
    pinned = "example/tool:1.2.3@sha256:" + "a" * 64
    (tmp_path / "Dockerfile").write_text(line.format(pinned) + "\n", encoding="utf-8")
    (pin,) = uw.image_pins(tmp_path)
    assert pin.reference == "example/tool:1.2.3"


def test_a_suite_that_could_not_be_collected_is_a_warning() -> None:
    (warning,) = health.report_suite("Browser suite", {}, 4, {})
    assert "Browser suite" in warning
    assert "could not be collected" in warning
