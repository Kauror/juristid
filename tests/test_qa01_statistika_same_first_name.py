"""QA-01 reproduction (test-only, no fix): two people with one first name are one Statistika row.

ADR 0223 (amendment 2026-11-30) credits Statistika's per-lawyer opinion counts to the
Teema's current owner. The rule is a *person*; the count is keyed by
`User.get_short_name()` — the first word of the display name —
(`app/reporting/opinions.py::_owner_label`, `app/reporting/opinion_stats.py::_by_owner`),
so two different owners called Sandra are added together under «Sandra», and the
drill-down `?jurist=Sandra` lists both people's opinions.

Reproduced in the rehearsal browser on 2.12.2026 (QA-01 attribution A16: one row «Sandra»
while the database names Sandra Melani Mellikov and Sandra Testjurist). Strict xfail: it
starts failing — and must be flipped — the day the rows are kept per person.
Every record here is synthetic.
"""

from __future__ import annotations

import datetime as dt

import pytest

from app.reporting import opinion_stats
from app.reporting.opinions import matter_deadlines, matter_facts, opinion_facts
from tests import factories
from tests.follow_ups import day, send_koja_arvamus

pytestmark = pytest.mark.django_db


@pytest.mark.xfail(
    strict=True,
    reason="QA-01 R22-xx: Statistika per-lawyer counts are keyed by first name; two Sandras merge",
)
def test_two_owners_with_one_first_name_are_two_statistika_rows():
    head = factories.DepartmentHeadFactory(display_name="Sünteetiline Juhataja")
    first = factories.UserFactory(display_name="Sandra Esimene")
    second = factories.UserFactory(display_name="Sandra Teine")
    recipients = [factories.OrganisationFactory(name="Sünteetiline ministeerium")]
    for owner in (first, second):
        matter = factories.MatterFactory(owner=owner, title=f"Teema {owner.display_name}")
        send_koja_arvamus(matter, owner, recipients, day(0))

    matters = matter_facts(head)
    facts = opinion_facts(head, matters)
    today = day(0)
    period = opinion_stats.custom_period(today - dt.timedelta(days=1), today)
    rows = opinion_stats.summary(
        facts, list(matters.values()), matter_deadlines(head, matters), period
    ).owners

    sandra_rows = [row for row in rows if row.owner.startswith("Sandra")]
    assert sum(row.count for row in sandra_rows) == 2
    assert len(sandra_rows) == 2, [(row.owner, row.count) for row in rows]
