"""«Minu statistika töölaud»: the page, one tile's figures, and every change (docs/adr/0281).

Every route is the signed-in person's own board: there is no parameter that names a person,
and a tile that is not theirs is a 404 like one that does not exist. The page itself reads no
figures. Each tile asks for its own after the page is drawn, one after another, so a slow
figure never holds up the page or the tiles before it. The tiles of the person's own figures
are one read, so the first of them brings the rest (`PARAM_TOGETHER`).

A change is a POST that answers 204 to `static/js/stat-board.js` and a redirect to anybody
else, so the board works without a script as well.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import OperationalError
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from app.accounts import disclosures
from app.core.decorators import viewer_for
from app.core.statement_timeout import bounded_statement_timeout, timed_out
from app.reporting import (
    board,
    board_blocks,
    board_reading,
    facts_cache,
    tile_period,
    view_choices,
)
from app.reporting import context as ctx
from app.reporting.charts import VIEW_LABELS
from app.reporting.models import BoardTile, BoardTileKind
from app.reporting.opinion_stats import FIRST_YEAR

#: What `static/js/stat-board.js` sends with a change it will draw itself.
SCRIPT_HEADER = "X-Toolaud"

ADD_GROUPS = (
    ("oma", "Minu statistika"),
    ("arvamused", "Ülevaade"),
    ("teemad", "Teemad"),
    ("tegevus", "Tegevus"),
)


#: The board's page: «Minu statistika» under Minu asjad (KO 26.12.2026, docs/adr/0281 §17).
BOARD = "matters:my_board"

#: The board with its settings shown: the pen (docs/adr/0281 §16).
PARAM_EDIT = "muuda"

#: The other tiles a tile's answer brings along.
PARAM_TOGETHER = "koos"


def _editing_url(tile: uuid.UUID | None = None, *, new: bool = False) -> str:
    """Back to the board from a change made on it: its settings stay open."""
    address = f"{reverse(BOARD)}?{PARAM_EDIT}=1"
    if new:
        address += f"&uus={tile}"
    return f"{address}#plokk-{tile}" if tile else address


def _is_own(tile: BoardTile) -> bool:
    block = board_blocks.BLOCKS.get(tile.key)
    return tile.kind != BoardTileKind.QUERY and block is not None and block.is_own


def _scripted(request: HttpRequest) -> bool:
    return request.headers.get(SCRIPT_HEADER) == "1"


def _label(tile: BoardTile) -> str:
    if tile.kind == BoardTileKind.QUERY:
        return str(tile.recipe.get("title") or "Tabel")
    block = board_blocks.BLOCKS.get(tile.key)
    return block.label if block else tile.key


@require_safe
@login_required
def moved(request: HttpRequest) -> HttpResponse:
    """The board's first address, on Statistika."""
    return redirect(_with_query(request, BOARD))


def _with_query(request: HttpRequest, route: str) -> str:
    query = request.GET.urlencode()
    return reverse(route) + (f"?{query}" if query else "")


@require_safe
@login_required
@never_cache
def show(request: HttpRequest) -> HttpResponse:
    if "periood" in request.GET or "naitaja" in request.GET:
        # A link kept from when one's own figures stood at this address.
        return redirect(_with_query(request, "matters:my_statistics"))
    today = timezone.localdate()
    settings = board.settings_for(request.user)
    context = ctx.from_params(viewer_for(request), {ctx.PARAM_PERIOD: settings.period}, today=today)
    tiles = board.tiles(request.user)
    small = sum(tile.width == board_blocks.SMALL for tile in tiles)
    own = [tile.pk for tile in tiles if _is_own(tile)]
    standing = {tile.key for tile in tiles if not tile.recipe and not tile.source}
    offered = board_blocks.offered(context)
    may_suggest = {block.key for block in offered} & set(board_blocks.SUGGESTIONS) - standing
    hidden = may_suggest & set(settings.hidden_suggestions)
    return render(
        request,
        "reporting/board.html",
        {
            "nav_active": "minu_asjad",
            "period_bar": _period_bar(context),
            # An empty board has nothing to show but what can be added to it.
            "editing": request.GET.get(PARAM_EDIT) == "1" or not tiles,
            "row_size": settings.row_size,
            "row_sizes": board.ROW_SIZES,
            "tiles": [
                {
                    "tile": tile,
                    "is_number": board.is_number(tile),
                    # The small ones and those below them each have a first and a last.
                    "first": place in (0, small),
                    "last": place in (small - 1, len(tiles) - 1),
                    "label": _label(tile),
                    "title": tile.title or _label(tile),
                    "period": tile_period.menu(tile, request.user, today),
                    "brings": own[1:] if own[:1] == [tile.pk] else [],
                    "is_brought": tile.pk in own[1:],
                }
                for place, tile in enumerate(tiles)
            ],
            "suggestions": [
                {"key": key, "name": name, "rows": not board_blocks.BLOCKS[key].is_own}
                for key, name in board_blocks.SUGGESTIONS.items()
                if key in may_suggest - hidden
            ],
            "suggestions_open": disclosures.is_open(request, "reporting.board_suggestions"),
            "suggestions_hidden": bool(hidden),
            "new_tile": request.GET.get("uus", ""),
            "add_groups": [
                {
                    "label": label,
                    "blocks": [
                        {"block": block, "standing": block.key in standing}
                        for block in offered
                        if block.tab == tab
                    ],
                }
                for tab, label in ADD_GROUPS
            ],
        },
    )


