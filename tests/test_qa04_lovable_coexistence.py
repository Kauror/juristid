# ruff: noqa: F811 - pytest fixtures imported from the end-to-end suite are used as arguments
"""QA-04 §6: commencements from Lovable and a person's own stay apart.

On the end-to-end suite's world (a real package, a real enrolment, the real
nightly run against a fake, GET-only Lovable): ESTIMATE (2026_532) is open with
one estimated commencement. A person adds their own recorded commencement and a
roadmap estimate on `Menetluse kulg`; Lovable then states a fixed day. Pinned:

* provenance — Lovable's record is Lovable's (`source_text`), the person's is not;
* local stays local — the person's record and the roadmap row are untouched,
  same id, same values, whatever the night writes;
* an estimate stays an estimate — Lovable's «Eeldatav» is never a recorded
  commencement, and nothing converts the roadmap date into one;
* repeated nights add no duplicates;
* the person's controls never offer to correct Lovable's record.

No sync rule is changed by QA-04; this only proves the new presentation sits on
top of the old ownership without moving it.
"""

from __future__ import annotations

import copy
from datetime import date

import pytest

from app.intelligence.enums import FactStatus, ImportantDateKind
from app.intelligence.models import MatterEffectiveDate, MatterImportantDate
from app.intelligence.services import add_effective_date
from app.legacy_import import lovable_sync
from app.legacy_import.lovable_sync_models import SyncMode, SyncTrigger
from app.matters.models import MatterTimelineStep
from app.matters.process_phases import PHASE_JOUSTUMINE
from app.matters.source_ownership import lovable_commencement_ids
from tests import factories
from tests.test_lovable_operational_end_to_end import (  # noqa: F401
    DAY,
    ESTIMATE,
    HOUR,
    NIGHT,
    _commencement_row,
    _night,
    e2e,
    enrolled,
    first_night,
    imported,
)
from tests.test_lovable_pilot import pilot_on, world  # noqa: F401
from tests.test_lovable_sync import _matter, cohort  # noqa: F401

pytestmark = pytest.mark.django_db


def _fixed(day: str) -> dict:
    base = _commencement_row(ESTIMATE)
    return {
        **base,
        "id": f"00000000-0000-0000-0c04-{int(ESTIMATE[5:]):012d}",
        "liik": "Kindla kuupäevaga jõustumine",
        "kuupaev": day,
        "position": 1,
    }


def _state(matter) -> dict:
    return {
        "formal": sorted(
            (str(r.pk), r.date_value, r.status, r.source_text)
            for r in MatterEffectiveDate.objects.filter(matter=matter)
        ),
        "estimates": sorted(
            (str(r.pk), r.kind, r.date_value, r.status)
            for r in MatterImportantDate.objects.filter(
                matter=matter,
                kind__in=(
                    ImportantDateKind.PLANNED_COMMENCEMENT,
                    ImportantDateKind.ESTIMATED_COMMENCEMENT,
                ),
            )
        ),
        "roadmap": [
            (str(r.pk), r.occurs_on, r.occurs_on_precision)
            for r in MatterTimelineStep.objects.filter(matter=matter, phase_key=PHASE_JOUSTUMINE)
        ],
    }


def test_lovable_and_local_commencements_coexist_without_overwrite(first_night):
    world = first_night
    matter = _matter(ESTIMATE)
    person = factories.UserFactory()
    own = add_effective_date(
        matter=matter,
        date_value=date(2099, 9, 1),
        period_end=date(2099, 9, 1),
        description="Minu enda kirje",
        actor=person,
    )
    # The roadmap estimate as `Muuda kulgu` stores it (the pattern of this
    # synthetic Teema need not draw the phase for the row to exist).
    MatterTimelineStep.objects.create(
        matter=matter,
        phase_key=PHASE_JOUSTUMINE,
        occurs_on=date(2099, 7, 1),
        occurs_on_precision="QUARTER",
        updated_by=person,
    )
    before = _state(matter)

    world["source"].commencements.append(copy.deepcopy(_fixed("2099-04-01")))
    # A save in Lovable moves the topic's version with its new child row, as
    # the real source does (otherwise the night refuses: CHILDREN_HIDDEN). A
    # fixed day is a recorded commencement only once the act is adopted
    # (`lovable_reading.commencement_reading`), so the topic says so.
    world["source"].edit(
        ESTIMATE, hetkeseis="jõustumise ootel", updated_at="2026-10-22T10:00:00+00:00"
    )
    lovable_sync.set_mode(SyncMode.APPLY, reason="test")
    run = _night(world, NIGHT + 2 * DAY, SyncTrigger.MANUAL)
    assert run.verified, run.error
    after = _state(matter)

    # Local stays local: the person's record and the roadmap row are untouched.
    assert [row for row in after["formal"] if row[0] == str(own.pk)] == [
        row for row in before["formal"] if row[0] == str(own.pk)
    ]
    assert after["roadmap"] == before["roadmap"]
    # Provenance: the new record is Lovable's.
    added = [row for row in after["formal"] if row not in before["formal"]]
    assert [(row[1], row[2], row[3]) for row in added] == [
        (date(2099, 4, 1), FactStatus.ACTIVE, lovable_sync.LOVABLE_COMMENCEMENT_MARK)
    ]
    owned = lovable_commencement_ids(matter, source_owned=True)
    assert added[0][0] in owned and str(own.pk) not in owned
    # An estimate stays an estimate.
    assert after["estimates"] == before["estimates"]

    # Repeated nights: nothing more is written, nothing duplicated.
    again = _night(world, NIGHT + 3 * DAY, SyncTrigger.MANUAL)
    assert again.verified
    assert _state(matter) == after

    # The person's controls never offer to correct Lovable's record.
    from app.matters.legal_process import KIND_PHASE, RailStep
    from app.matters.rail_tips import tip_for

    lovable_record = MatterEffectiveDate.objects.get(pk=added[0][0])
    node = RailStep(
        key=PHASE_JOUSTUMINE,
        label="Jõustumine",
        kind=KIND_PHASE,
        state="future",
        notes=("a", "b"),
        note_records=(lovable_record, own),
    )
    lovable_fact, own_fact = tip_for(node, owned).facts
    assert lovable_fact.owned_by_lovable
    assert not lovable_fact.edit_url and not lovable_fact.cancel_url
    assert own_fact.edit_url and own_fact.cancel_url
