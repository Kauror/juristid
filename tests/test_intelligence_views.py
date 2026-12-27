"""The Matter-page fact sections and their write forms, through the real views.

These assert the things a selector test cannot: that an empty section does not
render at all, that a reader is offered no controls, that an approximate period
survives the round trip through a form, and that the write forms accept what a
browser actually posts.

**The three generated reading pages that used to be asserted here are gone.**
Olulised tähtajad, Jõustuvad aktid and Töövõidud are not destinations any more:
`Töövõit` and `Jõustumine` are structured filters on Teemad and an `Oluline
tähtaeg` is its owner's own upcoming work (docs/adr/0071). What those tests
guarded — which population is a work victory, that a period is never reduced to
a fabricated day, that a restricted child leaks through neither presence nor
absence — is asserted against the surfaces that answer those questions now, in
`tests/test_teemad_consolidation.py`. The selectors themselves keep their own
tests in `tests/test_intelligence_*.py`.

Nothing about writing these facts changed, which is what remains below.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.intelligence.enums import EffectiveDateKind, FactStatus, WorkVictoryStatus
from app.intelligence.services import (
    add_effective_date,
    add_important_date,
    add_work_victory_candidate,
    fact_revision,
)
from app.workflow.dates import quarter_bounds
from app.workflow.enums import DatePrecision
from tests import factories

pytestmark = pytest.mark.django_db


def _text(response) -> str:
    return response.content.decode()


# -- the Matter page --------------------------------------------------------


def test_an_empty_section_does_not_render_at_all(signed_in, specialist):
    """The redesign's rule: no permanently visible empty sections.

    These three headings, each over a sentence reporting an absence and an add
    button, used to occupy about forty per cent of a new Matter's page. What
    replaces them is one quiet row of add affordances, and `Oluline tähtaeg` is
    not even in that — the composer offers it beside the note it belongs to
    (Teema redesign §3, §24).
    """
    matter = factories.MatterFactory(owner=specialist)
    body = _text(signed_in.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})))

    assert 'id="olulised-tahtajad"' not in body
    assert 'id="joustumine"' not in body
    assert 'id="toovoidud"' not in body
    assert "Olulisi tähtaegu pole lisatud." not in body
    assert "Jõustumise infot pole lisatud." not in body
    assert "Töövõite ega kandidaate pole lisatud." not in body
    # The one quiet row that replaces all three. The chips lost their `+`
    # when they became choices inside `+ Märge` rather than peers of it
    # (docs/adr/0097 §8).
    assert "Jõustumine" in body
    assert "Töövõit" in body


def test_a_date_ahead_reads_in_the_chronology(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    add_important_date(
        matter=matter,
        title="Kooskõlastusringi lõpp",
        date_value=timezone.localdate() + timedelta(days=10),
        period_end=timezone.localdate() + timedelta(days=10),
        actor=specialist,
    )
    # **The Teema page carries no facts panel**, and a date still ahead of us
    # is drawn on the rail rather than in a panel of its own. It used not to be
    # drawn anywhere: «reads on the work surfaces until the day it happened»
    # was true only of a horizon, and a Matter whose deadline sat past that
    # horizon showed the record on no surface at all (docs/adr/0074 §12, §15,
    # as amended by QA-001).
    #
    # Since docs/adr/0131 §13 the rail keeps the procedure and Koda's sent
    # opinions only, so a watched date ahead reads in `Teema käik`, marked
    # «Eesolev tähtaeg», and not on the rail.
    page = _text(signed_in.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})))
    assert 'id="teema-faktid"' not in page
    history = page[page.index('id="ajalugu-loend"') :]
    assert "Kooskõlastusringi lõpp" in history
    assert "Eesolev tähtaeg" in history


def test_the_matter_page_marks_a_cancelled_milestone(signed_in, specialist):
    from app.intelligence.services import cancel_important_date

    matter = factories.MatterFactory(owner=specialist)
    record = add_important_date(
        matter=matter,
        title="Ärajäänud ring",
        date_value=timezone.localdate() + timedelta(days=10),
        period_end=timezone.localdate() + timedelta(days=10),
        actor=specialist,
    )
    cancel_important_date(record=record, actor=specialist)

    # Nothing is deleted when a plan changes. A called-off expectation is part
    # of the file's history, so it reads in the chronology and is marked there —
    # and it is *not* on the process strip, which says where the file is going
    # (docs/adr/0074 §12).
    body = _text(signed_in.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})))
    assert "Ärajäänud ring" in body
    assert "Tühistatud" in body
    strip = body.split("tl-strip")[1].split("</div>")[0] if "tl-strip" in body else ""
    assert "Ärajäänud ring" not in strip


def test_a_reader_sees_the_facts_and_none_of_the_controls(client, specialist):
    # A day behind us, so the fact reads on this page at all. What the test is
    # about is the *controls*, and a date nobody has reached yet is no longer
    # printed on the Teema tab now that the process strip draws only major
    # procedural acts (docs/adr/0074 §12).
    matter = factories.MatterFactory(owner=specialist)
    add_important_date(
        matter=matter,
        title="Nähtav tähtaeg",
        date_value=date(2020, 5, 1),
        period_end=date(2020, 5, 1),
        actor=specialist,
    )
    reader = factories.UserFactory(role="READER")
    client.force_login(reader)

    body = _text(client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})))
    assert "Nähtav tähtaeg" in body
    assert "+ Lisa oluline tähtaeg" not in body
    assert "+ Lisa töövõit" not in body


def test_a_candidate_is_not_on_the_teema_page(signed_in, specialist):
    """A proposal awaiting somebody else's judgement is not a fact about the file
    (docs/adr/0074 §8). Its review is the department head's page."""
    matter = factories.MatterFactory(owner=specialist)
    add_work_victory_candidate(matter=matter, title="Kandidaat", actor=specialist)

    page = _text(signed_in.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})))
    assert "Töövõit" in page
    assert "Kandidaat" not in page


