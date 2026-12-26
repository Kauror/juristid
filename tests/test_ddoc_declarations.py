"""A document type is refused in a DigiDoc container however the file is encoded."""

from __future__ import annotations

import pytest

from app.documents.extraction.base import SourceFile
from app.documents.extraction.ddoc import DDOC_MIME_TYPE, DdocParser
from app.documents.extraction.errors import ExtractionFailed


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_a_document_type_is_refused_in_any_encoding(encoding) -> None:
    text = (
        f'<?xml version="1.0" encoding="{encoding}"?><!DOCTYPE SignedDoc [<!ENTITY a "b">]>'
        "<SignedDoc>&a;</SignedDoc>"
    )
    with pytest.raises(ExtractionFailed) as refused:
        DdocParser().parse(
            SourceFile(content=text.encode(encoding), filename="a.ddoc", mime_type=DDOC_MIME_TYPE)
        )
    assert refused.value.code == "declaration"


def test_a_data_file_that_mentions_a_document_type_is_read() -> None:
    text = (
        '<SignedDoc><DataFile ContentType="EMBEDDED" Filename="a.txt">'
        "&lt;!DOCTYPE html&gt; <![CDATA[<!DOCTYPE html>]]></DataFile></SignedDoc>"
    )
    result = DdocParser().parse(
        SourceFile(content=text.encode(), filename="a.ddoc", mime_type=DDOC_MIME_TYPE)
    )
    assert result.attachments[0].content == b"<!DOCTYPE html> <!DOCTYPE html>"
