"""Ülevaade and Tegevus give a Teema the same deadline (QA w2-07).

Ülevaade's «Aega vastamiseks» (and «Küsi», the MCP `get_opinion_statistics`)
read the open `Arvamuse tähtaeg`, else the one last ended, else the imported
statement's. Tegevus's «Aeg arvamuse koostamiseks» read the *first* deadline,
so a Teema whose deadline was moved was given 14 days on one tab and 59 on the
next. Both now read `opinions.deadlines_given`.
"""

from __future__ import annotations

from datetime import date

from app.reporting import opinions
from app.reporting.selectors import management
from tests.test_reporting_management import ctx, mgmt  # noqa: F401


def test_tegevus_and_ulevaade_give_every_teema_the_same_deadline(mgmt):  # noqa: F811
    rows = management.preparation_rows(ctx(mgmt.head))
    ulevaade = opinions.matter_deadlines(mgmt.head, opinions.matter_facts(mgmt.head))
    assert rows
    for row in rows:
        assert row.deadline == ulevaade.get(row.matter_id), row.title


def test_a_moved_deadline_is_read_as_the_last_one_on_tegevus(mgmt):  # noqa: F811
    moved = mgmt.matters["moved"]
    row = next(r for r in management.preparation_rows(ctx(mgmt.head)) if r.matter_id == moved.pk)
    assert row.deadline == date(2026, 5, 30)
    assert row.days == 59