def _record_victory(client, matter, change):
    """The Teema page's own `+ Töövõit`."""
    return client.post(
        reverse("matters:add_work_victory", kwargs={"pk": matter.pk}),
        {"victory_change": change, "victory_date": "19.09.2026"},
        headers={"HX-Request": "true"},
    )


def test_adding_a_victory_from_the_matter_page_confirms_it(signed_in, specialist):
    """One click, one truthful row — no waiting to be approved by somebody.

    The person filling the form has already made the judgement the review step
    exists to make, and they did it on a Matter they may write to.
    """
    matter = factories.MatterFactory(owner=specialist)
    response = _record_victory(signed_in, matter, "Ettepanek võeti arvesse")

    assert response.status_code == 200
    record = matter.work_victories.get()
    assert record.status == WorkVictoryStatus.CONFIRMED
    assert record.created_by == specialist
    assert record.confirmed_by == specialist
    assert record.confirmed_at is not None

    events = ChangeEvent.objects.filter(object_id=record.pk)
    assert [event.event_type for event in events] == [ChangeEventType.WORK_VICTORY_CONFIRMED]
    assert events.get().payload["origin"] == "MANUAL"


def test_adding_a_victory_grants_no_right_over_somebody_elses_candidate(
    signed_in, specialist, department_head
):
    """The manual door must not quietly widen the review role."""
    matter = factories.MatterFactory(owner=specialist)
    _record_victory(signed_in, matter, "Minu võit")
    assert matter.work_victories.count() == 1
    candidate = add_work_victory_candidate(
        matter=matter, title="Masina pakkumine", actor=department_head
    )

    refused = signed_in.post(
        reverse(
            "intelligence:confirm_work_victory",
            kwargs={"matter_id": matter.pk, "pk": candidate.pk},
        )
    )
    assert refused.status_code == 403
    candidate.refresh_from_db()
    assert candidate.status == WorkVictoryStatus.CANDIDATE


# -- the write forms --------------------------------------------------------


