"""Statistika → «Küsi»: the box, the conversation, the person's history, and the Haldus page
(docs/adr/0260 §2–§5).

Every route is a 404 for anybody who may not ask, and for everybody while the module is
off (`access.require_ask`). A question is a POST that answers with a redirect to the
conversation (post/redirect/get), so a reload never asks again. The Haldus page is the
technical administrator's, behind the same predicate as «AI kasutus», and exists only
while the module is on.
"""

from __future__ import annotations

import csv
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from app.core.decorators import viewer_for
from app.core.errors import DomainError
from app.mcp_server import saved_reads
from app.reporting import board, board_blocks, board_views, table_present
from app.reporting import context as ctx
from app.stats_chat import access, admin, background, present, services, sources
from app.stats_chat.enums import Audience, Feedback, QuestionStatus
from app.stats_chat.models import DAILY_LIMIT_MAX, NOTE_MAX, QUESTION_MAX, Question

PARAM_CONVERSATION = "vestlus"
SECTION = "kusi_andmetelt"
HISTORY_SIZE = 30


def _conversation_url(conversation: Any) -> str:
    return reverse("stats_chat:ask") + "?" + urlencode({PARAM_CONVERSATION: str(conversation)})


def _statistika_tabs() -> list[dict[str, Any]]:
    """Statistika's own tabs; «Küsi» itself is added by the strip's add-on hook."""
    from app.reporting.views import TABS

    return [
        {"key": key, "label": label, "url": reverse(route), "active": False}
        for key, label, route in TABS
    ]


def _asker(request: HttpRequest) -> Any:
    """The signed-in person (`require_ask` has already refused anybody else)."""
    return request.user


def _to_send_again(question: Question) -> str:
    """The question for the box again: a limit refused it, or its answer failed."""
    again = (QuestionStatus.REFUSED, QuestionStatus.FAILED)
    return question.text if question.status in again else ""


def _turn(
    request: HttpRequest,
    question: Question,
    pinned: dict[str, Any],
    reader: sources.Reader,
    *,
    technical: bool = False,
) -> dict[str, Any]:
    """One question as the page draws it: the card, each table as read, and — for a
    technical administrator only — the tool steps (owner, 16.12.2026: the user does not
    need the technical working)."""
    card = sources.shown(question.card, reader)
    card["paragraphs"] = sources.paragraphs(card)
    card["sources"] = [present.source(row) for row in card.get("sources") or []]
    card["unread_title"] = present.UNREAD
    tables = [
        table_present.table_view(table, index)
        for index, table in enumerate(card.get("tables") or [], start=1)
    ]
    for table, view in zip(card.get("tables") or [], tables, strict=True):
        view["tile"] = pinned.get(_source(question, view["index"]))
        if view["tile"] is None:
            draft = _draft(question, table)
            view["may_pin"] = draft is not None and _offered(request, draft)
    answer = present.answer_html(str(card.get("answer") or ""))
    elapsed = max(0, int((timezone.now() - question.created_at).total_seconds()))
    said = str(card.get("answer") or "")
    # A mark about a sentence that is gone would tell a piece of it.
    unverified = [
        mark for mark in question.unverified or [] if not card.get("gone") or str(mark) in said
    ]
    if not technical:
        return {
            "question": question,
            "card": card,
            "answer": answer,
            "tables": tables,
            "steps": None,
            "elapsed": elapsed,
            "unverified": unverified,
        }
    steps = [
        {
            "number": number,
            "tool": step.get("tool"),
            "arguments": ", ".join(
                f"{key}={value}"
                for key, value in (step.get("arguments") or {}).items()
                if value not in (None, "", [], {})
            ),
            "outcome": step.get("outcome"),
            "error": step.get("error"),
            "duration_ms": step.get("duration_ms"),
        }
        for number, step in enumerate(question.steps or [], start=1)
    ]
    return {
        "question": question,
        "card": card,
        "answer": answer,
        "tables": tables,
        "steps": steps,
        "elapsed": elapsed,
        "unverified": unverified,
    }


