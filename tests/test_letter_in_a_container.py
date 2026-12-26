"""The text of an old letter kept inside a signed container is the letter's own.

Invented letters only.
"""

from __future__ import annotations

import pytest

from app.documents.uploads import SIGNED_CONTAINER_MIME_TYPE
from app.legacy_import.letter_paragraphs import letter_paragraphs
from app.legacy_import.letter_reading import letters_to_read, read_letters
from app.legacy_import.opinion_binary import OpinionArchiveText
from app.legacy_import.opinion_enums import ArchiveTextState
from app.legacy_import.opinion_text import LETTER_READER_NAME, _record
from tests.synthetic_containers import signed_container
from tests.test_postipoiss_letter_reading import PARAGRAPHS, _docx, _letter, _stored

pytestmark = pytest.mark.django_db

LISTING = "Digiallkirjastatud ümbrik (allkirju ei kontrollita).\nFailid: kiri.docx"


def _read():
    return read_letters(write=True, pause=lambda _: None)


def _container(settings, *, inside: bytes | None = None, name: str = "kiri.docx"):
    content = signed_container(
        document=_docx(PARAGRAPHS) if inside is None else inside, document_name=name
    )
    return _stored(settings, content, mime_type=SIGNED_CONTAINER_MIME_TYPE)


@pytest.mark.parametrize("name", ["kiri.docx", "kiri"])
def test_the_letter_inside_is_read_and_not_the_list_of_files(settings, name):
    binary = _container(settings, name=name)
    letter = _letter(binary, filename="kiri.asice")

    assert _read().read == 1

    text = OpinionArchiveText.objects.get(binary=binary)
    assert letter_paragraphs(binary=binary, letters=[letter], text=text) == PARAGRAPHS


def test_a_container_with_nothing_readable_has_no_text(settings):
    binary = _container(settings, inside=b"\x00\x01", name="pilt.bin")
    _letter(binary, filename="kiri.asice")

    _read()

    text = OpinionArchiveText.objects.get(binary=binary)
    assert (text.state, text.body) == (ArchiveTextState.NO_TEXT_LAYER, "")


def _recorded(binary, state, body=""):
    _record(
        binary,
        state=state,
        body=body,
        parser=LETTER_READER_NAME,
        parser_version="1",
    )


def test_a_list_of_files_kept_as_the_text_is_read_again(settings):
    binary = _container(settings)
    _letter(binary, filename="kiri.asice")
    _recorded(binary, ArchiveTextState.DONE, LISTING)

    assert _read().read == 1

    text = OpinionArchiveText.objects.get(binary=binary)
    assert "Lugupeetud minister" in text.body
    assert not letters_to_read().exists()


def test_a_reading_that_failed_waits_again_behind_the_files_never_read(settings):
    failed = _stored(settings, _docx(PARAGRAPHS))
    _letter(failed)
    _recorded(failed, ArchiveTextState.FAILED)
    fresh = _stored(settings, _docx([*PARAGRAPHS, "Teine kiri."]))
    _letter(fresh, kirja_id="V2031-0006")

    assert list(letters_to_read()) == [fresh, failed]
    assert _read().read == 2
    assert OpinionArchiveText.objects.get(binary=failed).state == ArchiveTextState.DONE
