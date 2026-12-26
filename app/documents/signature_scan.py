"""Finding the signature pictures already stored as Documents (KO 9.12.2026).

The parser now leaves a message's own pictures out (`signature_images`); this
finds the ones an earlier parse turned into Documents, for
`remove_signature_images`. It reads the parent message again only to see whether
its body draws the image by Content-ID; nothing here writes.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from django.db.models import Q

from app.documents.derivatives import EmailAttachmentLink
from app.documents.enums import DocumentRole
from app.documents.models import Document, DocumentVersion
from app.documents.signature_images import (
    is_image,
    is_repeated_signature_image,
    is_signature_image,
    referenced_by_body,
)

logger = logging.getLogger(__name__)

MSG_MIME_TYPES = frozenset({"application/vnd.ms-outlook"})
EML_MIME_TYPES = frozenset({"message/rfc822"})


@dataclass(frozen=True)
class SignatureImage:
    document: Document
    version: DocumentVersion
    matter_reference: str
    matter_open: bool
    drawn_by_body: bool


def parent_html(version: DocumentVersion) -> str:
    """The `cid:` references in the HTML body of the message stored as ``version``.

    All that `signature_images` asks of a body; "" when there is none or the message
    cannot be read. The message is opened where every outside file is
    (`extraction.isolation`), never in this process. `ParserUnavailable` is raised:
    no answer about the message is not the answer that it draws nothing.
    """
    from app.documents.extraction import parsers  # noqa: F401  (registers every parser)
    from app.documents.extraction.base import SourceFile, registry
    from app.documents.extraction.email_pictures import BODY_PICTURES_MIME_TYPE
    from app.documents.extraction.isolation import ParserUnavailable, parse_isolated
    from app.documents.extraction.limits import current_limits, guard_parse_result
    from app.documents.services import evidence_storage

    name = version.original_filename.lower()
    if version.mime_type not in MSG_MIME_TYPES | EML_MIME_TYPES and not name.endswith(
        (".msg", ".eml")
    ):
        return ""
    try:
        with evidence_storage().open(version.storage_key) as handle:
            content = handle.read()
    except Exception:
        logger.warning("signature scan: message version=%s unreadable", version.pk)
        return ""
    try:
        result = parse_isolated(
            registry.for_mime_type(BODY_PICTURES_MIME_TYPE),
            SourceFile(content=content, filename="", mime_type=BODY_PICTURES_MIME_TYPE),
        )
        guard_parse_result(result, current_limits())
    except ParserUnavailable:
        raise
    except Exception:
        logger.warning("signature scan: message version=%s not parsed", version.pk)
        return ""
    return "\n".join(
        fragment.text for payload in result.derivatives for fragment in payload.fragments
    )


def came_in_on_an_earlier_email(sha256: str, *, than: DocumentVersion | None = None) -> bool:
    """Whether these exact bytes are already stored as a live e-mail attachment.

    Only e-mail attachments count — a file somebody uploaded by hand is not a
    signature however often it recurs — and only live ones, so a copy already
    removed does not turn the next arrival into a banner. With ``than``, only
    copies stored before it: the first copy ever stored is never the repeat
    (owner 18.12.2026).
    """
    copies = DocumentVersion.objects.filter(
        sha256=sha256,
        document__role=DocumentRole.EMAIL_ATTACHMENT,
        document__removed_at__isnull=True,
    )
    if than is not None:
        copies = copies.exclude(pk=than.pk).filter(
            Q(created_at__lt=than.created_at) | Q(created_at=than.created_at, pk__lt=than.pk)
        )
    return copies.exists()


def signature_images() -> Iterator[SignatureImage]:
    """Every live e-mail attachment that `is_signature_image` calls a picture of its
    message, or `is_repeated_signature_image` a banner that came in more than once."""
    documents = (
        Document.objects.filter(role=DocumentRole.EMAIL_ATTACHMENT, removed_at__isnull=True)
        .exclude(current_version=None)
        .select_related("current_version", "matter")
        .order_by("matter_id", "pk")
    )
    html_cache: dict[Any, str] = {}
    for document in documents:
        version = document.current_version
        if version is None:
            continue
        if not is_image(filename=version.original_filename, mime_type=version.mime_type):
            continue
        link = (
            EmailAttachmentLink.objects.select_related("parent_version")
            .filter(attachment_version=version)
            .first()
        )
        html = ""
        if link is not None and link.content_id:
            parent = link.parent_version
            if parent.pk not in html_cache:
                html_cache[parent.pk] = parent_html(parent)
            html = html_cache[parent.pk]
        content_id = link.content_id if link is not None else ""
        if not is_signature_image(
            filename=version.original_filename,
            mime_type=version.mime_type,
            size=version.size_bytes,
            content_id=content_id,
            html=html,
        ) and not is_repeated_signature_image(
            filename=version.original_filename,
            mime_type=version.mime_type,
            size=version.size_bytes,
            content_id=content_id,
            html=html,
            seen_before=came_in_on_an_earlier_email(version.sha256, than=version),
        ):
            continue
        matter = document.matter
        yield SignatureImage(
            document=document,
            version=version,
            matter_reference=_reference(matter),
            matter_open=bool(matter.is_open),
            drawn_by_body=referenced_by_body(content_id, html),
        )


def _reference(matter: Any) -> str:
    for attribute in ("display_reference", "reference"):
        value = getattr(matter, attribute, None)
        if value:
            return str(value)
    if getattr(matter, "reference_year", None):
        return f"{matter.reference_year}_{matter.reference_number}"
    return str(matter.pk)
