"""Audit A-07: one rule for an e-mail's own pictures, the same in `.msg` and `.eml`.

`body_resource_reason` decides, at parse time, which parts of a message are how
it draws itself (left out of the document list, listed on the message) and which
are Documents. Every row below is one part, built as the same message twice: as
an `.eml` (real MIME bytes through `EmlParser`) and as the `.msg` shape
`extract-msg` hands `email_msg._attachments`. Both must decide the same.

The `.eml` `Content-Disposition: inline` and the `.msg` `hidden` flag with a
Content-ID are the two formats' way of saying «part of the body»; `.msg` has no
counterpart of an explicit `Content-Disposition: attachment`, so that case is
`.eml`-only (it always wins, AUD-047).
"""

from __future__ import annotations

from dataclasses import dataclass
from email.message import EmailMessage
from types import SimpleNamespace

import pytest

from app.documents.extraction.base import SourceFile
from app.documents.extraction.email_eml import EmlParser
from app.documents.extraction.email_msg import _attachments as msg_attachments
from app.documents.signature_images import MAX_SIGNATURE_IMAGE_BYTES
from tests import synthetic_corpus as corpus

EML = "message/rfc822"


def _png(size: int) -> bytes:
    head = b"\x89PNG\r\n\x1a\n"
    return head + b"0" * (size - len(head))


@dataclass(frozen=True)
class Part:
    case: str
    filename: str  # "" = the part carries no name
    mime_type: str
    size: int
    content_id: str = ""
    drawn: bool = False  # the HTML body has <img src="cid:…">
    marked: bool = False  # .eml disposition inline / .msg hidden
    left_out: bool = False  # the expected decision


PNG, PDF = "image/png", "application/pdf"
CAP = MAX_SIGNATURE_IMAGE_BYTES

MATRIX = [
    # explicit attachments and ordinary files
    Part("annex pdf, no cid", "lisa-1.pdf", PDF, 3_000),
    Part("annex pdf with a cid (Outlook gives one)", "lisa-1.pdf", PDF, 3_000, "lisa@x"),
    Part("photo attached on purpose", "foto.jpg", "image/jpeg", 40_000),
    # the mail client's own mark: inline / hidden
    Part("signature logo, marked", "logo.png", PNG, 3_000, "logo@x", marked=True, left_out=True),
    Part("marked and drawn", "image001.png", PNG, 3_000, "a@x", True, True, True),
    Part("marked, at the cap", "image002.png", PNG, CAP, "b@x", marked=True, left_out=True),
    Part("marked, one byte over the cap", "image002.png", PNG, CAP + 1, "b@x", marked=True),
    Part("marked non-image (a pdf)", "otsus.pdf", PDF, 3_000, "o@x", True, True),
    # drawn by the body, no mark
    Part("Outlook-named, drawn", "image001.png", PNG, 3_000, "a@x", drawn=True, left_out=True),
    Part("nameless, drawn", "", PNG, 3_000, "n@x", drawn=True, left_out=True),
    Part("pasted screenshot under its own name", "kuvatõmmis.png", PNG, 19_000, "s@x", True),
    Part("descriptive name, drawn, 70 kB", "kaart.png", PNG, 70_000, "k@x", drawn=True),
    Part("Outlook-named, drawn, over the cap", "image003.png", PNG, CAP + 1, "c@x", True),
    Part("drawn non-image", "tabel.pdf", PDF, 3_000, "t@x", drawn=True),
    # neither drawn nor marked
    Part("Outlook name alone", "image007.png", PNG, 3_000),
    Part("Outlook name, unreferenced cid", "image008.png", PNG, 3_000, "u@x"),
    Part("descriptive name, unreferenced cid", "skeem.png", PNG, 3_000, "v@x"),
    Part("Word spacer", "~WRD0000.jpg", "image/jpeg", 823, left_out=True),
]


def _html(parts: list[Part]) -> str:
    images = "".join(f'<img src="cid:{p.content_id}">' for p in parts if p.drawn)
    return f"<p>Tere</p>{images}<p>Lugupidamisega</p>"


def _eml(parts: list[Part], *, html: bool = True) -> bytes:
    message = EmailMessage()
    message["Subject"] = "Lisad"
    message["From"] = "keegi@naidis.invalid"
    message["To"] = "oigus@koda.invalid"
    message.set_content("Tere")
    if html:
        message.add_alternative(_html(parts), subtype="html")
    for part in parts:
        main, _, sub = part.mime_type.partition("/")
        content = _png(part.size) if main == "image" else b"%PDF-1.4 " + b"0" * part.size
        message.add_attachment(
            content,
            maintype=main,
            subtype=sub,
            filename=part.filename or None,
            disposition="inline" if part.marked else "attachment",
            cid=f"<{part.content_id}>" if part.content_id else None,
        )
        if not part.marked:
            # No disposition at all: the shape a client gives a drawn picture it does
            # not mark, and the one where only the rule decides.
            added = message.get_payload()[-1]
            del added["Content-Disposition"]
            if part.filename:
                added.set_param("name", part.filename)
    return message.as_bytes()


