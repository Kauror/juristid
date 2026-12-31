"""The archive-Teema import and the page-text import together, in the order they run live
(docs/adr/0205, 0285), and taken back in reverse. Every title, page and text is invented."""

from __future__ import annotations

import json

import pytest

from app.legacy_import import onenote_archive_teemad as archive
from app.legacy_import.source_pages import MatterSourcePage
from app.matters.models import Matter
from tests.test_onenote_archive_teemad import Run, document
from tests.test_onenote_page_texts import (
    _guid,
    archive_entry,
    build_package,
    page,
    run_import,
    run_undo,
)

pytestmark = pytest.mark.django_db


def test_archive_teemad_then_their_texts_and_back(tmp_path, settings, onenote_backup_set):
    settings.ONENOTE_CAPTURE_IMPORT_ENABLED = True
    settings.REAL_DATA_ALLOWED = True
    run = Run(tmp_path, onenote_backup_set)
    run.listed = run.write(
        document(
            {"title": "Näidisleht üks", "pages": [_guid(1)]},
            {"title": "Näidisleht kaks ja kolm", "pages": [_guid(2), _guid(3)]},
        )
    )
    assert run.create().state == "CREATED"
    made = json.loads(run.journal.read_text(encoding="utf-8"))["teemad"]
    pages = [
        page(n, [archive_entry(Matter.objects.get(pk=matter_id))])
        for n, matter_id in enumerate((o["matter_id"] for o in made for _ in o["pages"]), start=1)
    ]
    assert [raw["page_guid"].upper() for raw in pages] == [_guid(n).upper() for n in (1, 2, 3)]

    report = run_import(build_package(tmp_path / "pkg", pages), pages=3, links=3)

    assert MatterSourcePage.objects.count() == 3
    assert Matter.objects.onenote_archive().count() == 2
    run_undo(report["batch_id"], pages=3, links=3)
    assert not MatterSourcePage.objects.exists()
    assert run.undo(expect_count=2).state == "UNDONE"
    assert not Matter.objects.exists()
    assert archive.create(run.listed).state == "WOULD_CREATE"
