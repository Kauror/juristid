"""Haldus → Andmed → Eksport (docs/adr/0268 §10).

For a verified administrator who administers accounts, where exports are set up. The page
writes a request down and hands out finished files; the export itself runs elsewhere
(`app/data_export/requests.py`). Starting one and every download ask for a fresh proof.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterator
from typing import IO, Any

from django.contrib import messages
from django.db import connection
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseForbidden,
    HttpResponseRedirect,
    StreamingHttpResponse,
)
from django.http.response import HttpResponseBase
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app.accounts import admin_session
from app.core.client_ip import client_ip
from app.core.errors import DomainError
from app.data_export import parts, requests, slots
from app.data_export.models import ExportRequest
from app.haldus.views import NOT_HERE, _context, _require

SECTION = "eksport"
FRESH_TO_START = "Kinnita enne käivitamist uuesti oma isik."
FRESH_TO_DOWNLOAD = "Kinnita enne allalaadimist uuesti oma isik."
ALL_TAKEN = "Oota, kuni eelmine allalaadimine lõpeb."
#: Read from the disk at a time.
BLOCK = 1 << 20

#: `bytes=100-` or `bytes=100-200`: one range from a known start, what a browser asks
#: for when it goes on with a broken download.
_RANGE = re.compile(r"bytes=(\d{1,18})-(\d{0,18})", re.ASCII)

_TEEMAD = re.compile(r"-teemad-(?P<years>[\w-]+?)(?:-osa(?P<number>\d+))?\.zip$")


def content_of(name: str) -> str:
    """What a downloaded file holds, in words."""
    if name == parts.CHECKSUMS:
        return "Kontrollsummad"
    if name == parts.HOW_TO:
        return "Lahtipakkimise juhis"
    if found := _TEEMAD.search(name):
        number = f", osa {found['number']}" if found["number"] else ""
        return f"Teemad {found['years'].replace('-', '–')}{number}"
    number = f", osa {found[1]}" if (found := re.search(r"-osa(\d+)\.zip$", name)) else ""
    if "-teemata" in name:
        return f"Kirjad ja failid ilma teemata{number}"
    return f"Juristid.xlsx, loendid ja andmetabelid{number}"


def _goes_on(request: HttpRequest) -> bool:
    """Whether the browser asks for the rest of a download it has the beginning of."""
    found = _RANGE.fullmatch(request.headers.get("Range", ""))
    return found is not None and int(found[1]) > 0


def _asked_range(request: HttpRequest, size: int, etag: str) -> range | None:
    """The bytes asked for, or None for the whole file.

    A form this does not serve, or a file that is not the one the download began with
    (`If-Range`), gets the whole file, as RFC 9110 §13.1.5 and §14.2 say. A start past
    the end gives an empty range.
    """
    found = _RANGE.fullmatch(request.headers.get("Range", ""))
    if found is None or request.headers.get("If-Range", etag) != etag:
        return None
    first = int(found[1])
    last = min(int(found[2]) if found[2] else size - 1, size - 1)
    if found[2] and int(found[2]) < first:
        return None
    return range(first, last + 1)


def _blocks(handle: IO[bytes], left: int = sys.maxsize) -> Iterator[bytes]:
    # The first block is asked for when every middleware is done. Django would keep the
    # database connection until the response is closed, which here can be an hour later.
    if not connection.in_atomic_block:
        connection.close()
    while left > 0 and (block := handle.read(min(BLOCK, left))):
        left -= len(block)
        yield block


class _Download(StreamingHttpResponse):
    """A file, or the rest of one, that gives its download slot back when it is closed."""

    def __init__(
        self,
        handle: IO[bytes],
        slot: IO[bytes],
        *,
        filename: str,
        size: int,
        etag: str,
        part: range | None = None,
    ) -> None:
        self._held = (handle, slot)
        sent = range(size) if part is None else part
        handle.seek(sent.start)
        super().__init__(
            _blocks(handle, len(sent)),
            status=200 if part is None else 206,
            content_type="application/zip" if filename.endswith(".zip") else "text/plain",
            headers={
                "Content-Length": str(len(sent)),
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Accept-Ranges": "bytes",
                "ETag": etag,
            },
        )
        if part is not None:
            self.headers["Content-Range"] = f"bytes {part.start}-{part.stop - 1}/{size}"

    def close(self) -> None:
        for held in self._held:
            held.close()
        super().close()


def _back() -> str:
    return reverse("haldus:export")


def _actor(request: HttpRequest) -> Any:
    user = admin_session.verified_administrator(request)
    if admin_session.administrator_actor(request) is None or user is None:
        raise Http404(NOT_HERE)
    return user


def _facts(request: HttpRequest) -> dict[str, Any]:
    return {
        "ip_address": client_ip(request),
        "user_agent": request.META.get("HTTP_USER_AGENT", ""),
    }


def _page(request: HttpRequest, *, reason: str = "", status: int = 200) -> HttpResponse:
    return render(
        request,
        "haldus/export.html",
        _context(
            request,
            SECTION,
            open=requests.open_request(),
            failed=requests.last_failed(),
            reason=reason,
            exports=[
                (
                    item,
                    [(part, content_of(part["name"])) for part in item.parts],
                    requests.outdated(item),
                )
                for item in requests.ready()
            ],
        ),
        status=status,
    )


@never_cache
@require_http_methods(["GET", "POST"])
def export_page(request: HttpRequest) -> HttpResponseBase:
    """The page; a POST asks for a new export."""
    from app.accounts.admin_views import ask_for_fresh_proof, take_unsaved_change

    _require(request, SECTION)
    if request.method == "GET":
        kept = take_unsaved_change(request) or {}
        return _page(request, reason=kept.get("reason", ""))
    if admin_session.needs_fresh_proof(request):
        return ask_for_fresh_proof(request, _back(), message=FRESH_TO_START, keep=["reason"])
    try:
        requests.ask(
            actor=_actor(request), reason=request.POST.get("reason", ""), **_facts(request)
        )
    except DomainError as refusal:
        messages.error(request, str(refusal))
        return _page(request, status=400)
    return HttpResponseRedirect(_back())


@never_cache
@require_http_methods(["GET"])
def download(request: HttpRequest, pk: Any, name: str) -> HttpResponseBase:
    """One file, or the rest of a broken download. Each request asks how fresh the proof is
    and leaves a row of its own."""
    from app.accounts.admin_session_views import reauthenticate_url

    _require(request, SECTION)
    item = get_object_or_404(ExportRequest, pk=pk)
    path = requests.file_of(item, name)
    if path is None:
        raise Http404(NOT_HERE)
    if admin_session.needs_fresh_proof(request):
        if _goes_on(request):
            # The browser would write the page a redirect leads to over what it already has.
            return HttpResponseForbidden()
        messages.info(request, FRESH_TO_DOWNLOAD)
        return HttpResponseRedirect(reauthenticate_url(_back()))
    actor = _actor(request)
    slot = slots.take()
    if slot is None:
        if _goes_on(request):
            return HttpResponse(status=503)
        messages.error(request, ALL_TAKEN)
        return HttpResponseRedirect(_back())
    try:
        handle = path.open("rb")
        found = os.fstat(handle.fileno())
        etag = f'"{found.st_mtime_ns:x}-{found.st_size:x}"'
        part = _asked_range(request, found.st_size, etag)
        if part is not None and not part:
            handle.close()
            slot.close()
            return HttpResponse(status=416, headers={"Content-Range": f"bytes */{found.st_size}"})
        requests.record_download(item, name, actor=actor, **_facts(request))
        return _Download(handle, slot, filename=name, size=found.st_size, etag=etag, part=part)
    except BaseException:
        slot.close()
        raise


@require_http_methods(["POST"])
def delete(request: HttpRequest, pk: Any) -> HttpResponse:
    _require(request, SECTION)
    item = get_object_or_404(ExportRequest, pk=pk)
    requests.delete(item, actor=_actor(request), **_facts(request))
    return HttpResponseRedirect(_back())
