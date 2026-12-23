"""«Praegu avatud ka: Marko» — who else has this Teema open (docs/adr/0266).

An open Teema page says so every half minute (`static/js/also-open.js`); each
word is one entry of the database cache that expires on its own. There is no
table and no history: nothing here can answer «who opened this Teema last week»,
nothing is written to the change log, and nobody's entry outlives
`PRESENCE_SECONDS`.

Whether a person may open the Teema is asked before either half: an entry is
written only for somebody the route let in, and the names are read out only to
somebody it let in.

One person may have the Teema open more than once — two tabs, or the page being
left and the one opened after it, whose words can arrive in either order. So an
entry holds each open page with the moment it falls silent, and the person is
gone when the last of them is.
"""

from __future__ import annotations

import time
from typing import Any

from django.contrib.auth import get_user_model
from django.core.cache import cache

from app.accounts.naming import disambiguated_names
from app.accounts.selectors import department_workers

#: How long one word from an open page stands. Longer than the minute a browser
#: may hold back a hidden tab's timer, so a page behind another stays counted.
PRESENCE_SECONDS = 75

#: The most open pages of one Teema remembered for one person, and the longest
#: name a page may give itself: what a browser sends is never stored unbounded.
PAGES = 20
PAGE_LENGTH = 40

LABEL = "Praegu avatud ka:"


def _key(matter_pk: Any, user_pk: Any) -> str:
    return f"teema-avatud:{matter_pk}:{user_pk}"


def _other_pages(key: str, page: str, now: float) -> dict[str, float]:
    """The person's other open pages that have not fallen silent."""
    held = cache.get(key)
    if not isinstance(held, dict):
        return {}
    return {name: until for name, until in held.items() if name != page and until > now}


def note_open(matter_pk: Any, user: Any, page: str = "") -> None:
    key, now, page = _key(matter_pk, user.pk), time.time(), page[:PAGE_LENGTH]
    others = list(_other_pages(key, page, now).items())[1 - PAGES :]
    cache.set(key, dict([*others, (page, now + PRESENCE_SECONDS)]), timeout=PRESENCE_SECONDS)


def note_left(matter_pk: Any, user: Any, page: str = "") -> None:
    key, now = _key(matter_pk, user.pk), time.time()
    others = _other_pages(key, page[:PAGE_LENGTH], now)
    if others:
        cache.set(key, others, timeout=max(1, round(max(others.values()) - now)))
    else:
        cache.delete(key)


def also_open(matter_pk: Any, user: Any) -> list[str]:
    """The names of everybody else who has the Teema open, as the app names them."""
    others = list(
        get_user_model()
        .objects.filter(is_active=True)
        .exclude(pk=user.pk)
        .order_by("display_name", "pk")
    )
    found = cache.get_many([_key(matter_pk, person.pk) for person in others])
    here = [person for person in others if _key(matter_pk, person.pk) in found]
    if not here:
        return []
    labels = disambiguated_names([*department_workers(), *here])
    return [labels[person.pk] for person in here]


def also_open_line(matter_pk: Any, user: Any) -> str:
    names = also_open(matter_pk, user)
    return f"{LABEL} {', '.join(names)}" if names else ""
