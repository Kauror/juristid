"""What one person's «Minu statistika töölaud» holds, and every change to it (docs/adr/0281).

The rules of `view_choices` and `accounts.disclosures`, on the same grounds:

* **Whose board.** The person the request is signed in as. Every function takes that
  person and finds a tile among theirs, so an id of somebody else's tile is not found.
* **Bounded.** At most :data:`MAX_SMALL` small tiles and :data:`MAX_TILES` others, a key and
  filters from `app.reporting.board_blocks`, a view from `charts.VIEW_LABELS`, a width in
  thirds or :data:`SMALL`. Anything else is refused before a write.
* **Saved when it is changed.** There is no save button.

A change locks the person's settings row first, so two presses at once cannot make a
tile too many or two tiles with one place.

A board nobody has changed yet shows the person's own figures (:func:`first_tiles`). They are
not stored: opening the board writes nothing. The first change stores them, then itself.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from typing import Any

from django.db import transaction

from app.reporting import context as ctx
from app.reporting.board_blocks import BLOCKS, SMALL, SUGGESTIONS
from app.reporting.charts import VIEW_LABELS
from app.reporting.models import BoardSettings, BoardTile, BoardTileKind

#: The small tiles have a limit of their own: a number more costs the page next to nothing.
MAX_SMALL = 12
MAX_TILES = 12
WIDTHS = (SMALL, 1, 2, 3)
#: How many small tiles a person may choose to have in one row.
ROW_SIZES = (4, 5)
TITLE_LENGTH = 120

FULL_OF_SMALL = f"Väikesi arve mahub töölauale {MAX_SMALL}. Eemalda mõni, et teha ruumi."
FULL_OF_LARGE = f"Suuremaid plokke mahub töölauale {MAX_TILES}. Eemalda mõni, et teha ruumi."


class BoardFull(Exception):
    """No room for one more of that size; its text says of which. Nothing was written."""


@dataclass(frozen=True)
class SavedAnswer:
    """The «Küsi» answer a tile is made from; everything the tile keeps of it."""

    source: str
    asked_on: date
    how: str


class Refused(ValueError):
    """A value the board does not know. Nothing was written."""


def _is_small(tile: BoardTile) -> bool:
    return tile.width == SMALL


def _stored(person: Any) -> list[BoardTile]:
    """The person's tiles as they stand: the small ones first, each part in its saved order."""
    mine = BoardTile.objects.filter(person=person).order_by("position", "created_at")
    return sorted(mine, key=lambda each: not _is_small(each))


def _make_room(others: list[BoardTile], width: int) -> None:
    """Refuse one more tile of this width beside ``others`` when its part of the board is full."""
    small = width == SMALL
    if sum(_is_small(each) == small for each in others) >= (MAX_SMALL if small else MAX_TILES):
        raise BoardFull(FULL_OF_SMALL if small else FULL_OF_LARGE)


def is_number(tile: BoardTile) -> bool:
    """Whether the tile shows one number, so that it may be small."""
    block = BLOCKS.get(tile.key) if tile.kind != BoardTileKind.QUERY else None
    return block is not None and block.is_number


#: Makes the id of a tile of `first_tiles`, so that it is the same before and after it is stored.
_FIRST_TILES = uuid.UUID("5b0c7a0e-6a0f-4c55-9d0b-0f3c1f6f2a81")


def first_tiles(person: Any) -> list[BoardTile]:
    """What a board shows until its person changes it: every figure of their own, unsaved."""
    own = [block for block in BLOCKS.values() if block.is_own]
    return [
        BoardTile(
            pk=uuid.uuid5(_FIRST_TILES, f"{person.pk}:{block.key}"),
            person=person,
            kind=BoardTileKind.OWN,
            key=block.key,
            width=block.width,
            position=place,
        )
        for place, block in enumerate(own, start=1)
    ]


def tiles(person: Any) -> list[BoardTile]:
    mine = _stored(person)
    if mine or BoardSettings.objects.filter(person=person, started=True).exists():
        return mine
    return first_tiles(person)


