"""The 2026 → 2027 year change, in the two places only a test can reach.

A rehearsal on a copy of the production database (11.12.2026) moved the clock
to 31.12.2026, 1.1.2027, 4.1.2027 and 15.1.2027: every page answered, the 2026
statistics stayed put and the first Teema of January was J-2027-001. Two paths
it could not exercise are pinned here:

* Lovable numbers the register, and its first topic of the year is ``2027_1``:
  the nightly sync must create it as reference 2027/1 with reporting year 2027,
  although every reservation the package carried was for 2026.
* A Teema created in Juristid in January while Lovable still holds the
  register numbering takes the native ``J-2027-NNN`` series from 001.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.utils import timezone

from app.matters.models import Matter
from tests.test_lovable_pilot import pilot_on, world  # noqa: F401
from tests.test_lovable_sync import _matter, _run
from tests.test_ls_b_engine import TALLINN, _id, _row, register  # noqa: F401

pytestmark = pytest.mark.django_db

FIRST_NIGHT = dt.datetime(2027, 1, 5, 0, 15, tzinfo=TALLINN)


def _clock(monkeypatch: pytest.MonkeyPatch, moment: dt.datetime) -> None:
    monkeypatch.setattr(timezone, "now", lambda: moment.astimezone(dt.UTC))


def test_lovables_first_topic_of_2027_is_created_as_2027_1(request, monkeypatch):
    cohort = request.getfixturevalue("register")
    _clock(monkeypatch, FIRST_NIGHT)
    cohort["source"].put(
        _id("2027_1"),
        _row("2027_1", sisse="2027-01-04", arvamuse_tahtaeg="2099-05-01"),
        version=1,
    )

    run = _run(cohort, at=FIRST_NIGHT)

    assert run.status == "SUCCEEDED", run.error
    assert run.counts["new_topics_created"] == 1, run.counts
    matter = _matter("2027_1")
    assert (matter.reference_year, matter.reference_number, matter.reporting_year) == (
        2027,
        1,
        2027,
    )
    assert matter.is_open
    # The 2026 register is untouched by the new year.
    assert _matter("2026_238").reporting_year == 2026


def test_a_january_teema_made_in_juristid_starts_the_j_2027_series(monkeypatch):
    from app.matters import reference_namespace
    from app.matters.matter_create_services import create_matter
    from tests import factories

    _clock(monkeypatch, dt.datetime(2027, 1, 4, 10, 0, tzinfo=TALLINN))
    lawyer = factories.UserFactory()
    monkeypatch.setattr(reference_namespace, "lovable_numbers_the_register", lambda: True)

    first = create_matter(title="Esimene 2027", actor=lawyer, owner=lawyer)
    second = create_matter(title="Teine 2027", actor=lawyer, owner=lawyer)

    assert first.display_reference == "J-2027-001"
    assert second.display_reference == "J-2027-002"
    assert (first.reporting_year, first.reference_year) == (2027, None)
    assert Matter.objects.filter(native_reference_year=2027).count() == 2
