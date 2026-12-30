"""``{% board_button "ulevaade-kuud" %}``: the pen with «Lisa enda statistika lauale» on a block.

The button carries the block's key and the filters the page is drawn under, never the period:
the board has its own (docs/adr/0281). A block that already stands on the board under those
filters has a filled pen, which leads there. A block that cannot stand on it (Haldus's data pages
use the same templates), or not under these filters, draws nothing.
"""

from __future__ import annotations

from typing import Any

from django import template
from django.urls import reverse

from app.documents import pending
from app.reporting import board, board_blocks
from app.reporting.models import BoardTileKind

register = template.Library()

_CACHE_ATTRIBUTE = "_board_tiles"

#: «2616,7 MB»: a number the catalogue counts in bytes, as a card and a tile print it.
register.filter("megabytes", pending.megabytes)


def _standing(request: Any) -> dict[Any, Any]:
    """The person's tiles by what they show, read once per page."""
    cached = getattr(request, _CACHE_ATTRIBUTE, None)
    if cached is None:
        cached = {
            (tile.kind, tile.key, frozenset(tile.recipe.items())): tile.pk
            for tile in board.tiles(request.user)
            if not tile.source
        }
        setattr(request, _CACHE_ATTRIBUTE, cached)
    return cached


@register.inclusion_tag("reporting/_board_button.html", takes_context=True)
def board_button(context: Any, key: str, *, card: bool = False) -> dict[str, Any]:
    """``card``: beside a number, which is a block only where the board has it as a number.

    «Arvamused tähtajaks» prints its number over its own chart; the chart has the button.
    """
    request = context.get("request")
    block = board_blocks.BLOCKS.get(key)
    if (
        card
        and block is not None
        and block.kind not in (board_blocks.CARD, board_blocks.COMPARISON)
    ):
        return {}
    if block is None or request is None or not request.user.is_authenticated:
        return {}
    if block.is_own:
        params = {}
    elif block.is_opinion:
        params = context["board_params"]
    else:
        params = context["reporting"].query_params()
    kind = BoardTileKind.OWN if block.is_own else BoardTileKind.BLOCK
    try:
        recipe = board_blocks.recipe(block, params)
    except board_blocks.UnknownBlock:
        return {}  # filters no tile can keep, such as an endless one in the address
    return {
        "key": key,
        "label": block.label,
        "fields": {"plokk": key, **recipe},
        "tile": _standing(request).get((kind.value, key, frozenset(recipe.items()))),
        "board_url": reverse("matters:my_board"),
        "csrf_token": context.get("csrf_token"),
    }
