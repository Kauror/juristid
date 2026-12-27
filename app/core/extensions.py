"""Where an add-on module hangs its own entry on a core page, without the core importing it.

An add-on (`app.stats_chat`, docs/adr/0260) registers here from its `AppConfig.ready()`;
the core only reads the registry. With the add-on removed the registry is empty and the
page is what it was. Two kinds of entry: a tab on the Statistika strip, and a part of the
nightly maintenance step.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Tab:
    key: str
    label: str
    url_name: str
    #: Whether this request's person sees the tab; the add-on decides.
    visible: Callable[[Any], bool]


#: Parts of `nightly_maintenance` by the name of the count each reports; called with
#: ``dry_run`` and ``now``, and returning that count.
NIGHTLY_PARTS: dict[str, Callable[..., int]] = {}


class OutsideUnavailable(Exception):
    """A nightly part could not read somebody else's server. Not a fault here: the step
    fails only when it has gone on for several nights (`app.core.nightly_outcome`)."""


def register_nightly_part(key: str, part: Callable[..., int]) -> None:
    NIGHTLY_PARTS[key] = part


_STATISTIKA_TABS: dict[str, Tab] = {}


def register_statistika_tab(tab: Tab) -> None:
    _STATISTIKA_TABS[tab.key] = tab


def statistika_tabs(request: Any) -> list[Tab]:
    """The registered tabs this request may see; a tab whose check fails is left out."""
    shown: list[Tab] = []
    for tab in _STATISTIKA_TABS.values():
        try:
            if tab.visible(request):
                shown.append(tab)
        except Exception:  # an add-on's failure never breaks the core page
            logger.exception("add-on tab %s: visibility check failed", tab.key)
            continue
    return shown