def _msg(parts: list[Part]) -> SimpleNamespace:
    return SimpleNamespace(
        attachments=[
            SimpleNamespace(
                data=_png(p.size) if p.mime_type.startswith("image/") else b"%PDF-1.4 x",
                longFilename=p.filename,
                mimetype=p.mime_type,
                cid=p.content_id,
                hidden=p.marked,
            )
            for p in parts
        ]
    )


def _eml_decisions(raw: bytes) -> list[bool]:
    result = EmlParser().parse(SourceFile(content=raw, filename="kiri.eml", mime_type=EML))
    return [part.inline for part in result.attachments]


@pytest.mark.parametrize("part", MATRIX, ids=[p.case for p in MATRIX])
def test_the_same_part_is_decided_the_same_in_msg_and_eml(part: Part) -> None:
    eml = _eml_decisions(_eml([part]))
    msg, _notes = msg_attachments(_msg([part]), html=_html([part]))
    assert eml == [part.left_out], "eml"
    assert [found.inline for found in msg] == [part.left_out], "msg"


def test_the_whole_matrix_in_one_message_keeps_its_order_and_decisions() -> None:
    eml = _eml_decisions(_eml(MATRIX))
    msg, _notes = msg_attachments(_msg(MATRIX), html=_html(MATRIX))
    expected = [p.left_out for p in MATRIX]
    assert eml == expected
    assert [found.inline for found in msg] == expected


def test_an_explicit_attachment_is_a_document_even_when_the_body_draws_it() -> None:
    """`.eml` only: the sender said «attached» (AUD-047). `.msg` carries no such statement."""
    message = EmailMessage()
    message["Subject"] = "Lisa"
    message["From"] = "keegi@naidis.invalid"
    message.set_content("Tere")
    message.add_alternative('<img src="cid:a@x">', subtype="html")
    message.add_attachment(
        _png(3_000), maintype="image", subtype="png", filename="image001.png", cid="<a@x>"
    )
    assert b"Content-Disposition: attachment" in message.as_bytes()
    assert _eml_decisions(message.as_bytes()) == [False]


def test_without_an_html_body_nothing_is_drawn() -> None:
    """A plain-text message draws nothing: only a mark or Word's spacer leaves a part out."""
    parts = [
        Part("outlook", "image001.png", PNG, 3_000, "a@x", drawn=True),
        Part("marked", "logo.png", PNG, 3_000, "l@x", marked=True),
        Part("spacer", "~WRD0000.jpg", "image/jpeg", 823),
    ]
    assert _eml_decisions(_eml(parts, html=False)) == [False, True, True]
    msg, _notes = msg_attachments(_msg(parts), html="")
    assert [found.inline for found in msg] == [False, True, True]


def test_the_bodys_own_pictures_inside_multipart_related_are_judged_too() -> None:
    """`mixed > alternative > related(html, image)`: `iter_attachments` never reached the
    picture, while the same message as `.msg` lists it. It now comes after the attachments,
    so a message parsed again keeps every ordinal it had."""
    message = EmailMessage()
    message["Subject"] = "Kiri"
    message["From"] = "keegi@naidis.invalid"
    message.set_content("Tere")
    message.add_alternative('<p>Tere</p><img src="cid:logo@x"><img src="cid:s@x">', subtype="html")
    html = message.get_payload()[1]
    html.add_related(_png(3_000), "image", "png", cid="<logo@x>", filename="image001.png")
    html.add_related(_png(19_000), "image", "png", cid="<s@x>", filename="kuvatõmmis.png")
    for picture in html.get_payload()[1:]:
        # As a mail client writes them: no disposition, the name on the type.
        name = picture.get_filename()
        del picture["Content-Disposition"]
        picture.set_param("name", name)
    message.add_attachment(b"%PDF-1.4 x", maintype="application", subtype="pdf", filename="a.pdf")

    result = EmlParser().parse(
        SourceFile(content=message.as_bytes(), filename="kiri.eml", mime_type=EML)
    )

    assert [(p.filename, p.inline) for p in result.attachments] == [
        ("a.pdf", False),
        ("image001.png", True),
        ("kuvatõmmis.png", False),
    ]


