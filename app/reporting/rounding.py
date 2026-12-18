"""One rounding rule for the figures a person reads on Statistika (A-03).

Python's ``round`` rounds a half to the even neighbour, so a median of 18.5
days read «18 p» in the tables while the tile, through Django's
``floatformat``, read «19 p» for the same Teemad. Every human-facing whole
number or one-decimal label on the page now goes through here, and rounds a
half up, the way a reader and ``floatformat`` both expect: 18.5 → 19,
19.5 → 20, 12.5 % → 13 %, 62.5 % → 63 %.

Only the label is rounded. The exact value a figure was worked out from (a
median of 18.5, a share of 62.5) stays as it is wherever it is kept, and chart
geometry (bar widths and heights to two decimals) is not a label and does not
come here.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal


def _decimal(value: float) -> Decimal:
    # Through ``str`` so that 0.1 + 0.2 style binary noise does not move a half:
    # ``str`` gives the shortest decimal that reads back as the same float.
    return Decimal(str(value))


def whole(value: float) -> int:
    """``value`` to the nearest whole number, a half rounded away from zero."""
    return int(_decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def one_decimal(value: float) -> str:
    """``value`` to one decimal, a half rounded away from zero, with a point."""
    return str(_decimal(value).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def percent(part: int, total: int) -> int:
    """``part`` of ``total`` as a whole percentage, a half rounded up.

    Worked out in integers, so 1 of 8 is exactly 12.5 and shows as 13.
    ``total`` must be positive; the caller decides what an empty total shows.
    """
    if total <= 0:
        raise ValueError("percent() needs a positive total")
    return (200 * part + total) // (2 * total)


def one_decimal_percent(part: int, total: int) -> str:
    """``part`` of ``total`` as a percentage to one decimal, with a point.

    Worked out in integers like ``percent``: 1 of 16 is exactly 6.25 and shows
    as 6.3, where ``one_decimal(1 / 16 * 100)`` could meet binary noise first
    (23 of 80 is 28.749999… as a float). ``total`` must be positive.
    """
    if total <= 0:
        raise ValueError("one_decimal_percent() needs a positive total")
    tenths = (2000 * part + total) // (2 * total)
    return f"{tenths // 10}.{tenths % 10}"
