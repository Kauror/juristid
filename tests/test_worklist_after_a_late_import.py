"""A Lovable change made between reading OneNote and importing it is still on the worklist."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.utils import timezone

from app.legacy_import import onenote_capture as oc
from app.legacy_import import onenote_coverage as cov
from app.legacy_import.models import ImportBatch
from tests.test_ls_d_onenote_coverage import G_A, _decision, enabled, world  # noqa: F401
from tests.test_onenote_capture_changes import FIRST, T3, build, f, run

pytestmark = pytest.mark.django_db


def _read(root, moment):
    """The capture as the desktop writes it when it began to read at ``moment``."""
    from tests.test_onenote_capture_import import reseal

    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    for page in manifest["pages"]:
        page["navigate_start"] = moment if isinstance(moment, str) else moment.isoformat()
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    seal = json.loads((root / "SEAL.json").read_text(encoding="utf-8"))
    reseal(root)
    renewed = json.loads((root / "SEAL.json").read_text(encoding="utf-8"))
    (root / "SEAL.json").write_text(json.dumps({**seal, **renewed}), encoding="utf-8")
    return root


def _second(world):  # noqa: F811
    return build(
        world["tmp"] / "hiljem",
        "cap-hiljem",
        [
            {
                "tag": "001",
                "guid": G_A,
                "matters": [world["a"]],
                "files": [*FIRST, f("{B9}", "uus.pdf", T3)],
            }
        ],
        link_pages=False,
    )


def _listed():
    return {item.page_guid for item in cov.worklist()}


def test_a_change_between_the_reading_and_the_import_is_listed(world):  # noqa: F811
    now = timezone.now()
    root = _read(_second(world), now - timedelta(hours=5))
    _decision(world["a"], "next_action_text", "enne", at=now - timedelta(hours=6))
    run(root)
    assert G_A not in _listed()  # changed before the page was read

    _decision(world["a"], "next_action_text", "vahepeal", at=now - timedelta(hours=2))

    assert G_A in _listed()


def test_a_capture_that_does_not_say_when_counts_from_its_import(world):  # noqa: F811
    root = _read(_second(world), "teadmata")
    assert oc.load_capture(root).read_from is None
    _decision(world["a"], "next_action_text", "vahepeal", at=timezone.now() - timedelta(hours=2))
    run(root)
    batch = ImportBatch.objects.order_by("-started_at").first()
    assert cov._default_since() == batch.started_at
    assert G_A not in _listed()