def test_a_quarter_posted_from_the_form_stores_a_quarter(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    response = signed_in.post(
        reverse("intelligence:add_important_date", kwargs={"matter_id": matter.pk}),
        {"title": "Kooskõlastusring", "precision": "QUARTER", "quarter": "2", "year": "2027"},
    )

    assert response.status_code == 302
    record = matter.important_dates.get()
    assert record.date_precision == DatePrecision.QUARTER
    assert (record.date_value, record.period_end) == (date(2027, 4, 1), date(2027, 6, 30))
    assert record.display_date == "II kvartal 2027"


def test_a_quarter_with_no_year_is_refused_on_the_field_that_is_missing(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    response = signed_in.post(
        reverse("intelligence:add_important_date", kwargs={"matter_id": matter.pk}),
        {"title": "Kooskõlastusring", "precision": "QUARTER", "quarter": "2"},
    )

    assert response.status_code == 400
    assert matter.important_dates.count() == 0
    assert "Aasta on puudu." in _text(response)


def _correct_commencement(client, record, payload):
    return client.post(
        reverse(
            "intelligence:edit_effective_date",
            kwargs={"matter_id": record.matter_id, "pk": record.pk},
        ),
        {"revision": fact_revision(record), **payload},
    )


def test_a_general_order_commencement_refuses_an_offered_date(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    record = add_effective_date(
        matter=matter, kind=EffectiveDateKind.GENERAL_ORDER, actor=specialist
    )
    response = _correct_commencement(
        signed_in,
        record,
        {
            "kind": EffectiveDateKind.GENERAL_ORDER,
            "precision": "EXACT",
            "exact_date": "2026-01-01",
            "description": "rakendusmäärus",
        },
    )

    assert response.status_code == 400
    assert "ainult teadaoleva jõustumise" in _text(response)
    record.refresh_from_db()
    assert record.date_value is None
    assert record.description == ""


def test_a_general_order_commencement_saves_with_no_date(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    record = add_effective_date(
        matter=matter,
        kind=EffectiveDateKind.KNOWN_DATE,
        date_value=date(2027, 1, 1),
        period_end=date(2027, 1, 1),
        actor=specialist,
    )
    response = _correct_commencement(
        signed_in,
        record,
        {"kind": EffectiveDateKind.GENERAL_ORDER, "description": "rakendusmäärus"},
    )

    assert response.status_code == 302
    record.refresh_from_db()
    assert record.date_value is None
    assert record.display_when == "Jõustub üldises korras"


# -- adding from the Teema page ---------------------------------------------


def test_the_matter_page_records_both_facts_from_the_composer(signed_in, specialist):
    """`+ Jõustumine` and `+ Töövõit` are composer panels, and the only add
    forms these two facts have (docs/adr/0074 §7, §8)."""
    matter = factories.MatterFactory(owner=specialist)
    body = _text(signed_in.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})))

    assert 'id="teema-faktid"' not in body
    assert 'id="marge-joustumine"' in body
    assert 'id="marge-toovoit"' in body


@pytest.mark.parametrize("section", ["joustumine", "toovoidud"])
def test_the_old_add_addresses_are_gone(signed_in, specialist, section):
    matter = factories.MatterFactory(owner=specialist)
    assert signed_in.get(f"/teemad/{matter.pk}/{section}/lisa/").status_code == 404


def test_a_reader_is_offered_neither_add_form(client, specialist, reader):
    matter = factories.MatterFactory(owner=specialist)
    client.force_login(reader)

    body = _text(client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})))
    assert "Jõustumine" not in body
    assert "Töövõit" not in body


def test_the_edit_form_reopens_a_quarter_as_a_quarter(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    start, end = quarter_bounds(2027, 3)
    record = add_important_date(
        matter=matter,
        title="Kooskõlastusring",
        date_value=start,
        period_end=end,
        date_precision=DatePrecision.QUARTER,
        actor=specialist,
    )

    response = signed_in.get(
        reverse(
            "intelligence:edit_important_date",
            kwargs={"matter_id": matter.pk, "pk": record.pk},
        )
    )
    initial = response.context["form"].initial
    assert initial["precision"] == DatePrecision.QUARTER
    assert initial["quarter"] == "3"
    assert initial["year"] == 2027
    assert "exact_date" not in initial


def test_cancelling_through_the_form_keeps_the_record(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    record = add_important_date(
        matter=matter,
        title="Ärajäänud",
        date_value=date(2030, 5, 1),
        period_end=date(2030, 5, 1),
        actor=specialist,
    )

    response = signed_in.post(
        reverse(
            "intelligence:cancel_important_date",
            kwargs={"matter_id": matter.pk, "pk": record.pk},
        ),
        {"reason": "Ministeerium loobus"},
    )

    assert response.status_code == 302
    record.refresh_from_db()
    assert record.status == FactStatus.CANCELLED


def test_the_confirmation_page_states_what_is_being_claimed(client, specialist, department_head):
    matter = factories.MatterFactory(owner=specialist)
    record = add_work_victory_candidate(
        matter=matter, title="Ettepanek arvestati", actor=specialist
    )
    client.force_login(department_head)

    body = _text(
        client.get(
            reverse(
                "intelligence:confirm_work_victory",
                kwargs={"matter_id": matter.pk, "pk": record.pk},
            )
        )
    )
    assert "Ettepanek arvestati" in body
    assert "Teadmata periood" in body
    assert "Kinnita töövõiduks" in body
