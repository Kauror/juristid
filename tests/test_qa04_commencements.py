"""QA-04 §2: a control labelled `Jõustumine` never creates something that then
seems to be missing — and a formal record and a roadmap estimate stay apart.

Three stores hold a commencement, by design (docs/adr/0099 §4, 0158, 0213):

* `MatterEffectiveDate` — the **recorded** commencement (`+ Lisa → Jõustumine`,
  Lovable's synchronisation), corrected and cancelled in its own editor;
* `MatterTimelineStep` (`phase_key="joustumine"`) — the **roadmap estimate**
  stated on `Menetluse kulg` (a click on the step, or `Muuda kulgu`);
* `MatterImportantDate` of a commencement-estimate kind — a draft's or an
  estimated commencement.

UAT R10-04 read as an overwrite. It was not: no writer of one store touches
another. It was the rail's selection — the node kept the roadmap's date for its
place and showed only the record — so the estimate seemed gone. These tests
pin the stored values (record ids before and after every operation) and what
each surface reads.

Run with ``QA04_EVIDENCE=<dir>`` to also write each snapshot as JSON.
"""

from __future__ import annotations

import json
import os
import pathlib
from datetime import date

import pytest
from django.urls import reverse

from app.intelligence.enums import EffectiveDateKind, FactStatus, ImportantDateKind
from app.intelligence.forms import EffectiveDateForm
from app.intelligence.models import MatterEffectiveDate, MatterImportantDate
from app.matters import calendar as work_calendar
from app.matters import my_dates
from app.matters.models import MatterTimelineStep
from app.matters.process_phases import PHASE_JOUSTUMINE
from app.matters.rail_tips import ROADMAP_ESTIMATE_NOTE, tip_for
from app.notifications import services as notification_services
from tests.test_rail_step_date import _file, _page, _post, _rail
from tests.test_timeline_added_steps import _rail as rail_steps

pytestmark = pytest.mark.django_db

EVIDENCE = os.environ.get("QA04_EVIDENCE", "")


def _snap(matter) -> dict:
    """Every commencement store of one Teema, by record id."""
    return {
        "roadmap": [
            {
                "id": str(row.pk),
                "occurs_on": row.occurs_on.isoformat() if row.occurs_on else None,
                "precision": row.occurs_on_precision,
                "hidden": row.hidden,
            }
            for row in MatterTimelineStep.objects.filter(
                matter=matter, phase_key=PHASE_JOUSTUMINE
            ).order_by("created_at")
        ],
        "formal": [
            {
                "id": str(row.pk),
                "kind": row.kind,
                "date_value": row.date_value.isoformat() if row.date_value else None,
                "period_end": row.period_end.isoformat() if row.period_end else None,
                "precision": row.date_precision,
                "status": row.status,
                "description": row.description,
            }
            for row in MatterEffectiveDate.objects.filter(matter=matter).order_by("created_at")
        ],
        "estimates": [
            {
                "id": str(row.pk),
                "kind": row.kind,
                "date_value": row.date_value.isoformat(),
                "precision": row.date_precision,
                "status": row.status,
            }
            for row in MatterImportantDate.objects.filter(
                matter=matter,
                kind__in=(
                    ImportantDateKind.PLANNED_COMMENCEMENT,
                    ImportantDateKind.ESTIMATED_COMMENCEMENT,
                ),
            ).order_by("created_at")
        ],
    }


class _Log:
    def __init__(self, name: str) -> None:
        self.name, self.steps = name, []

    def step(self, what: str, matter, **seen) -> dict:
        snap = _snap(matter)
        self.steps.append({"step": what, "records": snap, "seen": seen})
        return snap

    def write(self) -> None:
        if EVIDENCE:
            out = pathlib.Path(EVIDENCE)
            out.mkdir(parents=True, exist_ok=True)
            (out / f"{self.name}.json").write_text(
                json.dumps(self.steps, ensure_ascii=False, indent=1), encoding="utf-8"
            )


def _joustumine(matter, user):
    return next(step for step in rail_steps(matter, user) if step.key == PHASE_JOUSTUMINE)