@never_cache
@login_required
@require_GET
def ask_page(request: HttpRequest) -> HttpResponse:
    from app.haldus.sections import may_open_system

    access.require_ask(request.user)
    services.settle_broken()
    technical = may_open_system(request)
    turns = services.conversation_of(request.user, request.GET.get(PARAM_CONVERSATION))
    history = list(
        Question.objects.filter(user=_asker(request), turn=1)
        .exclude(conversation__in=[t.conversation for t in turns[:1]])
        .order_by("-created_at")[:HISTORY_SIZE]
    )
    pinned = {tile.source: tile.pk for tile in board.tiles(request.user) if tile.source}
    reader = sources.Reader(request.user)
    unanswered = _to_send_again(turns[-1]) if turns else ""
    return render(
        request,
        "stats_chat/ask.html",
        {
            "turns": [_turn(request, q, pinned, reader, technical=technical) for q in turns],
            "technical": technical,
            "conversation": turns[0].conversation if turns else "",
            "running": any(t.status == QuestionStatus.RUNNING for t in turns),
            "history": history,
            "question_max": QUESTION_MAX,
            # «Küsi andmetelt: …» from the search page: the question typed there,
            # to be sent or changed; nothing is asked until it is.
            "prefill": (request.GET.get("kysimus") or unanswered)[:QUESTION_MAX],
            "note_max": NOTE_MAX,
            "tab_links": _statistika_tabs(),
            "nav_active": "statistika",
            "feedback": Feedback,
        },
    )


@never_cache
@login_required
@require_POST
def ask_post(request: HttpRequest) -> HttpResponse:
    access.require_ask(request.user)
    conversation = request.POST.get(PARAM_CONVERSATION) or None
    try:
        question = background.start(
            request.user, request.POST.get("kysimus", ""), conversation, request
        )
    except DomainError as error:
        messages.error(request, str(error))
        return HttpResponseRedirect(
            _conversation_url(conversation) if conversation else reverse("stats_chat:ask")
        )
    return HttpResponseRedirect(_conversation_url(question.conversation) + f"#k-{question.pk}")


@never_cache
@login_required
@require_GET
def state(request: HttpRequest, pk: Any) -> HttpResponse:
    """What the waiting card asks: nothing to change yet (204), or the answer and the box."""
    from app.haldus.sections import may_open_system

    access.require_ask(request.user)
    services.settle_broken()
    question = Question.objects.filter(pk=pk, user=_asker(request)).first()
    if question is None:
        raise Http404(access.NOT_HERE)
    if question.status == QuestionStatus.RUNNING:
        return HttpResponse(status=204)
    pinned = {tile.source: tile.pk for tile in board.tiles(request.user) if tile.source}
    return render(
        request,
        "stats_chat/_state.html",
        {
            "turn": _turn(
                request,
                question,
                pinned,
                sources.Reader(request.user),
                technical=may_open_system(request),
            ),
            "turns": [question],
            "conversation": question.conversation,
            "prefill": _to_send_again(question),
            "question_max": QUESTION_MAX,
            "note_max": NOTE_MAX,
            "feedback": Feedback,
        },
    )


@never_cache
@login_required
@require_POST
def feedback(request: HttpRequest, pk: Any) -> HttpResponse:
    access.require_ask(request.user)
    try:
        question = services.give_feedback(
            request.user, pk, request.POST.get("hinnang", ""), request.POST.get("markus", "")
        )
    except DomainError as error:
        messages.error(request, str(error))
        return HttpResponseRedirect(reverse("stats_chat:ask"))
    messages.success(request, "Aitäh, tagasiside on salvestatud.")
    return HttpResponseRedirect(_conversation_url(question.conversation) + f"#k-{question.pk}")


def _own_answer(request: HttpRequest, pk: Any) -> tuple[Question, list[dict[str, Any]]]:
    """The asker's own answered question and its tables, or 404."""
    access.require_ask(request.user)
    question = Question.objects.filter(pk=pk, user=_asker(request)).first()
    if question is None:
        raise Http404(access.NOT_HERE)
    return question, list((question.card or {}).get("tables") or [])


