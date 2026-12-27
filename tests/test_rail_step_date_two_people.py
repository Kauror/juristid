"""Two people date one `Menetluse kulg` step: the second sees the first's date."""

from __future__ import annotations

import re
from datetime import date

import pytest

from app.matters.procedural_development_services import set_rail_step_date
from app.matters.process_phases import PHASE_JOUSTUMINE, PHASE_RIIGIKOGU
from app.workflow.enums import DatePrecision
from tests.test_rail_step_date import _file, _post, _row, _url

pytestmark = pytest.mark.django_db


def _opened(client, matter) -> str:
    body = client.get(_url(matter, PHASE_RIIGIKOGU)).content.decode()
    return re.search(r'name="revision" value="([^"]*)"', body).group(1)


def _set(matter, person, key, on, precision=DatePrecision.EXACT.value):
    set_rail_step_date(matter=matter, rail_key=key, occurs_on=on, precision=precision, actor=person)


def _refused(client, matter, revision) -> str:
    answer = _post(
        client,
        matter,
        PHASE_RIIGIKOGU,
        kp_precision="EXACT",
        kp_date="15.03.2027",
        revision=revision,
    )
    assert answer.status_code == 409
    return answer.content.decode()


@pytest.mark.parametrize(
    ("on", "precision", "shown"),
    [
        (date(2027, 4, 1), "EXACT", "Eeldatav: 1.4.2027"),
        (date(2027, 4, 1), "QUARTER", "Eeldatav: II kvartal 2027"),
        (None, "EXACT", "Eeldatav: —"),
    ],
)
def test_the_refusal_shows_the_other_persons_date(
    signed_in, specialist, other_specialist, on, precision, shown
):
    matter = _file(specialist)
    _set(matter, specialist, PHASE_RIIGIKOGU, date(2027, 2, 1))
    revision = _opened(signed_in, matter)
    _set(matter, other_specialist, PHASE_RIIGIKOGU, on, precision)

    body = _refused(signed_in, matter, revision)

    assert shown in body
    assert 'value="15.03.2027"' in body
    row = _row(matter, PHASE_RIIGIKOGU)
    assert (row.occurs_on if row else None) == on


def test_the_same_date_from_both_is_not_shown_twice(signed_in, specialist, other_specialist):
    matter = _file(specialist)
    revision = _opened(signed_in, matter)
    _set(matter, other_specialist, PHASE_RIIGIKOGU, date(2027, 3, 15))
    _set(matter, other_specialist, PHASE_JOUSTUMINE, date(2027, 9, 1))

    assert "Eeldatav" not in _refused(signed_in, matter, revision)
