"""`Teema käik` file rows (owner 18.12.2026, docs/adr/0074 amendment of that date).

* a closed row that filed documents names its first file after the verb, with
  «+ N muud» for the rest, escaped like any other name;
* an open row's files carry type and size, and an ⓘ to the document's page;
* every row that is not an entry carries «Kopeeri link» on its line, whichever
  of the three line shapes it is drawn in.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from app.audit.operations import separate_operation
from app.matters.timeline import ChronologyFile
from app.workflow.services import add_planned_action
from tests import test_teema_kaik_accordion as accordion
from tests.test_teema_kaik_accordion import _items, _rows_in, _teema

kaik_file = accordion.kaik_file

pytestmark = pytest.mark.django_db


def _filed(matter, capture_evidence, *names: str) -> None:
    """Files added in one act: one «lisas N dokumenti» row, every file under it."""
    with separate_operation(uuid.uuid4()):
        for name in names:
            capture_evidence(
                matter,
                b"%PDF-1.4 " + name.encode(),
                name,
                "application/pdf",
                role="EMAIL_ATTACHMENT",
            )


def _row_with(html: str, words: str):
    (row,) = [row for row in _rows_in(html) if words in row.text()]
    return row


def test_a_closed_row_names_its_first_file_and_counts_the_rest(
    signed_in, kaik_file, capture_evidence
):
    _filed(kaik_file, capture_evidence, "kaaskiri.pdf", "lisa-1.pdf", "lisa-2.pdf")

    row = _row_with(signed_in.get(_teema(kaik_file)).content.decode(), "kaaskiri.pdf")

    first, more = row.find("uxtl__filegist")
    assert first.text() == "kaaskiri.pdf"
    assert first.attrs["title"] == "kaaskiri.pdf"
    assert more.text() == "+ 2 muud"
    # On the line itself, which is what a closed row shows.
    (line,) = [node for node in row.find("uxtl__meta") if node.tag == "p"]
    assert first in list(line.walk())


def test_a_row_with_one_file_has_no_count(signed_in, kaik_file, capture_evidence):
    _filed(kaik_file, capture_evidence, "ainus.pdf")

    row = _row_with(signed_in.get(_teema(kaik_file)).content.decode(), "ainus.pdf")

    (gist,) = row.find("uxtl__filegist")
    assert gist.text() == "ainus.pdf"


def test_a_file_name_on_the_line_is_escaped(signed_in, kaik_file, capture_evidence):
    _filed(kaik_file, capture_evidence, "R&D <b>eelnou</b>.pdf")

    html = signed_in.get(_teema(kaik_file)).content.decode()

    assert "<b>eelnou</b>" not in html
    row = _row_with(html, "R&D")
    (gist,) = row.find("uxtl__filegist")
    assert "<b>eelnou</b>" in gist.text()  # read back as text, not as markup


def test_an_open_file_shows_type_size_and_its_data_page(signed_in, kaik_file):
    from app.documents.models import DocumentVersion

    version = DocumentVersion.objects.get(
        document__matter=kaik_file, original_filename="kohtumise-protokoll.pdf"
    )

    row = _row_with(signed_in.get(_teema(kaik_file)).content.decode(), "Rääkisin MKM-iga")

    (line,) = row.find("uxtl__fileline")
    (detail,) = line.find("uxtl__filedetail")
    assert detail.text().startswith("· PDF · ")
    (info,) = line.find("uxtl__fileinfo")
    names = {"pk": version.document_id}
    assert (
        info.attrs["href"] == f"{reverse('documents:document_detail', kwargs=names)}?paneel=andmed"
    )
    panel = reverse("documents:document_panel", kwargs=names)
    assert info.attrs["data-docpanel"].startswith(panel)
    assert info.text() == "Dokumendi andmed"
    assert info.attrs["title"] == "Dokumendi andmed"


def test_two_files_of_one_name_and_size_keep_their_ordinal():
    one = ChronologyFile(label="lisa.pdf", url="/a", detail="1.", facts="PDF · 33 B")
    two = ChronologyFile(label="lisa.pdf", url="/b", detail="2.", facts="PDF · 33 B")
    sized = ChronologyFile(label="lisa.pdf", url="/c", detail="33 B", facts="PDF · 33 B")
    bare = ChronologyFile(label="lisa", url="/d", detail="2.")

    assert one.shown_detail == "PDF · 33 B · 1."
    assert two.shown_detail == "PDF · 33 B · 2."
    assert sized.shown_detail == "PDF · 33 B"
    assert bare.shown_detail == "2."


def test_every_non_entry_row_carries_its_copy_link_on_its_line(signed_in, kaik_file, specialist):
    """All three line shapes: a completion, a step-only row and the general one."""
    add_planned_action(
        matter=kaik_file,
        text="Koosta vastus ministeeriumile",
        target_date=timezone.localdate() + timedelta(days=5),
        actor=specialist,
    )

    html = signed_in.get(_teema(kaik_file)).content.decode()
    rows = _rows_in(html)
    items = _items(kaik_file, specialist)
    assert len(rows) == len(items)
    assert any(item.step_only for item in items)

    checked = []
    for row, item in zip(rows, items, strict=True):
        copies = row.find("uxtl__icon--copy")
        assert len(copies) == 1, item.row_key
        print(
            "ROW",
            item.is_entry,
            item.is_milestone,
            item.step_only,
            bool(item.files),
            item.summary_sentence,
        )
        if item.is_entry or item.is_milestone:
            continue
        (head,) = row.find("uxtl__head--line")
        assert copies[0] in list(head.walk())
        checked.append(item)
    assert any(item.step_only for item in checked)
