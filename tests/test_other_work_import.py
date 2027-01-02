"""Filling a «Muud tööd» page from a folder and a list, and taking it back (docs/adr/0290)."""

from __future__ import annotations

import csv
import datetime as dt
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import CommandError, call_command

from app.documents.models import Document, DocumentVersion
from app.matters.models import Matter
from app.other_work import services
from app.other_work.models import OtherWorkRow, OtherWorkYear

pytestmark = pytest.mark.django_db

TITLE = "Kuukivimi küsitlused"
LINES = (
    "aasta;kuupäev;tegevus;fail;link",
    "2025;03.11.2025;Tulemused saadetud;2025/kiri.pdf;",
    "2026;13.07.2026;Küsimustik tuli;2026/a.pdf;https://example.invalid/k",
    "2026;13.07.2026;Küsimustik tuli;2026/b.pdf;",
    "2026;;Ainult sõnad;;",
    ";;Juhend;juhend.pdf;",
)


@pytest.fixture
def folder(tmp_path, pdf_bytes) -> Path:
    for n, name in enumerate(("2025/kiri.pdf", "2026/a.pdf", "2026/b.pdf", "juhend.pdf")):
        path = tmp_path / "failid" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(pdf_bytes + b"\n%" + str(n).encode())
    return tmp_path / "failid"


@pytest.fixture
def run(folder, tmp_path, specialist) -> Any:
    def command(*flags: str, lines: tuple[str, ...] = LINES, batch: str = "proov-1") -> str:
        listing = tmp_path / "nimekiri.csv"
        listing.write_text("\n".join(lines), encoding="utf-8-sig")
        out = StringIO()
        where = ["--report", str(tmp_path / "aruanne.csv"), "--batch", batch]
        if "--undo" not in flags:
            where += ["--list", str(listing), "--title", TITLE, "--owner", specialist.email]
            where.insert(0, str(folder))
        call_command("other_work_import", *where, *flags, stdout=out)
        return out.getvalue()

    specialist.email = "jurist@example.invalid"
    specialist.save()
    return command


def report(tmp_path: Path) -> list[dict[str, str]]:
    with (tmp_path / "aruanne.csv").open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def test_a_dry_run_says_everything_and_writes_nothing(run, tmp_path):
    said = run()
    assert "Rows: 4. Files: 4. Wrong lines: 0." in said and "nothing was written" in said
    assert [line["tulemus"] for line in report(tmp_path)] == ["OK"] * 5
    assert not Matter.with_other_work.exists()


def test_applied_every_file_is_on_its_row_in_its_year(run, specialist):
    run("--apply")
    work = Matter.with_other_work.other_work().get()
    assert (work.title, work.owner) == (TITLE, specialist)
    rows = {row.text: row for row in work.other_work_rows.all()}
    assert sorted(rows["Küsimustik tuli"].files.values_list("document__title", flat=True)) == [
        "a.pdf",
        "b.pdf",
    ]
    assert rows["Küsimustik tuli"].url == "https://example.invalid/k"
    assert rows["Tulemused saadetud"].year.label == "2025"
    assert rows["Juhend"].year is None
    version = DocumentVersion.objects.get(document__title="kiri.pdf")
    assert version.acquired_at.date() == dt.date(2025, 11, 3)
    # Nothing of it is a Teema.
    assert not Matter.objects.exists()
    with pytest.raises(CommandError, match="already on a page"):
        run("--apply")


@pytest.mark.parametrize(
    ("line", "why"),
    [
        ("2026;99.99.2026;x;;", "not a date"),
        ("2026;;x;puudub.pdf;", "no such file"),
        ("2026;;x;../nimekiri.csv;", "no such file"),
        ("2026;;;;", "an empty line"),
        ("2026;;x;;javascript:alert(1)", ""),
    ],
)
def test_one_wrong_line_stops_all_of_it(run, tmp_path, line, why):
    assert "Wrong lines: 1" in run(lines=(*LINES, line))
    last = report(tmp_path)[-1]
    assert last["tulemus"] == "VIGA" and why in last["märkus"]
    with pytest.raises(CommandError, match="nothing was written"):
        run("--apply", lines=(*LINES, line))
    assert not Matter.with_other_work.exists()


def test_it_names_the_files_no_line_has(run, folder):
    (folder / "ununenud.pdf").write_bytes(b"%PDF-1.4")
    assert "not in the list: ununenud.pdf" in run()


def test_a_file_a_teema_already_has_is_imported_all_the_same(
    run, folder, capture_evidence, tmp_path
):
    from tests import factories

    teema = factories.MatterFactory()
    capture_evidence(teema, (folder / "2026/a.pdf").read_bytes(), "teema.pdf", "application/pdf")
    run("--apply")
    held = DocumentVersion.objects.get(document__matter=teema)
    ours = DocumentVersion.objects.get(document__title="a.pdf")
    assert ours.sha256 == held.sha256
    assert {line["tulemus"] for line in report(tmp_path)} == {"OK"}
    # And taking it back leaves the Teema's own.
    run("--undo", "--apply")
    assert Document.objects.filter(matter=teema, removed_at__isnull=True).exists()


def test_undo_takes_back_what_nobody_has_touched(run, tmp_path, specialist):
    run("--apply")
    work = Matter.with_other_work.other_work().get()
    touched = work.other_work_rows.get(text="Tulemused saadetud")
    services.edit_row(
        row=touched,
        year=touched.year,
        happened_on=touched.happened_on,
        text="Inimese sõnad",
        url="",
        actor=specialist,
    )
    own = services.add_row(
        work=work, year=None, happened_on=None, text="Inimese rida", actor=specialist
    )

    assert "Rows off the page: 3, with 3 files. Kept: 1." in run("--undo")
    assert OtherWorkRow.objects.count() == 5
    run("--undo", "--apply")
    assert set(OtherWorkRow.objects.all()) == {touched, own}
    assert [year.label for year in OtherWorkYear.objects.all()] == ["2025"]
    assert list(
        Document.objects.filter(removed_at__isnull=True).values_list("title", flat=True)
    ) == ["kiri.pdf"]
    assert {line["tulemus"] for line in report(tmp_path)} == {"EEMALDATUD", "JÄI ALLES"}


def test_after_an_undo_the_batch_may_be_written_again(run):
    run("--apply")
    run("--undo", "--apply")
    assert not OtherWorkRow.objects.exists() and not OtherWorkYear.objects.exists()
    run("--apply")
    assert Matter.with_other_work.other_work().count() == 1
    assert OtherWorkRow.objects.count() == 4
