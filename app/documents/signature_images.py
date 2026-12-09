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
"""

from __future__ import annotations

import posixpath
import re

#: The largest image still treated as a signature picture. Above it, an image is
#: kept as a Document even when the body draws it (a pasted screenshot).
MAX_SIGNATURE_IMAGE_BYTES = 100_000

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".bmp"})
OUTLOOK_PICTURE_NAME = re.compile(r"^(image\d{3}|~WRD\d{4})\.(png|jpe?g|gif|bmp)$", re.IGNORECASE)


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
    """A small image the message's body draws: a logo, banner or spacer, not an annex."""
    if not is_image(filename=filename, mime_type=mime_type):
        return False
    if size > MAX_SIGNATURE_IMAGE_BYTES:
        return False
    if referenced_by_body(content_id, html):
        return True
    return bool(OUTLOOK_PICTURE_NAME.match((filename or "").strip()))
