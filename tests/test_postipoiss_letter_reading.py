"""Reading the files of Postipoiss letters nobody has read yet (owner, 20.12.2026).

Synthetic letters only.
"""

from __future__ import annotations

import hashlib
import io

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from app.legacy_import.letter_paragraphs import letter_paragraphs
from app.legacy_import.letter_reading import letters_to_read, read_letters
from app.legacy_import.opinion_binary import OpinionArchiveBinary, OpinionArchiveText
from app.legacy_import.opinion_enums import ArchiveTextState
from app.legacy_import.opinion_search import rebuild_archive_index
from app.legacy_import.opinion_search_models import OpinionArchiveSearchDocument
from app.legacy_import.opinion_text import LETTER_READER_NAME, extract_all
from app.legacy_import.postipoiss_models import PostipoissLetter, PostipoissLetterFile

pytestmark = pytest.mark.django_db

UNTYPED = "application/octet-stream"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PARAGRAPHS = [
    "Näidisministeerium",
    "Teie 02.01.2031 nr 1-2/3",
    "Arvamuse esitamine näidisseaduse eelnõu kohta",
    "Lugupeetud minister",
    "Koda toetab eelnõu eesmärki, kuid teeb kaks ettepanekut.",
]


def _docx(paragraphs) -> bytes:
    import docx

    document = docx.Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _stored(settings, content: bytes, *, mime_type: str = DOCX) -> OpinionArchiveBinary:
    sha = hashlib.sha256(content).hexdigest()
    key = f"opinion-archive/{sha[:2]}/{sha[2:4]}/{sha}"
    path = settings.EVIDENCE_ROOT / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return OpinionArchiveBinary.objects.create(
        sha256=sha,
        size_bytes=len(content),
        mime_type=mime_type,
        storage_key=key,
        source_archive_sha256="p" * 64,
        materialized_at=timezone.now(),
    )


def _letter(binary, kirja_id="V2031-0005", filename="kiri.docx") -> PostipoissLetter:
    letter = PostipoissLetter.objects.create(
        kirja_id=kirja_id,
        year=2031,
        register_row=5,
        title="Arvamuse esitamine näidisseaduse eelnõu kohta",
        recipient="Näidisministeerium",
        body=" ".join(PARAGRAPHS),
        package_sha256="k" * 64,
    )
    PostipoissLetterFile.objects.create(letter=letter, binary=binary, filename=filename)
    return letter


def test_a_word_letter_is_read_into_paragraphs(settings):
    binary = _stored(settings, _docx(PARAGRAPHS))
    letter = _letter(binary)

    report = read_letters(write=True, pause=lambda _: None)

    assert (report.considered, report.read) == (1, 1)
    text = OpinionArchiveText.objects.get(binary=binary)
    assert text.state == ArchiveTextState.DONE
    assert text.parser == LETTER_READER_NAME
    assert letter_paragraphs(binary=binary, letters=[letter], text=text) == PARAGRAPHS


def test_the_read_text_reaches_the_archive_search(settings):
    binary = _stored(settings, _docx(PARAGRAPHS))
    _letter(binary)
    rebuild_archive_index(force=True)

    read_letters(write=True, pause=lambda _: None)

    row = OpinionArchiveSearchDocument.objects.get(binary=binary)
    assert row.has_body_text
    assert "Lugupeetud minister" in row.body_text


def test_a_dry_run_counts_and_reads_nothing(settings):
    _letter(_stored(settings, _docx(PARAGRAPHS)))

    report = read_letters(write=False)

    assert (report.waiting, report.considered) == (1, 0)
    assert not OpinionArchiveText.objects.exists()


def test_a_file_already_read_is_not_waiting(settings):
    binary = _stored(settings, _docx(PARAGRAPHS))
    _letter(binary)
    read_letters(write=True, pause=lambda _: None)

    assert not letters_to_read().exists()
    assert read_letters(write=True).considered == 0


def test_an_unreadable_format_writes_nothing(settings):
    binary = _stored(settings, b"not a known format", mime_type="application/octet-stream")
    _letter(binary, filename="kiri.p")

    report = read_letters(write=True, pause=lambda _: None)

    assert report.not_applicable == 1
    assert not OpinionArchiveText.objects.filter(binary=binary).exists()


def test_an_untyped_word_file_is_read_by_its_bytes(settings):
    binary = _stored(settings, _docx(PARAGRAPHS), mime_type=UNTYPED)
    letter = _letter(binary, filename="kiri")

    report = read_letters(write=True, pause=lambda _: None)

    assert report.read == 1
    text = OpinionArchiveText.objects.get(binary=binary)
    assert text.state == ArchiveTextState.DONE
    assert letter_paragraphs(binary=binary, letters=[letter], text=text) == PARAGRAPHS


def test_an_untyped_pdf_is_read_by_its_bytes(settings):
    from tests.synthetic_corpus import text_pdf

    binary = _stored(settings, text_pdf(["Lugupeetud minister"]), mime_type=UNTYPED)
    _letter(binary, filename="kiri")

    report = read_letters(write=True, pause=lambda _: None)

    assert report.read == 1
    text = OpinionArchiveText.objects.get(binary=binary)
    assert "Lugupeetud minister" in text.body


def test_an_untyped_zip_that_is_not_word_writes_nothing(settings):
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("muu.txt", "pole Word")
    binary = _stored(settings, buffer.getvalue(), mime_type=UNTYPED)
    _letter(binary, filename="kiri")

    report = read_letters(write=True, pause=lambda _: None)

    assert report.not_applicable == 1
    assert not OpinionArchiveText.objects.filter(binary=binary).exists()


def test_files_are_read_one_at_a_time_with_a_pause_between(settings):
    for number in (1, 2, 3):
        content = _docx([*PARAGRAPHS, f"Lõik {number}"])
        _letter(_stored(settings, content), kirja_id=f"V2031-000{number}")
    pauses = []

    report = read_letters(write=True, limit=2, pause_seconds=2.5, pause=pauses.append)

    assert report.considered == 2
    assert pauses == [2.5]
    assert letters_to_read().count() == 1


def test_the_archive_extractor_leaves_a_read_letter_alone(settings):
    binary = _stored(settings, _docx(PARAGRAPHS))
    _letter(binary)
    read_letters(write=True, pause=lambda _: None)

    settings.REAL_DATA_ALLOWED = True
    extract_all(force=True)

    text = OpinionArchiveText.objects.get(binary=binary)
    assert text.state == ArchiveTextState.DONE
    assert text.parser == LETTER_READER_NAME


def test_the_command_needs_the_real_data_gate_to_read(settings):
    settings.REAL_DATA_ALLOWED = False

    with pytest.raises(CommandError, match="REAL_DATA_ALLOWED"):
        call_command("postipoiss_import", "read-letters")


def test_the_command_dry_run_prints_the_count(settings, capsys):
    _letter(_stored(settings, _docx(PARAGRAPHS)))

    call_command("postipoiss_import", "read-letters", "--dry-run")

    out = capsys.readouterr().out
    assert "PROOVIJOOKS" in out
    assert "lugemata faile" in out