def tile(person: Any, pk: uuid.UUID) -> BoardTile | None:
    """One tile of this person's board; somebody else's is not found."""
    return next((each for each in tiles(person) if each.pk == pk), None)


def settings_for(person: Any) -> BoardSettings:
    """The person's settings, or the defaults unsaved: opening the board writes nothing."""
    return BoardSettings.objects.filter(person=person).first() or BoardSettings(person=person)


@contextmanager
def _changing(person: Any) -> Iterator[BoardSettings]:
    with transaction.atomic():
        BoardSettings.objects.get_or_create(person=person)
        kept = BoardSettings.objects.select_for_update().get(person=person)
        if not kept.started:
            if not _stored(person):
                first = BoardTile.objects.bulk_create(first_tiles(person))
                for each in first:
                    if each.key in SUGGESTIONS:
                        _put_away(kept, each.key)
            kept.started = True
            kept.save(update_fields=["started", "updated_at"])
        yield kept


def add(
    person: Any,
    kind: str,
    key: str,
    recipe: Mapping[str, str],
    *,
    width: int = 1,
    view: str = "",
    title: str = "",
    period: str = "",
    answer: SavedAnswer | None = None,
) -> tuple[BoardTile, bool]:
    """The tile for this block and these filters, last on the board; and whether it is new.

    The caller has checked the key and the filters (`board_blocks.get`, `.recipe`). A block
    that already stands there under the same filters is that tile, not a second one; so is a
    table of a «Küsi» answer that was already added, whatever has been changed on it since.
    """
    source = answer.source if answer else ""
    with _changing(person) as kept:
        mine = _stored(person)
        for each in mine:
            same = (each.kind, each.key, each.recipe) == (kind, key, dict(recipe))
            if each.source == source and (source or same):
                return each, False
        _make_room(mine, width)
        if key in SUGGESTIONS and not recipe:
            # Added once, by whichever way: removed later, it is not suggested again.
            _put_away(kept, key)
        return (
            BoardTile.objects.create(
                person=person,
                kind=BoardTileKind(kind),
                key=key,
                recipe=dict(recipe),
                title=title[:TITLE_LENGTH],
                view=view if view in VIEW_LABELS else "",
                width=width,
                position=max((each.position for each in mine), default=0) + 1,
                period=period,
                source=source,
                asked_on=answer.asked_on if answer else None,
                how=answer.how if answer else "",
            ),
            True,
        )


def _put_away(kept: BoardSettings, key: str) -> None:
    if key not in kept.hidden_suggestions:
        kept.hidden_suggestions = [*kept.hidden_suggestions, key]
        kept.save(update_fields=["hidden_suggestions", "updated_at"])


def hide_suggestion(person: Any, key: str) -> None:
    if key not in SUGGESTIONS:
        raise Refused("suggestion")
    with _changing(person) as kept:
        _put_away(kept, key)


def show_suggestions(person: Any) -> None:
    with _changing(person) as kept:
        kept.hidden_suggestions = []
        kept.save(update_fields=["hidden_suggestions", "updated_at"])


def _save(person: Any, pk: uuid.UUID, **values: Any) -> bool:
    """Whether the tile is this person's and now holds ``values``. Inside `_changing`."""
    from django.utils import timezone

    changed = BoardTile.objects.filter(person=person, pk=pk).update(
        **values, updated_at=timezone.now()
    )
    return bool(changed)


def rename(person: Any, pk: uuid.UUID, title: str) -> bool:
    """A blank name is the block's own again."""
    title = " ".join(title.split())
    if len(title) > TITLE_LENGTH:
        raise Refused("title")
    with _changing(person):
        return _save(person, pk, title=title)


def _readable_width(person: Any, pk: uuid.UUID, width: str) -> int:
    if width not in {str(each) for each in WIDTHS}:
        raise Refused("width")
    found = tile(person, pk)
    if int(width) == SMALL and found is not None and not is_number(found):
        raise Refused("width")
    return int(width)


def _reorder(person: Any, order: list[BoardTile]) -> None:
    for place, each in enumerate(order, start=1):
        if each.position != place:
            _save(person, each.pk, position=place)


