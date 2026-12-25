"""How many tiles on the statistics boards can still be answered.

    python manage.py check_board_tiles

Every tile is read as its owner, in a transaction the database holds to reading. The output is
counts only: no name, no question, no figure and no owner. Run after a release that changes a
read, a metric or a block (docs/adr/0281 §15).
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from django.core.management.base import BaseCommand
from django.db import OperationalError, connection, transaction
from django.utils import timezone

from app.core.statement_timeout import bounded_statement_timeout, timed_out
from app.reporting import board, board_reading, facts_cache
from app.reporting.models import BoardTile, BoardTileKind

_NAMES = {
    board_reading.GONE: "outdated",
    board_reading.WITHHELD: "withheld",
    board_reading.EMPTY: "empty",
    board_reading.TIMED_OUT: "too slow",
}


class Command(BaseCommand):
    help = "Read every tile as its owner and print how many can still be answered. Read only."

    def handle(self, *args: Any, **options: Any) -> None:
        today = timezone.localdate()
        found: Counter[tuple[str, str]] = Counter()
        for tile in BoardTile.objects.filter(person__is_active=True).select_related("person"):
            found[(tile.kind, self._state(tile, today))] += 1
        for kind in BoardTileKind.values:
            counts = {state: n for (each, state), n in sorted(found.items()) if each == kind}
            said = ", ".join(f"{state} {n}" for state, n in counts.items()) or "none"
            self.stdout.write(f"{kind}: {said}")

    def _state(self, tile: BoardTile, today: Any) -> str:
        period = board.settings_for(tile.person).period
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION READ ONLY")
                with (
                    facts_cache.reading_only(),
                    bounded_statement_timeout(board_reading.STATEMENT_TIMEOUT_MS),
                ):
                    reading = board_reading.read(tile, tile.person, period, today)
        except OperationalError as error:
            if not timed_out(error):
                raise
            return "too slow"
        return _NAMES.get(reading.note, "answered")
