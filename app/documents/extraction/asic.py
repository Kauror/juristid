"""Signed ASiC-E containers (`.asice`, `.bdoc`): the files inside, not the signature.

KO 9.12.2026: «signed packages should be emptied, meaning the files from them
should be searchable and attached to the package». Until now a container was
NOT_APPLICABLE — kept, downloadable, and opaque: 362 of them on production, most
of them signed letters whose text nobody could find.

What this parser does is the `.msg` parser's job, for a ZIP: it returns each
data file as a `ParsedAttachment`, and the orchestrator stores each one as a
Document linked to the container's exact version (`register_email_attachments`,
the same row, the same provenance, the same reprocessing guard). Each inner file
is then read like any upload — a PDF by the PDF parser, a DOCX by the Office one
— so its text becomes searchable under its own Document.

Its own text derivative is short and true: which files the container holds, and
who signed it and when, as the signature files declare it. **Nothing is
verified.** A container's signatures are not checked here, and the derivative
says so; «signed by» means «carries a signature naming», which is what a reader
of the list needs to find the letter, not a validity statement. The signer's
personal identification code is never read into text: only the given name and
surname of the certificate's subject (or the organisation, for an e-seal).

Bounded like every ZIP this code opens: `guard_office_container` checks the
directory, the member count, the total inflated size and every member's ratio
before anything is inflated. Nothing is written to disk.
"""

from __future__ import annotations

import base64
import io
import posixpath
import re
import zipfile

from app.documents.enums import LocatorKind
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
from app.documents.extraction.limits import current_limits, guard_office_container

#: `app.documents.uploads.SIGNED_CONTAINER_MIME_TYPE`, spelled out: the parser runs in the
#: isolated child, which must not import the upload path (and the model layer behind it).
SIGNED_CONTAINER_MIME_TYPE = "application/vnd.etsi.asic-e+zip"
#: The ASiC-E `mimetype` entry: the container's own declaration of what it is.
ASIC_E_DECLARATION = b"application/vnd.etsi.asic-e+zip"

#: One unambiguous, bounded run up to the next tag; whitespace is stripped before decoding
#: (`_subject_name`). The earlier lazy pattern with `\s` on both sides of the group
#: backtracked catastrophically on an unclosed tag: 87 s for a 4 KB file (W4-01).
CERTIFICATE = re.compile(rb"<(?:\w+:)?X509Certificate>([^<]{1,65536})</")
SIGNING_TIME = re.compile(rb"<(?:\w+:)?SigningTime>\s*([0-9T:\-+.Z]+)\s*</")


class AsicParser:
    name = "asic"
    version = "1"
    mime_types = frozenset({SIGNED_CONTAINER_MIME_TYPE})

    def parse(self, source: SourceFile) -> ParseResult:
        limits = current_limits()
        handle = io.BytesIO(source.content)
        infos = guard_office_container(handle, limits)
        try:
            with zipfile.ZipFile(handle) as archive:
                declared = _read(archive, "mimetype").strip() if _has(infos, "mimetype") else b""
                if declared and declared != ASIC_E_DECLARATION:
                    raise ExtractionFailed(
                        "not_asic_e", "Ümbrik ei ole ASiC-E (mimetype ei vasta)."
                    )
                data_files = [
                    info
                    for info in infos
                    if not info.is_dir()
                    and info.filename != "mimetype"
                    and not info.filename.upper().startswith("META-INF/")
                ]
                signature_files = [
                    info
                    for info in infos
                    if info.filename.upper().startswith("META-INF/")
                    and "signature" in info.filename.lower()
                    and info.filename.lower().endswith(".xml")
                ]
                parts = []
                for info in data_files:
                    # By ZipInfo, not by name: two members of one name are two files (W4-05).
                    content = _read(archive, info)
                    if not content:
                        continue
                    name = posixpath.basename(info.filename) or info.filename
                    parts.append(
                        ParsedAttachment(
                            content=content,
                            filename=normalise(name),
                            mime_type="application/octet-stream",
                        )
                    )
                signers = []
                for info in signature_files:
                    signers.extend(_signers(_read(archive, info)))
        except zipfile.BadZipFile as error:
            raise ExtractionFailed("invalid_container", "Ümbrik ei ole terve ZIP-fail.") from error

        attachments, notes = split_attachments(parts, limits.max_email_attachments)
        names = [part.filename for part in attachments]
        lines = ["Digiallkirjastatud ümbrik (allkirju ei kontrollita)."]
        if names:
            lines.append("Failid ümbrikus: " + "; ".join(names) + ".")
        else:
            lines.append("Ümbrikus ei ole andmefaile.")
        for signer, signed_at in signers:
            lines.append(f"Allkiri: {signer}" + (f", {signed_at}" if signed_at else "") + ".")
        text = normalise("\n".join(lines))
        derivative = DerivativePayload(
            fragments=(
                Fragment(text=text, locator_kind=LocatorKind.NONE, locator_label="Ümbriku sisu"),
            ),
            metadata={
                "container": "ASiC-E",
                "data_files": len(names),
                "signatures": len(signature_files),
                "signers_named": len(signers),
                "verified": False,
            },
        )
        note = f"Ümbrikus {len(names)} faili; allkirju {len(signature_files)} (ei kontrollita)."
        if notes:
            note = " ".join([note, *notes])
        return ParseResult(derivatives=(derivative,), attachments=tuple(attachments), note=note)


def _has(infos: list[zipfile.ZipInfo], name: str) -> bool:
    return any(info.filename == name for info in infos)


def _read(archive: zipfile.ZipFile, name: str | zipfile.ZipInfo) -> bytes:
    try:
        return archive.read(name)
    except (KeyError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as error:
        # An encrypted or oddly compressed member: the container stays evidence,
        # the parse says why it stopped.
        raise ExtractionFailed(
            "unreadable_member", "Ümbriku faili ei õnnestunud lahti pakkida."
        ) from error


def _signers(xml: bytes) -> list[tuple[str, str]]:
    """(name, signing time) per signature in one XAdES file — names only, never an ID code."""
    certificates = [match.group(1) for match in CERTIFICATE.finditer(xml)]
    times = [match.group(1).decode("ascii", "replace") for match in SIGNING_TIME.finditer(xml)]
    found: list[tuple[str, str]] = []
    # The signing certificate is the first one in a XAdES signature; the rest
    # (if any) are the chain or revocation data and name issuers, not signers.
    if certificates:
        name = _subject_name(certificates[0])
        if name:
            found.append((name, times[0][:10] if times else ""))
    return found


def _subject_name(encoded: bytes) -> str:
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID
    except ImportError:  # pragma: no cover - the runtime image carries it
        return ""
    try:
        certificate = x509.load_der_x509_certificate(base64.b64decode(b"".join(encoded.split())))
    except Exception:
        return ""
    subject = certificate.subject

    def first(oid: object) -> str:
        values = subject.get_attributes_for_oid(oid)  # type: ignore[arg-type]
        return str(values[0].value).strip() if values else ""

    given, surname = first(NameOID.GIVEN_NAME), first(NameOID.SURNAME)
    if given or surname:
        return normalise(" ".join(part.title() for part in (given, surname) if part))
    organisation = first(NameOID.ORGANIZATION_NAME)
    return normalise(organisation)


registry.register(AsicParser())