def resize(person: Any, pk: uuid.UUID, width: str) -> bool:
    """A tile made small is the last of the small ones; one no longer small, the first below."""
    wide = _readable_width(person, pk, width)
    with _changing(person):
        mine = _stored(person)
        held = next((each for each in mine if each.pk == pk), None)
        if held is None:
            return False
        if _is_small(held) != (wide == SMALL):
            rest = [each for each in mine if each.pk != pk]
            _make_room(rest, wide)
            rest.insert(sum(map(_is_small, rest)), held)
            _reorder(person, rest)
        return _save(person, pk, width=wide)


def set_row_size(person: Any, size: str) -> None:
    if size not in {str(each) for each in ROW_SIZES}:
        raise Refused("row")
    with _changing(person) as kept:
        kept.row_size = int(size)
        kept.save(update_fields=["row_size", "updated_at"])


def show_view(person: Any, pk: uuid.UUID, view: str) -> bool:
    if view not in VIEW_LABELS:
        raise Refused("view")
    with _changing(person):
        return _save(person, pk, view=view)


def set_tile_period(person: Any, pk: uuid.UUID, params: Mapping[str, str], today: date) -> bool:
    """The tile's own period, or the board's again. One it cannot show exactly is refused."""
    from app.reporting import tile_period

    found = tile(person, pk)
    if found is None:
        return False
    key = tile_period.chosen(params, today)
    periods = tile_period.of(found, person)
    if key is None or periods is None or (key and not periods.takes(key, today)):
        raise Refused("period")
    with _changing(person):
        return _save(person, pk, period=key)


def remove(person: Any, pk: uuid.UUID) -> bool:
    with _changing(person):
        deleted, _ = BoardTile.objects.filter(person=person, pk=pk).delete()
        return bool(deleted)


def move(person: Any, pk: uuid.UUID, step: str) -> bool:
    """One place earlier (``ette``) or later (``taha``); at the end it stays where it is.

    The small tiles and the ones below them each have their own ends.
    """
    if step not in ("ette", "taha"):
        raise Refused("step")
    with _changing(person):
        mine = _stored(person)
        at = next((index for index, each in enumerate(mine) if each.pk == pk), None)
        if at is None:
            return False
        to = at - 1 if step == "ette" else at + 1
        if 0 <= to < len(mine) and _is_small(mine[at]) == _is_small(mine[to]):
            mine[at], mine[to] = mine[to], mine[at]
        _reorder(person, mine)
        return True


def move_before(person: Any, pk: uuid.UUID, other: str, width: str = "") -> bool:
    """Put the tile where the one named by ``other`` stands, or last when that is "".

    ``width`` comes with a tile dragged to or from the small ones.
    """
    wide = _readable_width(person, pk, width) if width else None
    try:
        following = uuid.UUID(other) if other else None
    except ValueError as error:
        raise Refused("place") from error
    with _changing(person):
        mine = _stored(person)
        held = next((each for each in mine if each.pk == pk), None)
        rest = [each for each in mine if each.pk != pk]
        places = {each.pk: index for index, each in enumerate(rest)}
        if held is None or (following and following not in places):
            return False
        if wide is not None and _is_small(held) != (wide == SMALL):
            _make_room(rest, wide)
        rest.insert(places[following] if following else len(rest), held)
        _reorder(person, rest)
        if wide is not None:
            _save(person, pk, width=wide)
        return True


def set_period(person: Any, params: Mapping[str, str], today: date) -> None:
    """Keep the chosen period by its key; one that cannot be read is refused.

    A period Ülevaade cannot show (days before its first year) is refused as well: the
    board's tiles would answer for two different spans.
    """
    from app.reporting.selectors.sent_opinions import period_params

    period = ctx.readable_period(params, today)
    if period is None:
        raise Refused("period")
    if period_params(ctx.from_params(person, {ctx.PARAM_PERIOD: period.key}, today=today)) is None:
        raise Refused("period")
    with _changing(person) as kept:
        kept.period = period.key
        kept.save(update_fields=["period", "updated_at"])
