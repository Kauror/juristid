"""The `accept` list every evidence file input carries, from the server's own.

A template tag rather than a literal, because a literal in five templates is
five lists that the next format added to `app.documents.uploads` would have to
find. The picker then offered one set of files and the server refused another
after they had been sent — which is how a lawyer met `.asice`: chosen without
complaint, then «Faililaiend .asice ei ole lubatud» under `Registreeri arvamus`
(docs/adr/0125).

The forms that render their own widgets read the same constant
(`UPLOAD_ACCEPT`), and `tests/test_signed_containers.py` holds every file input
in the application to it.
"""

from __future__ import annotations

from typing import Any

from django import template
from django.conf import settings
from django.utils.html import format_html

from app.documents.uploads import UPLOAD_ACCEPT, upload_limits_hint

register = template.Library()


@register.simple_tag
def upload_accept() -> str:
    return UPLOAD_ACCEPT


@register.simple_tag
def upload_limit_attrs() -> str:
    """The server's upload ceilings on `<body>`, for static/js/ux.js to check.

    Read from settings on every render, so the page and the server cannot
    disagree about a limit (QA-02: QA01-N2, QA01-N3).
    """
    return format_html(
        'data-upload-max-files="{}" data-upload-max-file-bytes="{}" '
        'data-upload-max-total-bytes="{}"',
        settings.UPLOAD_MAX_FILES_PER_REQUEST,
        settings.MAX_EVIDENCE_UPLOAD_BYTES,
        settings.UPLOAD_MAX_REQUEST_BYTES,
    )


def _intake_file_cap() -> int:
    # Imported here: `app.matters` imports the documents app, not the reverse.
    from app.matters.intake import MAX_INTAKE_FILES

    return MAX_INTAKE_FILES


@register.simple_tag
def upload_limits(field: Any = None, multiple: bool | None = None, intake: bool = False) -> str:
    """The guidance sentence under a file control (R28-01).

    ``field`` is a bound form field: whether it takes several files is read
    from its widget. ``multiple`` says so outright for a hand-written input.
    ``intake`` is Uus teema and Saabunud, whose own count is lower.
    """
    if multiple is None:
        widget = getattr(getattr(field, "field", None), "widget", None)
        multiple = bool(getattr(widget, "allow_multiple_selected", False))
    return upload_limits_hint(multiple=multiple, max_files=_intake_file_cap() if intake else None)


@register.simple_tag
def intake_file_cap() -> str:
    """Uus teema's and Saabunud's own file count on their input, for ux.js."""
    return format_html('data-upload-max-files="{}"', _intake_file_cap())
