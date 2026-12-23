"""Haldus → Süsteem ja õigused → Viirusekontroll (docs/adr/0270).

For a verified technical administrator, where a scanner is installed: the switch, the files the
background check locked, and the ones it could not check. The page never asks the scanner; it
reads what the worker recorded.

A file is named, and linked, only where this session's own reader may see its document. An
administrator who may not read the file still sees its type, its date and what was found, which
is what the decision stands on.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app.accounts import admin_session
from app.core.client_ip import client_ip
from app.core.errors import DomainError
from app.documents import file_scan
from app.documents.models import Document, DocumentVersion
from app.documents.scan_models import FileScan, FileScanDecision, FileScanState
from app.haldus.views import NOT_HERE, _context, _require

SECTION = "viirusekontroll"

#: The most rows one list shows; the counts above it are always whole.
SHOWN = 50


@dataclass(frozen=True)
class FileRow:
    name: str
    added: Any
    url: str = ""


@dataclass(frozen=True)
class ScanRow:
    scan: FileScan
    files: tuple[FileRow, ...]
    reason: str = ""


def _reason(detail: str) -> str:
    """Why a file could not be checked, in words."""
    if detail.startswith("Heuristics.Encrypted"):
        return "parooliga kaitstud"
    if detail.startswith("Heuristics.Limits") or "size limit" in detail:
        return "liiga suur või liiga keeruline"
    if detail.startswith("stored file"):
        return "faili ei saanud hoidlast lugeda"
    return "kontroll katkes"


def _rows(request: HttpRequest, scans: list[FileScan]) -> list[ScanRow]:
    versions: dict[str, list[DocumentVersion]] = {}
    for version in (
        DocumentVersion.objects.filter(
            sha256__in=[scan.sha256 for scan in scans], document__removed_at__isnull=True
        )
        .select_related("document")
        .order_by("created_at")
    ):
        versions.setdefault(version.sha256, []).append(version)
    documents = {v.document_id for group in versions.values() for v in group}
    seen = set(
        Document.objects.visible_to(request.user)
        .filter(pk__in=documents)
        .values_list("pk", flat=True)
    )

    def row(version: DocumentVersion) -> FileRow:
        if version.document_id in seen:
            url = reverse("documents:document_detail", args=[version.document_id])
            return FileRow(version.original_filename, version.created_at, url)
        _stem, dot, extension = version.original_filename.rpartition(".")
        return FileRow(f"Fail (.{extension.lower()})" if dot else "Fail", version.created_at)

    return [
        ScanRow(
            scan,
            tuple(row(v) for v in versions.get(scan.sha256, ())),
            _reason(scan.detail) if scan.state == FileScanState.UNCHECKED else "",
        )
        for scan in scans
    ]


def _oldest(state: str) -> list[FileScan]:
    return list(file_scan.undecided(state).order_by("scanned_at")[:SHOWN])


@never_cache
@require_http_methods(["GET"])
def file_scan_page(request: HttpRequest) -> HttpResponse:
    _require(request, SECTION)
    control = file_scan.control()
    return render(
        request,
        "haldus/file_scan.html",
        _context(
            request,
            SECTION,
            control=control,
            health=file_scan.health(),
            waiting=file_scan.waiting(control.started_at).count() if control.started_at else 0,
            found=_rows(
                request,
                list(file_scan.undecided(FileScanState.FOUND).order_by("scanned_at")[:SHOWN]),
            ),
            unchecked=_rows(
                request,
                list(file_scan.undecided(FileScanState.UNCHECKED).order_by("scanned_at")[:SHOWN]),
            ),
            decided=_rows(request, list(file_scan.decided_findings()[:SHOWN])),
        ),
    )


def _actor(request: HttpRequest) -> Any:
    user = admin_session.verified_administrator(request)
    if admin_session.administrator_actor(request) is None or user is None:
        raise Http404(NOT_HERE)
    return user


def _back() -> HttpResponseRedirect:
    return HttpResponseRedirect(reverse("haldus:file_scan"))


@require_http_methods(["POST"])
def switch(request: HttpRequest) -> HttpResponse:
    """Switch the background check on or off (`sees` = 1 or 0)."""
    _require(request, SECTION)
    on = request.POST.get("sees") == "1"
    file_scan.switch(on=on, actor=_actor(request))
    messages.success(
        request,
        "Viirusekontroll on sisse lülitatud." if on else "Viirusekontroll on välja lülitatud.",
    )
    return _back()


SAID = {
    FileScanDecision.ALLOWED: "Faili saab jälle avada.",
    FileScanDecision.KEPT: "Fail jääb lukku.",
    FileScanDecision.SEEN: "Märgitud vaadatuks.",
}


@require_http_methods(["POST"])
def decide(request: HttpRequest, pk: Any) -> HttpResponse:
    _require(request, SECTION)
    actor = _actor(request)
    scan = FileScan.objects.filter(pk=pk).first()
    if scan is None:
        raise Http404(NOT_HERE)
    decision = str(request.POST.get("otsus", "") or "")
    try:
        file_scan.decide(
            scan,
            decision=decision,
            actor=actor,
            ip_address=client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
        )
    except DomainError as refusal:
        messages.error(request, str(refusal))
    else:
        messages.success(request, SAID[FileScanDecision(decision)])
    return _back()