def test_a_nested_message_is_never_a_body_resource() -> None:
    inner = corpus.consultation_eml(attachments=False, inline_logo=False)
    message = EmailMessage()
    message["Subject"] = "Edasi"
    message["From"] = "keegi@naidis.invalid"
    message.set_content("Vt manust")
    message.add_attachment(inner, maintype="message", subtype="rfc822", disposition="inline")
    [part] = (
        EmlParser()
        .parse(SourceFile(content=message.as_bytes(), filename="kiri.eml", mime_type=EML))
        .attachments
    )
    assert part.mime_type == EML and part.inline is False

    nested = SimpleNamespace(exportBytes=lambda: b"msg-bytes")
    found, _notes = msg_attachments(
        SimpleNamespace(
            attachments=[SimpleNamespace(data=nested, longFilename="Edasi", cid="m@x", hidden=True)]
        ),
        html='<img src="cid:m@x">',
    )
    assert [(p.filename, p.inline) for p in found] == [("Edasi.msg", False)]


def test_each_left_out_part_is_named_on_the_message() -> None:
    """Identifiable, not only counted: name, type, size and digest in the metadata, the names
    in the extraction note, and the bytes are in the original message."""
    import hashlib

    parts = [
        Part("logo", "logo.png", PNG, 3_000, "l@x", marked=True),
        Part("annex", "lisa-1.pdf", PDF, 3_000),
    ]
    raw = _eml(parts)
    result = EmlParser().parse(SourceFile(content=raw, filename="kiri.eml", mime_type=EML))
    [metadata] = [d.metadata for d in result.derivatives if d.metadata.get("subject")]

    assert metadata["inline_resource_count"] == 1
    [listed] = metadata["inline_resources"]
    assert listed == {
        "filename": "logo.png",
        "mime_type": PNG,
        "size": 3_000,
        "sha256": hashlib.sha256(_png(3_000)).hexdigest(),
        "content_id": "l@x",
    }
    assert "logo.png (3 kB)" in result.note
    assert "originaalkirjas alles" in result.note


def test_parsing_again_decides_the_same() -> None:
    raw = _eml(MATRIX)
    first = EmlParser().parse(SourceFile(content=raw, filename="kiri.eml", mime_type=EML))
    second = EmlParser().parse(SourceFile(content=raw, filename="kiri.eml", mime_type=EML))
    assert first.attachments == second.attachments
    assert first.note == second.note


@pytest.mark.django_db
def test_extracting_the_same_message_again_adds_nothing(
    normal_matter, capture_evidence, extract
) -> None:
    """Replay: one link per kept part, one Document per distinct kept bytes, the
    left-out parts none, and a second extraction of the same stored message
    changes nothing (the intake skips ordinals it has).

    What "kept" means is read off the parser's own decisions and the real
    digests, not restated: a part the parser leaves inline is out; an
    Outlook-named signature picture under the cap is out at intake
    (`is_signature_image`, read against the body as the scan reads it, owner
    18.12.2026); and parts with identical bytes
    share one Document, each message part linked to it (`_current_copy_on_matter`)."""
    import email
    import email.policy
    import hashlib

    from app.documents.derivatives import EmailAttachmentLink
    from app.documents.signature_images import is_signature_image

    raw = _eml(MATRIX)
    parsed = EmlParser().parse(SourceFile(content=raw, filename="kiri.eml", mime_type=EML))
    body = email.message_from_bytes(raw, policy=email.policy.default).get_body(("html",))
    html = body.get_content() if body is not None else ""
    kept = [
        (ordinal, hashlib.sha256(part.content).hexdigest())
        for ordinal, part in enumerate(parsed.attachments, start=1)
        if not part.inline
        and not is_signature_image(
            filename=part.filename,
            mime_type=part.mime_type,
            size=len(part.content),
            content_id=part.content_id,
            html=html,
        )
    ]
    distinct = {digest for _, digest in kept}

    version = capture_evidence(normal_matter, raw, "kiri.eml", EML)
    documents_before = normal_matter.documents.count()
    extract(version)
    links = EmailAttachmentLink.objects.filter(parent_version=version)
    assert sorted(links.values_list("ordinal", flat=True)) == [o for o, _ in kept]
    assert normal_matter.documents.count() - documents_before == len(distinct)
    assert {link.attachment_version.sha256 for link in links} == distinct
    documents = normal_matter.documents.count()

    extract(version)

    assert EmailAttachmentLink.objects.filter(parent_version=version).count() == len(kept)
    assert normal_matter.documents.count() == documents