def _own_table(request: HttpRequest, pk: Any, index: int) -> dict[str, Any]:
    _, tables = _own_answer(request, pk)
    if not 1 <= index <= len(tables):
        raise Http404(access.NOT_HERE)
    return tables[index - 1]


@never_cache
@login_required
@require_GET
def table_csv(request: HttpRequest, pk: Any, index: int) -> HttpResponse:
    """One card table as CSV: the person's own question only, the cells as stored."""
    from app.audit.access import record_export
    from app.core.csv_safety import csv_safe_row
    from app.core.http import content_disposition

    table = _own_table(request, pk, index)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response.write("﻿")
    writer = csv.writer(response, delimiter=";")
    writer.writerow(csv_safe_row(list(table.get("headers") or [])))
    for row in table.get("rows") or []:
        writer.writerow(csv_safe_row(["" if cell is None else cell for cell in row]))
    response["Content-Disposition"] = content_disposition("attachment", f"kusi-{index}.csv")
    record_export(
        request,
        export="stats_chat.table",
        file_format="csv",
        rows=len(table.get("rows") or []),
        params=None,
    )
    return response


@never_cache
@login_required
@require_GET
def table_xlsx(request: HttpRequest, pk: Any, index: int) -> HttpResponse:
    """One card table as an Excel workbook, read as the page reads it (`table_present`)."""
    from app.audit.access import record_export
    from app.core import xlsx_safety as xs

    table = _own_table(request, pk, index)
    book = xs.new_workbook()
    rows = _table_sheet(book, table, "Tabel")
    response = xs.workbook_response(book, f"kusi-tabel-{index}.xlsx")
    record_export(request, export="stats_chat.table", file_format="xlsx", rows=rows, params=None)
    return response


@never_cache
@login_required
@require_GET
def answer_xlsx(request: HttpRequest, pk: Any) -> HttpResponse:
    """The whole answer as one workbook: «Vastus» (question, answer, how it was counted),
    then one sheet per table."""
    from app.audit.access import record_export
    from app.core import xlsx_safety as xs

    question, tables = _own_answer(request, pk)
    if question.status != QuestionStatus.ANSWERED:
        raise Http404(access.NOT_HERE)
    card = sources.shown(question.card, sources.Reader(request.user))
    book = xs.new_workbook()
    asked = timezone.localtime(question.created_at).strftime("%d.%m.%Y %H:%M")
    xs.info_sheet(
        book,
        "Vastus",
        [
            f"Küsimus: {question.text}",
            f"Vastus: {card.get('answer') or ''}",
            *present.source_lines(card),
            *([str(card["disclaimer"])] if card.get("disclaimer") else []),
            *([f"Kuidas arvutati: {card['definition']}"] if card.get("definition") else []),
            f"Küsitud {asked}. Allikas: eelnõude töölaud, Eesti Kaubandus-Tööstuskoda.",
        ],
    )
    rows = 0
    for index, table in enumerate(tables, start=1):
        rows += _table_sheet(book, table, f"{index} {table.get('title') or 'Tabel'}")
    response = xs.workbook_response(book, "kusi-vastus.xlsx")
    record_export(request, export="stats_chat.answer", file_format="xlsx", rows=rows, params=None)
    return response


def _draft(question: Question, table: dict[str, Any]) -> saved_reads.Draft | None:
    """What a tile of one table would keep, from the question as it is stored; None where the
    table cannot be repeated, or its block may not be shown to anybody now."""
    call = table.get("call")
    steps = list(question.steps or [])
    if question.status != QuestionStatus.ANSWERED:
        return None
    if not isinstance(call, int) or not 1 <= call <= len(steps):
        return None
    asked_on = timezone.localdate(question.created_at)
    return saved_reads.draft(table, steps[call - 1], asked_on, timezone.localdate())


def _source(question: Question, index: int) -> str:
    return f"{question.pk}:{index}"


