"""Remembered chart views: the view each person keeps each Statistika block in.

KO 18.12.2026: «When the user clicks on ... a pie, it has to stay a pie graph
until the user changes it. Without any save buttons». The same idea as the
remembered accordions (app/accounts/disclosures.py, docs/adr/0194), and the
same rules (docs/adr/0262):

* **Whose choice.** The person the request is signed in as, never an id from the
  request.
* **Bounded.** A key is a metric of the catalogue (Seis, Teemad, Tegevus) or an
  Ülevaade panel; a view is one of `charts.VIEW_LABELS`. Anything else is
  refused before a write, so nobody holds more rows than there are blocks.
* **Only an explicit choice.** A block nobody switched has no row and opens in
  its own default.
* **One read per page.** The person's rows are read once and kept on the request.
* «Taasta plokkide vaikeseaded» forgets these too.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest

from app.reporting.chart_spec import GROUPS, TREND_UNITS
from app.reporting.charts import VIEW_LABELS
from app.reporting.metric_catalogue import CATALOGUE

#: The attribute the request carries its person's stored views on.
_CACHE_ATTRIBUTE = "_chart_view_choices"

#: Ülevaade's panels (`spec_views`, keyed «ulevaade-<spec key>»).
ULEVAADE_KEYS = frozenset(
    f"ulevaade-{key}"
    for key in (
        "kuud",
        "voog",
        "aeg",
        "otsus",
        *GROUPS,
        *(f"trend-{trend}" for trend in TREND_UNITS),
    )
)


def is_known(key: str) -> bool:
    return key in CATALOGUE or key in ULEVAADE_KEYS


def is_view(view: str) -> bool:
    return view in VIEW_LABELS


def stored(request: HttpRequest | None) -> dict[str, str]:
    """This request's person's chosen views, read once per request."""
    if request is None:
        return {}
    cached = getattr(request, _CACHE_ATTRIBUTE, None)
    if cached is not None:
        return cached
    from app.accounts.models import ChartViewPreference

    user = getattr(request, "user", None)
    choices: dict[str, str] = {}
    if user is not None and getattr(user, "is_authenticated", False):
        choices = dict(ChartViewPreference.objects.filter(user=user).values_list("key", "view"))
    setattr(request, _CACHE_ATTRIBUTE, choices)
    return choices


def remember(person: Any, key: str, view: str) -> None:
    """Store one choice; the last write for a key wins (one upsert)."""
    from app.accounts.models import ChartViewPreference

    if not is_known(key) or not is_view(view):
        raise ValueError(f"Unknown chart view: {key!r}={view!r}")
    ChartViewPreference.objects.bulk_create(
        [ChartViewPreference(user=person, key=key, view=view)],
        update_conflicts=True,
        unique_fields=["user", "key"],
        update_fields=["view", "updated_at"],
    )


def reset(person: Any) -> int:
    """Forget every view this person chose; every block opens in its default."""
    from app.accounts.models import ChartViewPreference

    deleted, _ = ChartViewPreference.objects.filter(user=person).delete()
    return deleted
