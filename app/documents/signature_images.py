"""Which e-mail images are part of how the message draws itself (signature logos).

Outlook does not always hide the images a message's body draws — the company
logo in a signature, a campaign banner, Word's `~WRD0000.jpg` spacer — so the
`hidden` flag alone let them through as Documents of their own: 41 on 9.12.2026,
spread over 16 Teemad, two to nine per forwarded thread, none of them anything
somebody sent (KO 9.12: «signature logos should all be deleted»).

An image counts as drawn by the message when it is **small** and either the HTML
body references it by Content-ID (`cid:…`, the mechanism a body uses to draw a
picture) or it carries the name Outlook generates for such pictures
(`image001.png`, `~WRD0000.jpg`). On production that rule matched all 41 and no
other file: no non-image attachment is ever referenced by `cid:`, and every
image somebody attached on purpose had a name of its own.

**The size cap is the guard for evidence.** A screenshot pasted into a body is
also referenced by `cid:`, and can be the very thing the e-mail was about. Above
`MAX_SIGNATURE_IMAGE_BYTES` an image stays a Document whatever its name; the
largest signature image seen was 53 KB.

**At parse time both parsers ask `body_resource_reason` (audit A-07, 10.12.2026)**,
narrower than the rule above: the `.eml` parser had none of it, and the `.msg`
rule also left out a drawn picture under a name somebody gave it, an Outlook
name the body never drew, and (by the `hidden` flag) a non-image or an image over
the cap. A left-out part is listed on the message (`inline_resources`: name,
type, size, SHA-256) and named in its extraction note; its bytes are in the
original message. Files already stored are not touched by this rule.
"""

from __future__ import annotations

import posixpath
import re
from typing import Literal

#: The largest image still treated as a signature picture. Above it, an image is
#: kept as a Document even when the body draws it (a pasted screenshot).
MAX_SIGNATURE_IMAGE_BYTES = 100_000

#: Up to this size, an image the body draws (or under Outlook's own picture name)
#: is a signature banner too **when its exact bytes have come in before** — on
#: production every 100–300 KB match but two was the same banner again, 117,946
#: bytes on five Teemad (owner 18.12.2026). A picture seen once is kept: a
#: pasted screenshot is drawn the same way and may be the point of the e-mail.
MAX_REPEATED_SIGNATURE_IMAGE_BYTES = 300_000

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".bmp"})
OUTLOOK_PICTURE_NAME = re.compile(r"^(image\d{3}|~WRD\d{4})\.(png|jpe?g|gif|bmp)$", re.IGNORECASE)
#: Word's spacer picture: a name no person gives a file.
WORD_SPACER_NAME = re.compile(r"^~WRD\d{4}\.(png|jpe?g|gif|bmp)$", re.IGNORECASE)


def is_image(*, filename: str, mime_type: str) -> bool:
    if (mime_type or "").lower().startswith("image/"):
        return True
    return posixpath.splitext((filename or "").lower())[1] in IMAGE_EXTENSIONS


def referenced_by_body(content_id: str, html: str) -> bool:
    """Whether the HTML body draws this part (`<img src="cid:…">`)."""
    cid = (content_id or "").strip().strip("<>").strip().lower()
    if not cid or not html:
        return False
    return f"cid:{cid}" in html.lower()


def is_signature_image(
    *, filename: str, mime_type: str, size: int, content_id: str = "", html: str = ""
) -> bool:
    """A small image the message's body draws: a logo, banner or spacer, not an annex.

    The rule `remove_signature_images` found the stored ones by (KO 9.12.2026). The
    parsers ask the narrower `body_resource_reason` instead (audit A-07), so a
    picture somebody pasted under a name of their own stays a Document.
    """
    if not is_image(filename=filename, mime_type=mime_type):
        return False
    if size > MAX_SIGNATURE_IMAGE_BYTES:
        return False
    if referenced_by_body(content_id, html):
        return True
    return bool(OUTLOOK_PICTURE_NAME.match((filename or "").strip()))


def is_repeated_signature_image(
    *,
    filename: str,
    mime_type: str,
    size: int,
    seen_before: bool,
    content_id: str = "",
    html: str = "",
) -> bool:
    """A banner too big for `is_signature_image` that has arrived before, byte for byte.

    Between `MAX_SIGNATURE_IMAGE_BYTES` and `MAX_REPEATED_SIGNATURE_IMAGE_BYTES`,
    drawn by the body or under Outlook's picture name, and ``seen_before``: the
    same SHA-256 is already stored from another message. Smaller ones are
    `is_signature_image`'s; larger ones and one-offs stay Documents.
    """
    if not seen_before or not is_image(filename=filename, mime_type=mime_type):
        return False
    if not MAX_SIGNATURE_IMAGE_BYTES < size <= MAX_REPEATED_SIGNATURE_IMAGE_BYTES:
        return False
    if referenced_by_body(content_id, html):
        return True
    return bool(OUTLOOK_PICTURE_NAME.match((filename or "").strip()))


#: Why a part was left out of the document list as part of how its message draws itself.
ResourceReason = Literal["", "marked", "drawn", "spacer"]


def body_resource_reason(
    *,
    filename: str,
    mime_type: str,
    size: int,
    content_id: str = "",
    html: str = "",
    marked_inline: bool = False,
    explicit_attachment: bool = False,
    nested_message: bool = False,
) -> ResourceReason:
    """Whether a part of an e-mail is part of how the message draws itself (audit A-07).

    The one rule both the `.msg` and the `.eml` parser ask, at parse time, so the
    same message gives the same Documents whichever format it was saved in. A part
    it names is not a Document; it stays in the original message, and the
    message's metadata lists it by name, size and digest (`email_common`).
    Anything this rule does not name becomes a Document, so the rule only names
    what is clear:

    * never a non-image, a nested message, or an image over
      `MAX_SIGNATURE_IMAGE_BYTES` (the existing cap; no new threshold), and never
      a part the sender explicitly attached (`.eml` `Content-Disposition:
      attachment`; AUD-047);
    * ``"marked"`` — the mail client said it is part of the body: `.eml`
      `Content-Disposition: inline`, or a `.msg` attachment Outlook hides
      (``hidden``) that carries a Content-ID;
    * ``"drawn"`` — the HTML body draws it by `cid:` *and* it has no name of its
      own (Outlook's `image001.png`, or none). A picture the body draws under a
      name somebody gave it (`kuvatõmmis.png`, `kaart.png`) is ambiguous, so it
      is kept;
    * ``"spacer"`` — Word's `~WRD0000.jpg`.

    A picture with only an Outlook name and nothing else (not hidden, not drawn)
    is kept: without the body drawing it nothing says it is not something sent.
    """
    if nested_message or explicit_attachment:
        return ""
    if not is_image(filename=filename, mime_type=mime_type) or size > MAX_SIGNATURE_IMAGE_BYTES:
        return ""
    name = (filename or "").strip()
    if marked_inline:
        return "marked"
    if WORD_SPACER_NAME.match(name):
        return "spacer"
    if referenced_by_body(content_id, html) and (not name or OUTLOOK_PICTURE_NAME.match(name)):
        return "drawn"
    return ""
