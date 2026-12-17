"""«Tuntud ka kui» — a Teema's popular names, one rule for every writer.

The edit page and the AI data step (`import_teema_aliases`) both write
`Matter.aliases`, and both go through this normalisation, so the same name
typed twice in two spellings of whitespace or case is one name, wherever it
came from.
"""

from __future__ import annotations

from collections.abc import Iterable

#: How many popular names a Teema may carry.
MAX_ALIASES = 12
#: The column's own length (`Matter.aliases` is ``CharField(max_length=80)``).
ALIAS_MAX_LENGTH = 80

TOO_MANY_ALIASES = f"Kuni {MAX_ALIASES} nime."
ALIAS_TOO_LONG = f"Nimi võib olla kuni {ALIAS_MAX_LENGTH} märki."


def clean_alias(value: str) -> str:
    """One name: trimmed, inner whitespace collapsed to single spaces."""
    return " ".join((value or "").split())


def normalize_aliases(values: Iterable[str]) -> list[str]:
    """The names in order, cleaned, without empties or case-insensitive repeats.

    Neither caps the count nor the length: refusing is the caller's decision
    (the form says so, the import skips), not something done silently here.
    """
    seen: set[str] = set()
    names: list[str] = []
    for value in values:
        name = clean_alias(value)
        key = name.casefold()
        if not name or key in seen:
            continue
        seen.add(key)
        names.append(name)
    return names


def split_alias_text(text: str) -> list[str]:
    """What the textarea holds — one name per line — as a list of names."""
    return normalize_aliases((text or "").splitlines())


def alias_problem(names: list[str]) -> str | None:
    """The first rule the names break, in the page's words, or ``None``."""
    if len(names) > MAX_ALIASES:
        return TOO_MANY_ALIASES
    if any(len(name) > ALIAS_MAX_LENGTH for name in names):
        return ALIAS_TOO_LONG
    return None