def _period_bar(context: ctx.ReportingContext) -> dict[str, Any]:
    """The choices of the bar on the other tabs (ADR 0261), as buttons that save one."""
    period = context.period
    quick = ctx.period_options(context.today)
    named = {option.key for option in quick}
    chosen = period.key not in named and not period.key.isdigit()
    return {
        "quick": [
            {"key": each.key, "label": each.label, "active": each.key == period.key}
            for each in quick
        ],
        "years": [
            {"key": str(year), "active": period.key == str(year)}
            for year in range(context.today.year, FIRST_YEAR - 1, -1)
        ],
        "year": period.key if period.key.isdigit() else "",
        "chosen": period if chosen else None,
        "first_day": f"{FIRST_YEAR}-01-01",
        "last_day": context.today.isoformat(),
    }


@require_safe
@login_required
@never_cache
def tile_body(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    """One tile's figures, read now. A read over the limit says so and can be asked again."""
    tile = board.tile(request.user, pk)
    if tile is None:
        raise Http404("Tundmatu plokk.")
    asked = set(request.GET.getlist(PARAM_TOGETHER))
    brought = [
        each
        for each in (board.tiles(request.user) if asked and _is_own(tile) else ())
        if str(each.pk) in asked and each.pk != tile.pk and _is_own(each)
    ]
    period = board.settings_for(request.user).period
    now = timezone.localtime()
    try:
        # The drawing happens inside as well: what it still has to look up is bounded too.
        with (
            facts_cache.reading_only(),
            bounded_statement_timeout(board_reading.STATEMENT_TIMEOUT_MS),
        ):
            person, today = viewer_for(request), timezone.localdate()
            own = board_reading.own_figures([tile, *brought], person, period, today)
            drawn = [
                _draw(
                    request,
                    each,
                    board_reading.read(each, person, period, today, own),
                    now,
                    brought=each is not tile,
                )
                for each in (tile, *brought)
            ]
            return HttpResponse("".join(drawn))
    except OperationalError as error:
        if not timed_out(error):
            raise
    late = board_reading.Reading(note=board_reading.TIMED_OUT)
    return HttpResponse(
        "".join(
            _draw(request, each, late, now, slow=True, brought=each is not tile)
            for each in (tile, *brought)
        )
    )


def _draw(
    request: HttpRequest,
    tile: BoardTile,
    reading: Any,
    now: Any,
    *,
    slow: bool = False,
    brought: bool = False,
) -> str:
    heading = f"plokk-{tile.pk}-nimi"
    return render_to_string(
        "reporting/_board_tile_body.html",
        {
            **reading.data,
            "tile": tile,
            "reading": reading,
            "hid": heading,
            "label_id": heading,
            "anchor": f"plokk-{tile.pk}",
            "slow": slow,
            "brought": brought,
            "now": now,
        },
        request=request,
    )


@require_safe
@login_required
@never_cache
def suggestions(request: HttpRequest) -> HttpResponse:
    """The figures of the suggestions named in ``plokk``, for the row the page has drawn."""
    keys = [key for key in request.GET.getlist("plokk") if key in board_blocks.SUGGESTIONS]
    context = ctx.from_params(viewer_for(request), {})
    keys = [key for key in keys if board_blocks.may_add(board_blocks.BLOCKS[key], context)]
    try:
        with (
            facts_cache.reading_only(),
            bounded_statement_timeout(board_reading.STATEMENT_TIMEOUT_MS),
        ):
            found = board_reading.suggested_figures(
                viewer_for(request),
                keys,
                board.settings_for(request.user).period,
                timezone.localdate(),
            )
    except OperationalError as error:
        if not timed_out(error):
            raise
        found = {}  # the row still offers each one, without its figure
    return render(request, "reporting/_board_suggested.html", {"found": found})


# ---------------------------------------------------------------------------
# Changes
# ---------------------------------------------------------------------------


@login_required
@require_POST
def add(request: HttpRequest) -> HttpResponse:
    """«Lisa enda statistika lauale» on a block, and a choice in the board's «Lisa plokk»."""
    params = {key: str(value) for key, value in request.POST.items()}
    try:
        block = board_blocks.get(params.get("plokk", ""))
        recipe = board_blocks.recipe(block, params)
    except board_blocks.UnknownBlock:
        return HttpResponseBadRequest("Tundmatu plokk.")
    # A suggestion is added under the name it was offered by.
    offered_as = board_blocks.SUGGESTIONS if "soovitus" in request.GET else {}
    name = offered_as.get(block.key, block.label)
    context = ctx.from_params(viewer_for(request), recipe)
    if context.owner_unreadable or not board_blocks.may_add(block, context):
        return HttpResponseBadRequest("Tundmatu plokk.")
    return added(
        request,
        lambda: board.add(
            request.user,
            BoardTileKind.OWN if block.is_own else BoardTileKind.BLOCK,
            block.key,
            recipe,
            width=block.width,
            # It opens as the person already keeps the block on its own page.
            view=view_choices.stored(request).get(block.key, ""),
            title=name if name != block.label else "",
        ),
    )


def added(request: HttpRequest, make: Callable[[], tuple[BoardTile, bool]]) -> HttpResponse:
    """The answer to a press of «Lisa enda statistika lauale», wherever the button stands."""
    try:
        tile, _new = make()
    except board.BoardFull as full:
        return _no_room(request, full)
    if _scripted(request):
        return HttpResponse(status=204)
    return redirect(_editing_url(tile.pk, new=True))


def _no_room(request: HttpRequest, full: board.BoardFull) -> HttpResponse:
    """The sentence of the full part; without a script on top of the page, where it is seen."""
    if _scripted(request):
        return HttpResponse(str(full), status=409, content_type="text/plain")
    messages.error(request, str(full))
    return redirect(_editing_url())


def _change(request: HttpRequest, pk: uuid.UUID, apply: Callable[[], bool]) -> HttpResponse:
    try:
        found = apply()
    except board.Refused:
        return HttpResponseBadRequest("Tundmatu valik.")
    except board.BoardFull as full:
        return _no_room(request, full)
    if not found:
        raise Http404("Tundmatu plokk.")
    if _scripted(request):
        return HttpResponse(status=204)
    return redirect(_editing_url(pk))


@login_required
@require_POST
def rename(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    title = str(request.POST.get("nimi", ""))
    return _change(request, pk, lambda: board.rename(request.user, pk, title))


@login_required
@require_POST
def resize(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    width = str(request.POST.get("laius", ""))
    return _change(request, pk, lambda: board.resize(request.user, pk, width))


@login_required
@require_POST
def set_row_size(request: HttpRequest) -> HttpResponse:
    """How many small tiles stand in one row."""
    try:
        board.set_row_size(request.user, str(request.POST.get("reas", "")))
    except board.Refused:
        return HttpResponseBadRequest("Tundmatu valik.")
    if _scripted(request):
        return HttpResponse(status=204)
    return redirect(_editing_url())


@login_required
@require_POST
def move(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    """One step up or down from the menu, or to the place the tile was dragged to."""
    if "enne" in request.POST:
        other = str(request.POST["enne"])
        width = str(request.POST.get("laius", ""))
        return _change(request, pk, lambda: board.move_before(request.user, pk, other, width))
    step = str(request.POST.get("suund", ""))
    return _change(request, pk, lambda: board.move(request.user, pk, step))


@login_required
@require_POST
def show_view(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    """The tile's own view, saved by `static/js/stat-views.js`; the block's page keeps its own."""
    view = str(request.POST.get("view", ""))
    if view not in VIEW_LABELS:
        return HttpResponseBadRequest("Tundmatu vaade.")
    if not board.show_view(request.user, pk, view):
        raise Http404("Tundmatu plokk.")
    return HttpResponse(status=204)


@login_required
@require_POST
def tile_period_view(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    """«Järgi töölaua perioodi» or one of the tile's own periods."""
    params = {key: str(value) for key, value in request.POST.items()}
    today = timezone.localdate()
    return _change(request, pk, lambda: board.set_tile_period(request.user, pk, params, today))


@login_required
@require_POST
def remove(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    return _change(request, pk, lambda: board.remove(request.user, pk))


@login_required
@require_POST
def set_period(request: HttpRequest) -> HttpResponse:
    params = {key: str(value) for key, value in request.POST.items()}
    try:
        board.set_period(request.user, params, timezone.localdate())
    except board.Refused:
        return HttpResponseBadRequest("Tundmatu periood.")
    # The one change that can be made without the pen: the page stays as it was.
    return redirect(_editing_url() if params.get(PARAM_EDIT) else BOARD)


@login_required
@require_POST
def hide_suggestion(request: HttpRequest) -> HttpResponse:
    try:
        board.hide_suggestion(request.user, str(request.POST.get("plokk", "")))
    except board.Refused:
        return HttpResponseBadRequest("Tundmatu soovitus.")
    if _scripted(request):
        return HttpResponse(status=204)
    return redirect(_editing_url())


@login_required
@require_POST
def show_suggestions(request: HttpRequest) -> HttpResponse:
    board.show_suggestions(request.user)
    return redirect(_editing_url())