def _add_formal(client, matter, **data):
    return client.post(
        reverse("matters:add_effective_date", kwargs={"pk": matter.pk}),
        data,
        headers={"HX-Request": "true"},
    )


def _edit_formal(client, record, **data):
    form = EffectiveDateForm.from_record(record)
    payload = {
        "kind": EffectiveDateKind.KNOWN_DATE,
        "description": record.description,
        "revision": form.initial.get("revision", ""),
        **data,
    }
    return client.post(
        reverse(
            "intelligence:edit_effective_date",
            kwargs={"matter_id": record.matter_id, "pk": record.pk},
        ),
        payload,
    )


# ---------------------------------------------------------------------------
# A — the UAT sequence (RC-01), with record identities before and after
# ---------------------------------------------------------------------------


def test_rc01_no_entry_point_overwrites_another_and_each_is_found(signed_in, specialist):
    log = _Log("rc01-commencement-sequence")
    matter = _file(specialist)
    log.step("start", matter)

    # (1) the quick date on the rail, then (2) corrected there.
    _post(signed_in, matter, PHASE_JOUSTUMINE, kp_precision="EXACT", kp_date="01.07.2027")
    first = log.step("rail quick date 1.7.2027", matter)
    _post(signed_in, matter, PHASE_JOUSTUMINE, kp_precision="EXACT", kp_date="15.9.2027")
    second = log.step("rail quick date corrected to 15.9.2027", matter)
    assert first["roadmap"][0]["id"] == second["roadmap"][0]["id"]
    assert second["roadmap"][0]["occurs_on"] == "2027-09-15"

    # R14-01: a roadmap-only commencement is on Minu jõustumised and the calendar,
    # as an estimate — never as a recorded commencement.
    estimates = my_dates.estimate_rows(specialist, date(2026, 12, 2))
    assert [(row.matter.pk, row.display_date) for row in estimates] == [(matter.pk, "15.9.2027")]
    assert estimates[0].meaning == work_calendar.ROADMAP_ESTIMATE_MEANING
    assert not my_dates.effective_rows(specialist, date(2026, 12, 2))
    events = work_calendar.estimate_events(
        specialist, specialist, date(2027, 9, 1), date(2027, 9, 30), date(2026, 12, 2)
    )
    assert [event.key for event in events] == [
        f"{work_calendar.ROADMAP_ESTIMATE_KEY_PREFIX}{second['roadmap'][0]['id']}"
    ]

    # (3) `+ Lisa → Jõustumine`, a different day: a record beside the estimate.
    response = _add_formal(
        signed_in,
        matter,
        effective_title="§2 jõustub",
        effective_precision="EXACT",
        effective_on="01.01.2027",
    )
    assert response.status_code == 200
    node = _joustumine(matter, specialist)
    tip = tip_for(node)
    third = log.step(
        "+ Lisa → Jõustumine 1.1.2027",
        matter,
        rail_display=node.display_date,
        rail_sort_on=node.sort_on.isoformat(),
        rail_lines=list(tip.lines),
    )
    # Not an overwrite: the roadmap row is the same row with the same day.
    assert third["roadmap"] == second["roadmap"]
    assert [row["date_value"] for row in third["formal"]] == ["2027-01-01"]
    # The record dates and places the node; the estimate is not concealed.
    record = MatterEffectiveDate.objects.get(matter=matter)
    assert node.display_date == record.display_date
    assert node.sort_on == date(2027, 1, 1)
    assert tip.lines[-1] == "eeldatav 15.9.2027"
    assert any(fact.is_estimate and fact.description == ROADMAP_ESTIMATE_NOTE for fact in tip.facts)
    assert any(
        fact.edit_url
        == reverse(
            "intelligence:edit_effective_date", kwargs={"matter_id": matter.pk, "pk": record.pk}
        )
        for fact in tip.facts
    )
    # Once a record dates the phase, the lists show the record («the fact wins»).
    assert not my_dates.estimate_rows(specialist, date(2026, 12, 2))
    assert [row.record.pk for row in my_dates.effective_rows(specialist, date(2026, 12, 2))] == [
        record.pk
    ]

    # (5) a quarter and a year coexist with it.
    _add_formal(
        signed_in,
        matter,
        effective_title="§3 jõustub",
        effective_precision="QUARTER",
        effective_quarter="3",
        effective_year="2027",
    )
    _add_formal(
        signed_in,
        matter,
        effective_title="§4 jõustub",
        effective_precision="YEAR",
        effective_year="2028",
    )
    fourth = log.step("quarter III 2027 and year 2028 added", matter)
    assert [
        (row["date_value"], row["period_end"], row["precision"]) for row in fourth["formal"]
    ] == [
        ("2027-01-01", "2027-01-01", "EXACT"),
        ("2027-07-01", "2027-09-30", "QUARTER"),
        ("2028-01-01", "2028-12-31", "YEAR"),
    ]
    page = _page(signed_in, matter)
    rail = _rail(page)
    for pk in MatterEffectiveDate.objects.filter(matter=matter).values_list("pk", flat=True):
        assert (
            reverse("intelligence:edit_effective_date", kwargs={"matter_id": matter.pk, "pk": pk})
            in rail
        ), "every recorded commencement is corrected where it is read"
    assert 'id="joustumine"' in rail

    # The editor opens at the stored precision (R4-11), and saves at it.
    quarter = MatterEffectiveDate.objects.get(matter=matter, date_precision="QUARTER")
    form = EffectiveDateForm.from_record(quarter)
    assert form.initial.get("precision") == "QUARTER"
    assert str(form.initial.get("quarter")) == "3"
    assert (
        _edit_formal(signed_in, quarter, precision="MONTH", month="8", year="2027").status_code
        == 302
    )
    fifth = log.step("quarter corrected to august 2027 in its editor", matter)
    corrected = next(row for row in fifth["formal"] if row["id"] == str(quarter.pk))
    assert (corrected["date_value"], corrected["precision"]) == ("2027-08-01", "MONTH")
    assert fifth["roadmap"] == second["roadmap"], "the record's editor never writes the roadmap"

    # (6) cancel one: it stays, as history.
    cancel = reverse(
        "intelligence:cancel_effective_date", kwargs={"matter_id": matter.pk, "pk": record.pk}
    )
    assert signed_in.post(cancel, {"reason": "Kuupäev muutus"}).status_code == 302
    sixth = log.step("1.1.2027 record cancelled", matter)
    assert next(row for row in sixth["formal"] if row["id"] == str(record.pk))["status"] == (
        FactStatus.CANCELLED
    )
    assert len(sixth["formal"]) == 3

    # Muuda kulgu tells the record from the estimate (R4-11, R4-12).
    panel = signed_in.get(
        reverse("matters:timeline_steps", kwargs={"pk": matter.pk}),
        headers={"HX-Request": "true"},
    ).content.decode()
    assert "Jõustumise kirje: august 2027" in panel
    assert "Eeldatav jõustumine" in panel and "mitte jõustumise kirje" in panel
    assert "jõustumise kirje on olemas" in panel
    log.step("Muuda kulgu panel read", matter, panel_has_records=True)
    log.write()


