"""RFC 822 messages, read with the standard library.

`email` is used rather than a third-party parser because it is maintained
alongside the language, it has no network behaviour to disable, and MIME is one
of the few formats where the standard library's implementation is the reference
one. A message it cannot parse is a message worth reporting rather than one
worth a second parser.
"""

from __future__ import annotations

import email
import email.parser
import email.policy
from email.message import EmailMessage
from typing import Any

from app.documents.extraction.base import (
    ParsedAttachment,
    ParseResult,
    SourceFile,
    normalise,
    registry,
)
from app.documents.extraction.email_common import (
    ParsedEmail,
    address_list,
    decode_mime_header,
    guard_body_input,
    html_body_to_text,
    parse_date,
    split_attachments,
)
from app.documents.extraction.errors import ExtractionFailed
from app.documents.extraction.limits import CharacterBudget, Limits, current_limits
from app.documents.extraction.text import decode_text
from app.documents.signature_images import body_resource_reason, referenced_by_body


def parse_bounded_message(content: bytes, limits: Limits) -> EmailMessage:
    """``email.message_from_bytes`` that stops at ``max_email_parts`` MIME parts.

    The standard parser builds one message object per MIME part, nested
    attached messages included, before anything here can count them, so a
    message of a few megabytes made of empty parts was hundreds of thousands
    of objects first. The parser is the same; its message factory counts every
    object it is asked for and refuses the message the moment the count passes
    the limit, while the parse is still running (docs/adr/0182).
    """
    created = 0
    # The feed parser calls its factory once on construction to probe its
    # signature; that object is never part of the message.
    allowed = limits.max_email_parts + 1

    def factory(*args: Any, **kwargs: Any) -> EmailMessage:
        nonlocal created
        created += 1
        if created > allowed:
            raise ExtractionFailed(
                "email_part_limit",
                f"E-kirjas on üle {limits.max_email_parts} MIME-osa. Originaal on alles.",
            )
        return EmailMessage(*args, **kwargs)

    parser = email.parser.BytesParser(_class=factory, policy=email.policy.default)
    message = parser.parsebytes(content)
    if not isinstance(message, EmailMessage):  # pragma: no cover - the factory makes them
        raise ExtractionFailed("unreadable_eml", "E-kirja struktuur on ootamatu.")
    return message


class EmlParser:
    name = "eml"
    # 2: files inside nested containers are taken out.
    version = "2"
    mime_types = frozenset({"message/rfc822"})

    def parse(self, source: SourceFile) -> ParseResult:
        limits = current_limits()
        try:
            message = parse_bounded_message(source.content, limits)
        except ExtractionFailed:
            raise
        except Exception as error:
            raise ExtractionFailed(
                "unreadable_eml", "E-kirja ei õnnestunud lugeda; fail võib olla rikutud."
            ) from error
        if not isinstance(message, EmailMessage):  # pragma: no cover - policy guarantees it
            raise ExtractionFailed("unreadable_eml", "E-kirja struktuur on ootamatu.")

        # Every decoded header and the flattened body are charged to one
        # budget as they are made, so an oversized message is refused while
        # its text is being assembled rather than after (csf_8da83d23).
        budget = CharacterBudget(limits)
        parsed = ParsedEmail()
        parsed.subject = budget.charge(decode_mime_header(message.get("Subject")))
        senders = address_list(message.get("From"))
        if senders:
            parsed.from_name, parsed.from_email = _split_sender(budget.charge(senders[0]))
        parsed.to = budget.charge_all(address_list(message.get("To")))
        parsed.cc = budget.charge_all(address_list(message.get("Cc")))
        # Only if it is genuinely present. A Bcc header on a received message is
        # rare and interesting; manufacturing an empty one would suggest we
        # looked and found nobody, which is a different claim.
        parsed.bcc = budget.charge_all(address_list(message.get("Bcc")))
        parsed.sent_at = parse_date(message.get("Date"))
        parsed.message_id = budget.charge((message.get("Message-ID") or "").strip())
        parsed.in_reply_to = budget.charge((message.get("In-Reply-To") or "").strip())
        parsed.references = budget.charge_all((message.get("References") or "").split())

        parsed.body_text, parsed.body_was_html = _body(message, limits)
        budget.charge(parsed.body_text)
        attachments = _attachments(message, limits.max_email_depth, html=_html(message))
        parsed.attachments, notes = split_attachments(attachments, limits.max_email_attachments)
        parsed.notes.extend(notes)

        if not (parsed.body_text or parsed.subject or parsed.attachments):
            raise ExtractionFailed("empty_message", "E-kiri ei sisalda päist, sisu ega manuseid.")

        return ParseResult(
            derivatives=parsed.payloads(),
            attachments=tuple(parsed.attachments),
            note=" ".join(parsed.notes),
        )


