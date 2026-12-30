"""Where an add-on module hangs its own entry on a core page, without the core importing it.

An add-on (`app.stats_chat`, docs/adr/0260) registers here from its `AppConfig.ready()`;
the core only reads the registry. With the add-on removed the registry is empty and the
page is what it was. Two kinds of entry: a link in the top menu, and a part of the nightly
maintenance step.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MenuLink:
    #: Also the page's `nav_active`, which marks the link current.
    key: str
    label: str
    url_name: str
    #: Whether this request's person sees the link; the add-on decides.
    visible: Callable[[Any], bool]


#: One part of `nightly_maintenance`: called with ``dry_run`` and ``now``, returns its count.
NightlyPart = Callable[..., int]
_NIGHTLY_PARTS: dict[str, NightlyPart] = {}


class OutsideUnavailable(Exception):
    """A nightly part could not read somebody else's server. Not a fault here: the step
    fails only when it has gone on for several nights (`app.core.nightly_outcome`)."""


def register_nightly_part(key: str, part: NightlyPart) -> None:
    """``key`` is the count's name in the step's outcome."""
    _NIGHTLY_PARTS[key] = part


def nightly_parts() -> tuple[tuple[str, NightlyPart], ...]:
    return tuple(_NIGHTLY_PARTS.items())


_MENU_LINKS: dict[str, MenuLink] = {}


def register_menu_link(link: MenuLink) -> None:
    _MENU_LINKS[link.key] = link


def menu_links(request: Any) -> list[MenuLink]:
    """The registered links this request may see; a link whose check fails is left out.

    Kept on the request: the search page asks before the menu does, and pays once.
    """
    kept: list[MenuLink] | None = getattr(request, "_menu_links", None)
    if kept is not None:
        return kept
    shown: list[MenuLink] = []
    for link in _MENU_LINKS.values():
        try:
            if link.visible(request):
                shown.append(link)
        except Exception:  # an add-on's failure never breaks the core page
            logger.exception("add-on menu link %s: visibility check failed", link.key)
            continue
    request._menu_links = shown
    return shown