@never_cache
@login_required
@require_POST
def pin(request: HttpRequest, pk: Any, index: int) -> HttpResponse:
    """«Lisa enda statistika lauale» on a table of the asker's own answer (docs/adr/0281 §13).

    The request names the question and the table and nothing else: the read, its arguments
    and the columns come from the stored question.
    """
    question, _ = _own_answer(request, pk)
    table = _own_table(request, pk, index)
    draft = _draft(question, table)
    if draft is None or not _offered(request, draft):
        raise Http404(access.NOT_HERE)
    answer = board.SavedAnswer(
        source=_source(question, index),
        asked_on=timezone.localdate(question.created_at),
        how=str((question.card or {}).get("definition") or ""),
    )
    return board_views.added(
        request,
        lambda: board.add(
            request.user,
            draft.kind,
            draft.key,
            draft.recipe,
            width=draft.width,
            title=draft.title,
            period=draft.period,
            answer=answer,
        ),
    )


def _offered(request: HttpRequest, draft: saved_reads.Draft) -> bool:
    block = board_blocks.BLOCKS.get(draft.key)
    if block is None:
        return True
    return board_blocks.may_add(block, ctx.from_params(viewer_for(request), draft.recipe))


def _table_sheet(book: Any, table: dict[str, Any], title: str) -> int:
    from app.core import xlsx_safety as xs

    kinds = table_present.kinds(table)
    headers = list(table.get("headers") or [])
    writer = xs.SheetWriter(
        book,
        title,
        [
            xs.Column(
                h,
                width=14 if i < len(kinds) and kinds[i] != table_present.TEXT else 40,
                wrap=i < len(kinds) and kinds[i] == table_present.TEXT,
            )
            for i, h in enumerate(headers)
        ],
    )
    for row in table.get("rows") or []:
        writer.append(
            [
                table_present.cell_value(c, kinds[i] if i < len(kinds) else table_present.TEXT)
                for i, c in enumerate(row)
            ]
        )
    writer.finish()
    return writer.rows


# -- Haldus ------------------------------------------------------------------------------


def _admin_actor(request: HttpRequest) -> Any:
    from app.accounts import admin_session

    if admin_session.administrator_actor(request) is None:
        raise Http404(access.NOT_HERE)
    user = admin_session.verified_administrator(request)
    if user is None:
        raise Http404(access.NOT_HERE)
    return user


@never_cache
@require_GET
def admin_page(request: HttpRequest) -> HttpResponse:
    from app.accounts.models import User
    from app.haldus.views import _context, _require

    _require(request, SECTION)
    return render(
        request,
        "stats_chat/admin.html",
        _context(
            request,
            SECTION,
            **admin.overview(),
            audiences=Audience.choices,
            users=list(User.objects.filter(is_active=True).order_by("display_name")),
            daily_max=DAILY_LIMIT_MAX,
            cap_max=admin.CAP_MAX,
        ),
    )


@never_cache
@require_http_methods(["POST"])
def admin_save(request: HttpRequest) -> HttpResponse:
    from app.accounts.models import User
    from app.haldus.views import _require

    _require(request, SECTION)
    actor = _admin_actor(request)
    try:
        try:
            daily = int(request.POST.get("paevas", "") or 0)
        except ValueError as error:
            raise DomainError(admin.BAD_DAILY) from error
        ids = [v for v in request.POST.getlist("inimesed") if v]
        people = list(User.objects.filter(pk__in=ids, is_active=True))
        if len(people) != len(set(ids)):
            raise DomainError("Mõnda valitud inimest ei leitud.")
        cap: Decimal = admin.parse_cap(request.POST.get("kulupiir", ""))
        admin.update(
            audience=request.POST.get("kes", ""),
            people=people,
            daily_limit=daily,
            monthly_cap_eur=cap,
            actor=actor,
        )
        messages.success(request, "«Küsi andmetelt» seaded salvestati.")
    except DomainError as refusal:
        messages.error(request, str(refusal))
    return HttpResponseRedirect(reverse("stats_chat:admin"))