def _split_sender(display: str) -> tuple[str, str]:
    if "<" in display and display.endswith(">"):
        name, _, address = display.rpartition("<")
        return name.strip(), address[:-1].strip()
    return ("", display) if "@" in display else (display, "")


def _body(message: EmailMessage, limits: Limits) -> tuple[str, bool]:
    """Prefer what the sender wrote as text over what their client rendered.

    `text/plain` is the author's own line breaks and no markup at all. Falling
    back to HTML means running it through the sanitiser and flattening it, which
    is correct but lossier — and is the path that has to be safe, because an
    HTML-only message is exactly the kind a phishing attempt arrives as.
    """
    try:
        plain = message.get_body(preferencelist=("plain",))
    except Exception:
        plain = None
    if plain is not None:
        text = normalise(guard_body_input(_content(plain), limits))
        if text:
            return text, False
        # An unreadable or empty plain part: the HTML alternative may still be
        # readable (W4-02).

    try:
        html = message.get_body(preferencelist=("html",))
    except Exception:
        html = None
    if html is not None:
        return html_body_to_text(guard_body_input(_content(html), limits)), True
    return "", False


def _content(part: object) -> str:
    try:
        content = part.get_content()  # type: ignore[attr-defined]
    except Exception:
        # An unknown charset (RFC 1428 `unknown-8bit`, `x-unknown`): read the
        # bytes by the same honest rule as a `.txt` file (W4-02).
        return _decoded_payload(part) or ""
    if isinstance(content, bytes):
        return content.decode("utf-8", errors="replace")
    text = str(content)
    if "\ufffd" in text:
        # 8-bit text under no or a wrong charset decodes to U+FFFD for every
        # Estonian letter; the `.txt` rule (utf-8, then cp1257) usually reads it.
        return _decoded_payload(part) or text
    return text


def _decoded_payload(part: object) -> str | None:
    try:
        raw = part.get_payload(decode=True)  # type: ignore[attr-defined]
    except Exception:
        return None
    if not isinstance(raw, bytes):
        return None
    try:
        return decode_text(raw)[0]
    except ExtractionFailed:
        return None


def _html(message: EmailMessage) -> str:
    """The HTML body, read only to tell which parts it draws by `cid:` (as the `.msg` path)."""
    try:
        html = message.get_body(preferencelist=("html",))
    except Exception:
        return ""
    return _content(html) if html is not None else ""


def _attachments(
    message: EmailMessage, max_depth: int, *, html: str = ""
) -> list[ParsedAttachment]:
    """Every part somebody attached, plus the inline ones, marked apart.

    Nested messages are preserved whole — a forwarded `.eml` becomes one
    attachment, not its own tree of parts — and the depth limit stops a
    mail-archive attachment from turning one intake into a crawl
    (Stage-2B brief 28).
    """
    found: list[ParsedAttachment] = []
    _walk(message, found, depth=0, max_depth=max_depth, html=html)
    return found