# ---------------------------------------------------------------------------
# C — the workflow rules, one at a time
# ---------------------------------------------------------------------------


def test_a_day_inside_the_estimated_quarter_is_not_the_same_date(signed_in, specialist):
    """QA-04 review (A2): a period that merely contains the record's day is a
    different statement, so the estimate keeps its own «eeldatav» line. The
    same period at the same precision is covered in test_qa04_review."""
    matter = _file(specialist)
    _post(
        signed_in, matter, PHASE_JOUSTUMINE, kp_precision="QUARTER", kp_quarter="3", kp_year="2027"
    )
    _add_formal(
        signed_in,
        matter,
        effective_title="Põhiosa",
        effective_precision="EXACT",
        effective_on="01.08.2027",
    )
    tip = tip_for(_joustumine(matter, specialist))
    assert any(fact.is_estimate for fact in tip.facts)
    assert any(line.startswith("eeldatav") for line in tip.lines)


def test_an_estimate_never_becomes_a_record_and_unknown_stays_unknown(signed_in, specialist):
    matter = _file(specialist)
    _post(signed_in, matter, PHASE_JOUSTUMINE, kp_precision="YEAR", kp_year="2027")
    assert not MatterEffectiveDate.objects.filter(matter=matter).exists()
    from app.intelligence.services import add_effective_date

    add_effective_date(
        matter=matter,
        kind=EffectiveDateKind.UNKNOWN,
        description="Täpsustamisel",
        actor=specialist,
    )
    record = MatterEffectiveDate.objects.get(matter=matter)
    assert (record.kind, record.date_value, record.period_end) == ("UNKNOWN", None, None)
    # An undated record anchors nothing, so the roadmap estimate is still the
    # one the lists show.
    assert [row.display_date for row in my_dates.estimate_rows(specialist, date(2026, 12, 2))] == [
        "2027"
    ]


