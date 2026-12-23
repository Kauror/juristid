"""The week figure on both Seis strips draws its number, and drops whole at zero.

r104 observation: on the committed visual baselines `hele-osakond-juht-seis`
(and every other Osakond / Minu asjad capture) «tähtajaga teemat sel nädalal»
and «tegevust sel nädalal» stand without a digit while every other figure has
one. That blank is the visual suite's own mask, not the page: both numbers are
in `e2e/test_ui_regression.py`'s `CLOCK_DEPENDENT` (they move with the weekday)
and `capture` paints masks in the page's background colour. The page itself
renders the number, which is what this module holds, on a world where the
figure counts nothing and on one where it counts N:

* Osakond — N draws «N tähtajaga teemat sel nädalal»; 0 leaves the figure out
  entirely, `i` included (owner's brief of 6 November 2026, UI-05,
  `SeisFigure.hidden_at_zero`; tests/test_ui05_osakond_zero_indicators.py);
* Minu asjad — N draws «N tegevust sel nädalal»; 0 is dropped like every zero
  on that strip (components/seis.html, «Zeros are dropped»).

Neither strip ever renders the caption with an empty or invisible number.
Every title here is invented.
"""

from __future__ import annotations

import datetime as dt
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from app.matters import department_dashboard as dd
from app.matters.matter_create_services import create_matter
from app.matters.my_work import build_my_work
from app.workflow.enums import ActionKind, DatePrecision, DateSemantics
from app.workflow.services import set_next_action

pytestmark = pytest.mark.django_db

#: Wednesday 7 October 2026: the week is Monday 5 to Sunday 11.
WEDNESDAY = dt.date(2026, 10, 7)
FRIDAY = dt.date(2026, 10, 9)
NEXT_TUESDAY = dt.date(2026, 10, 13)

OSAKOND_CAPTION = re.compile(r"tähtajaga teemat? sel nädalal")
MINU_CAPTION = re.compile(r"tegevust? sel nädalal")


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(timezone, "localdate", lambda *args, **kwargs: WEDNESDAY)
    return WEDNESDAY


def _strip(body: str) -> str:
    return body.split('<div class="seis', 1)[1].split("</div>", 1)[0]


def _figure(strip: str, caption: re.Pattern[str]) -> list[tuple[str, str]]:
    """Every (number, caption) pair on the strip whose caption matches."""
    pairs = re.findall(
        r'<span class="seis__number[^"]*">([^<]*)</span>\s*'
        r'<span class="seis__caption">([^<]+)</span>',
        strip,
    )
    return [(number, text) for number, text in pairs if caption.fullmatch(text)]


def _deadline_teemad(owner, count: int, on: dt.date) -> None:
    for index in range(count):
        create_matter(
            title=f"Nädala tähtajaga teema {index}",
            owner=owner,
            actor=owner,
            reference_year=2026,
            response_deadline=on,
        )


def _stepped(owner, count: int, on: dt.date) -> None:
    for index in range(count):
        matter = create_matter(
            title=f"Nädala samm {index}", owner=owner, actor=owner, reference_year=2026
        )
        set_next_action(
            matter=matter,
            text=f"Samm {index}",
            kind=ActionKind.DO,
            date_semantics=DateSemantics.DEADLINE,
            target_date=on,
            date_precision=DatePrecision.EXACT,
            responsible=owner,
            actor=owner,
        )


# ---------------------------------------------------------------------------
# Osakond, the department head's page
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("count", [1, 3])
def test_osakond_week_figure_counts_and_draws_n(client, department_head, frozen, count):
    _deadline_teemad(department_head, count, FRIDAY)
    # A deadline next week is not this week's and moves nothing.
    _deadline_teemad(department_head, 1, NEXT_TUESDAY)

    week = {f.key: f for f in dd.seis_figures(department_head, WEDNESDAY)}["week"]
    assert week.value == count

    client.force_login(department_head)
    strip = _strip(client.get(reverse("matters:department")).content.decode())
    assert _figure(strip, OSAKOND_CAPTION) == [(str(count), week.caption)]


def test_osakond_week_figure_at_zero_is_left_out_not_drawn_blank(client, department_head, frozen):
    _deadline_teemad(department_head, 1, NEXT_TUESDAY)

    week = {f.key: f for f in dd.seis_figures(department_head, WEDNESDAY)}["week"]
    assert week.value == 0

    client.force_login(department_head)
    strip = _strip(client.get(reverse("matters:department")).content.decode())
    # UI-05: no caption without its number — the figure is not on the strip.
    assert _figure(strip, OSAKOND_CAPTION) == []
    assert "tähtajaga teemat sel nädalal" not in strip
    # The figures Osakond keeps at zero still draw a «0».
    assert '<span class="seis__number">0</span>' in strip


# ---------------------------------------------------------------------------
# Minu asjad, the same pattern on the reader's own strip
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("count", [1, 2])
def test_minu_asjad_week_figure_counts_and_draws_n(client, specialist, frozen, count):
    _stepped(specialist, count, FRIDAY)

    week = {f.key: f for f in build_my_work(specialist, today=WEDNESDAY).seis}["week"]
    assert week.value == count

    client.force_login(specialist)
    strip = _strip(client.get(reverse("matters:my_work")).content.decode())
    assert _figure(strip, MINU_CAPTION) == [(str(count), week.caption)]


def test_minu_asjad_week_figure_at_zero_is_dropped_not_drawn_blank(client, specialist, frozen):
    _stepped(specialist, 1, NEXT_TUESDAY)

    week = {f.key: f for f in build_my_work(specialist, today=WEDNESDAY).seis}["week"]
    assert week.value == 0

    client.force_login(specialist)
    strip = _strip(client.get(reverse("matters:my_work")).content.decode())
    assert _figure(strip, MINU_CAPTION) == []
    assert "tegevust sel nädalal" not in strip