def _walk(
    message: EmailMessage,
    found: list[ParsedAttachment],
    *,
    depth: int,
    max_depth: int,
    html: str = "",
) -> None:
    if depth > max_depth:
        raise ExtractionFailed(
            "nesting_limit",
            f"E-kirjade pesastus ületab lubatud {max_depth} taset.",
        )
    listed = list(message.iter_attachments())
    # Appended after the attachments, never between them, so a message parsed
    # again keeps every ordinal it had (the intake skips ordinals it has stored).
    parts = [*listed, *_related_resources(message, listed)]
    nested = _nested_files(message, parts)
    # A picture found further in may be drawn by an HTML part that is not the body.
    drawn_by = _every_html(message) if nested else html
    for position, part in enumerate([*parts, *nested]):
        content_type = part.get_content_type()
        filename = decode_mime_header(part.get_filename()) or _fallback_name(
            content_type, len(found)
        )
        content_id = (part.get("Content-ID") or "").strip().strip("<>")
        # The parsed disposition type, not a substring: `filename="inline.pdf"`
        # is not one. An explicit `attachment` always wins (AUD-047).
        disposition = part.get_content_disposition()

        try:
            payload = part.get_content()
        except Exception:
            payload = part.get_payload(decode=True)
        if isinstance(payload, str):
            payload = payload.encode("utf-8", errors="replace")
        elif isinstance(payload, EmailMessage):
            payload = payload.as_bytes()
        if not payload:
            continue

        # Inline means the message draws with it: a signature logo, a spacer.
        # It is listed on the message and not promoted to a Document (Stage-2B
        # brief 27). The rule is the one the `.msg` parser asks (audit A-07).
        reason = body_resource_reason(
            filename=decode_mime_header(part.get_filename()),
            mime_type=content_type,
            size=len(payload),
            content_id=content_id,
            html=html if position < len(parts) else drawn_by,
            marked_inline=disposition == "inline",
            explicit_attachment=disposition == "attachment",
            nested_message=content_type == "message/rfc822",
        )
        if position >= len(parts) and content_type.startswith("image/"):
            # Never listed before, so one the message draws stays unlisted whatever
            # its name: a signature's picture must not start arriving as a file.
            reason = reason or ("drawn" if referenced_by_body(content_id, drawn_by) else "")
        found.append(
            ParsedAttachment(
                content=bytes(payload),
                filename=filename,
                mime_type=content_type,
                content_id=content_id,
                inline=bool(reason),
            )
        )


def _related_resources(message: EmailMessage, listed: list[Any]) -> list[Any]:
    """The pictures an HTML body carries inside a nested `multipart/related`.

    `iter_attachments` does not descend into the body's own containers, so in the
    common `mixed > alternative > related(html, image…)` shape the body's pictures
    were never seen at all, while the same message saved as `.msg` lists them like
    any attachment. Collected here so both formats judge the same parts. Nested
    messages are not entered: they are preserved whole.
    """
    seen = {id(part) for part in listed}
    found: list[Any] = []

    def visit(container: Any) -> None:
        for sub in container.iter_parts():
            if sub.get_content_type() == "message/rfc822":
                continue
            if sub.is_multipart():
                if sub.get_content_type() == "multipart/related":
                    found.extend(part for part in sub.iter_attachments() if id(part) not in seen)
                visit(sub)

    if message.is_multipart() and message.get_content_type() != "multipart/related":
        visit(message)
    return found


def _every_html(message: EmailMessage) -> str:
    """Every HTML part of this message, joined; read only for `cid:` references."""
    found: list[str] = []
    waiting: list[Any] = [message]
    while waiting:
        part = waiting.pop()
        if part.get_content_maintype() == "multipart":
            waiting.extend(part.iter_parts())
        elif part.get_content_type() == "text/html":
            found.append(_content(part))
    return "\n".join(found)


def _nested_files(message: EmailMessage, seen_parts: list[Any]) -> list[Any]:
    """Files in containers `iter_attachments` does not look into.

    Apple Mail puts a PDF beside the HTML *inside* `multipart/alternative`; a
    mailing list wraps the whole message in another `multipart/mixed` to add its
    footer; a signed message wraps it in `multipart/signed`. In each the file
    sits one level further in than the standard library reads. What counts as a
    file: any part that is not text, and text sent as an attachment or under a
    name of its own, unless it is the body or another form of it. Nested messages
    are not entered: they are preserved whole.
    """
    seen = {id(part) for part in seen_parts}
    for preference in ("plain", "html"):
        try:
            seen.add(id(message.get_body(preferencelist=(preference,))))
        except Exception:  # noqa: S112 - `_body` met the same part and went on without it
            continue
    found: list[Any] = []
    if not message.is_multipart() or message.get_content_type() == "message/rfc822":
        return found
    waiting: list[tuple[Any, Any]] = [(message, part) for part in message.iter_parts()][::-1]
    while waiting:
        container, part = waiting.pop()
        if part.get_content_maintype() == "multipart":
            waiting.extend([(part, inner) for inner in part.iter_parts()][::-1])
            continue
        if id(part) in seen:
            continue
        attached = part.get_content_disposition() == "attachment"
        if part.get_content_maintype() == "text" and not attached:
            if not part.get_filename() or container.get_content_type() == "multipart/alternative":
                continue
        found.append(part)
    return found


def _fallback_name(content_type: str, index: int) -> str:
    suffix = {
        "application/pdf": "pdf",
        "image/png": "png",
        "image/jpeg": "jpg",
        "message/rfc822": "eml",
        "text/plain": "txt",
    }.get(content_type, "bin")
    return f"manus-{index + 1}.{suffix}"


registry.register(EmlParser())