def test_a_lovable_record_offers_no_correction_here(signed_in, specialist, monkeypatch):
    from app.intelligence.services import add_effective_date
    from app.legacy_import.lovable_sync import LOVABLE_COMMENCEMENT_MARK

    matter = _file(specialist)
    record = add_effective_date(
        matter=matter,
        date_value=date(2027, 3, 1),
        period_end=date(2027, 3, 1),
        description="Lovable'i kuupäev",
        actor=None,
    )
    MatterEffectiveDate.objects.filter(pk=record.pk).update(source_text=LOVABLE_COMMENCEMENT_MARK)
    tip = tip_for(_joustumine(matter, specialist), frozenset({str(record.pk)}))
    fact = next(fact for fact in tip.facts if not fact.is_estimate)
    assert fact.owned_by_lovable and not fact.edit_url and not fact.cancel_url

    # Minu jõustumised: Muuda hidden while the synchronisation owns the record.
    class _Locked:
        def locks(self, key):
            return key == "commencement"

    monkeypatch.setattr(
        "app.matters.source_ownership.ownership_by_matter",
        lambda matters: {m.pk: _Locked() for m in matters},
    )
    (row,) = my_dates.effective_rows(specialist, date(2026, 12, 2))
    assert row.source_owned and row.edit_url == ""


def test_a_commencement_ahead_reads_in_tegevused_as_eesolev_never_late(signed_in, specialist):
    matter = _file(specialist)
    _add_formal(
        signed_in,
        matter,
        effective_title="Põhiosa",
        effective_precision="QUARTER",
        effective_quarter="3",
        effective_year="2099",
    )
    from app.matters.timeline import UPCOMING_COMMENCEMENT_LABEL, matter_timeline

    items, _more = matter_timeline(matter=matter, user=specialist, limit=200)
    ahead = [
        item.milestone for item in items if item.milestone and item.milestone.what == "Jõustub"
    ]
    assert len(ahead) == 1
    assert ahead[0].ahead and ahead[0].sub == "Põhiosa"
    assert "tähtaeg" not in UPCOMING_COMMENCEMENT_LABEL


@pytest.mark.parametrize(
    ("precision", "extra", "eligible"),
    [
        ("EXACT", {"effective_on": "01.03.2027"}, True),
        ("MONTH", {"effective_month": "3", "effective_year": "2027"}, False),
        ("QUARTER", {"effective_quarter": "1", "effective_year": "2027"}, False),
        ("YEAR", {"effective_year": "2027"}, False),
    ],
)
def test_reminders_ask_only_for_a_recorded_day_never_an_estimate(
    signed_in, specialist, precision, extra, eligible
):
    """ADR 0188 §2–§3 unchanged: a day-precision record asks its vastutaja; a
    period, a roadmap estimate and a draft's date never do."""
    matter = _file(specialist)
    _post(signed_in, matter, PHASE_JOUSTUMINE, kp_precision="EXACT", kp_date="01.03.2027")
    _add_formal(signed_in, matter, effective_title="X", effective_precision=precision, **extra)
    record = MatterEffectiveDate.objects.get(matter=matter)
    eligible_now = MatterEffectiveDate.objects.filter(notification_services.eligibility_q())
    assert eligible_now.filter(pk=record.pk).exists() is eligible
    assert eligible_now.count() == (1 if eligible else 0), "the roadmap estimate is never eligible"
