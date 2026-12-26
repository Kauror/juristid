"""DigiDoc containers (`.ddoc`): the files inside, not the signature.

`.ddoc` is the XML format Estonian signatures used before ASiC-E (`.bdoc`,
`.asice`). Each signed file sits inside the XML as a `<DataFile>`, almost always
as base64 (`ContentType="EMBEDDED_BASE64"`). 162 of the Chamber's sent opinions
from 2011–2015 are stored as `.ddoc` and nobody could search their text
(data audit 21.12.2026, KO: «Open and read these»).

This parser does for a `.ddoc` what `asic.py` does for a ZIP: it returns each
data file as a `ParsedAttachment`, so the orchestrator files it as a Document
under the container's exact version and reads it like any upload. The container
stays the evidence. Its own text names the files and the signers (given name and
surname from the signing certificate, never the personal identification code),
and says that nothing is verified.

Bounded: a document type declaration is refused before parsing (no entities, no
expansion), the size of the container, the number of data files and the total
decoded size are checked against the same limits as a ZIP.
"""

from __future__ import annotations

import base64
import binascii
import posixpath
from xml.etree import ElementTree
from xml.parsers import expat

from app.documents.enums import LocatorKind
from app.documents.extraction.asic import _signers
from app.documents.extraction.base import (
    DerivativePayload,
    Fragment,
    ParsedAttachment,
    ParseResult,
    SourceFile,
    normalise,
    registry,
)
from app.documents.extraction.email_common import split_attachments
from app.documents.extraction.errors import ExtractionFailed
from app.documents.extraction.limits import current_limits

DDOC_MIME_TYPE = "application/x-ddoc"


class _RootReached(Exception):
    """The document's own element has begun: a declaration can no longer come."""


def _has_declaration(content: bytes) -> bool:
    """Whether the XML declares a document type, asked of the XML parser itself.

    A declaration is what entity expansion needs, and a DigiDoc file never has
    one. The parser reads it in whatever encoding the file is written in. Only
    the part before the first element is read.
    """
    found: list[str] = []

    def declared(name: str, *_: object) -> None:
        found.append(name)
        raise _RootReached

    def started(*_: object) -> None:
        raise _RootReached

    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = declared
    parser.StartElementHandler = started
    try:
        parser.Parse(content, True)
    except (_RootReached, expat.ExpatError):
        # Broken XML is refused as such by the caller's own parse.
        pass
    return bool(found)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


class DdocParser:
    name = "ddoc"
    version = "1"
    mime_types = frozenset({DDOC_MIME_TYPE})

    def parse(self, source: SourceFile) -> ParseResult:
        limits = current_limits()
        content = source.content
        if len(content) > limits.max_uncompressed_bytes:
            raise ExtractionFailed("too_large", "DigiDoc-ümbrik on lugemiseks liiga suur.")
        if _has_declaration(content):
            raise ExtractionFailed("declaration", "DigiDoc-ümbrikus on DOCTYPE; ei loeta.")
        try:
            root = ElementTree.fromstring(content)  # noqa: S314 - DTDs refused above; size bounded
        except ElementTree.ParseError as error:
            raise ExtractionFailed(
                "invalid_container", "DigiDoc-ümbrik ei ole terve XML."
            ) from error
        if _local(root.tag) != "SignedDoc":
            raise ExtractionFailed("not_ddoc", "Fail ei ole DigiDoc-ümbrik (SignedDoc puudub).")

        data_files = [element for element in root if _local(element.tag) == "DataFile"]
        if len(data_files) > limits.max_archive_members:
            raise ExtractionFailed("too_many_members", "DigiDoc-ümbrikus on liiga palju faile.")
        parts: list[ParsedAttachment] = []
        total = 0
        for element in data_files:
            body = _content(element)
            if not body:
                continue
            total += len(body)
            if total > limits.max_uncompressed_bytes:
                raise ExtractionFailed("too_large", "DigiDoc-ümbriku failid on liiga suured.")
            name = posixpath.basename((element.get("Filename") or "").replace("\\", "/"))
            parts.append(
                ParsedAttachment(
                    content=body,
                    filename=normalise(name or "fail"),
                    mime_type="application/octet-stream",
                )
            )
        signatures = [element for element in root if _local(element.tag) == "Signature"]
        signers: list[tuple[str, str]] = []
        for element in signatures:
            signers.extend(_signers(ElementTree.tostring(element)))

        attachments, notes = split_attachments(parts, limits.max_email_attachments)
        names = [part.filename for part in attachments]
        lines = ["Digiallkirjastatud ümbrik (DigiDoc, allkirju ei kontrollita)."]
        if names:
            lines.append("Failid ümbrikus: " + "; ".join(names) + ".")
        else:
            lines.append("Ümbrikus ei ole andmefaile.")
        for signer, signed_at in signers:
            lines.append(f"Allkiri: {signer}" + (f", {signed_at}" if signed_at else "") + ".")
        derivative = DerivativePayload(
            fragments=(
                Fragment(
                    text=normalise("\n".join(lines)),
                    locator_kind=LocatorKind.NONE,
                    locator_label="Ümbriku sisu",
                ),
            ),
            metadata={
                "container": "DDOC",
                "format": root.get("format", ""),
                "data_files": len(names),
                "signatures": len(signatures),
                "signers_named": len(signers),
                "verified": False,
            },
        )
        note = f"Ümbrikus {len(names)} faili; allkirju {len(signatures)} (ei kontrollita)."
        if notes:
            note = " ".join([note, *notes])
        return ParseResult(derivatives=(derivative,), attachments=tuple(attachments), note=note)


def _content(element: ElementTree.Element) -> bytes:
    kind = (element.get("ContentType") or "").upper()
    if kind == "EMBEDDED_BASE64":
        try:
            return base64.b64decode("".join((element.text or "").split()), validate=True)
        except (binascii.Error, ValueError) as error:
            raise ExtractionFailed(
                "unreadable_member", "DigiDoc-ümbriku faili ei õnnestunud lahti kodeerida."
            ) from error
    if kind == "EMBEDDED":
        # Inline XML or text: the element's own content, as written.
        inner = (element.text or "") + "".join(
            ElementTree.tostring(child, encoding="unicode") for child in element
        )
        return inner.encode("utf-8")
    # DETATCHED (sic, the format's spelling): the file was never in the container.
    return b""


registry.register(DdocParser())
