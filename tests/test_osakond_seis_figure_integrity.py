"""Osakond and Statistika figures: counted before caps, N dates, real data, Estonian words.

Package PK-01 of the r99 audit corrections. Each figure here already had a
definition; these tests hold the number to it:

* **DATA-06** — «Vajab sekkumist · N rida» is every row, not the length of the
  list capped at `INTERVENTION_LIMIT`.
* **DATA-07** — Tehtud's «N teemat suletud» / «N sissekannet» are counted before
  the rows are capped at `DIGEST_LIMIT`.
* **CODE-02 / UX-12** — Tehtud's rows and its «suletud» count leave TEST Teemad
  out, as the sent count beside them (the one reader) already does.
* **DATA-08 / DATA-09 / CODE-06** — every «N päeva» window holds N dates, today
  included (`last_of_n_days` / `last_days`; owner's decision 2026-10-14,
  docs/adr/0158 §4 amendment, docs/adr/0159 §5): Osakond's «uut läbi
  vaatamata» (14), Statistika's «tähtaeg 30 p jooksul», Minu tähtajad and Minu
  jõustumised «Järgmised 30 päeva».
* **UX-05** — a count and its noun agree («1 arvamus», «2 arvamust») and the
  Statistika period reads as a phrase («käesoleval aastal»).

The expected numbers are worked out from each fixture by hand.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.utils import timezone

from app.core.dates import format_estonian_date
from app.intelligence import commencements
from app.matters import department as dep
from app.matters import department_changes as dc
from app.matters import department_dashboard as dd
from app.matters import my_dates
from app.matters import overview as ov
from app.matters.closure_services import close_matter
from app.matters.enums import MatterDataClass
from app.matters.matter_create_services import create_matter
from app.matters.models import Matter
from app.matters.register_filters import register_population
from app.reporting import overview_strip
from app.reporting.context import ReportingContext, parse_period
from app.reporting.selectors import management
from app.submissions.enums import SubmissionStatus
from app.workflow.enums import ActionKind, DateSemantics, Disposition
from app.workflow.services import set_next_action
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture
def today() -> date:
    return timezone.localdate()


def _close_in_bulk(matters: list[Matter]) -> None:
    """Close many FULL Teemad today in one statement (the closure constraint's fields)."""
    Matter.objects.filter(pk__in=[m.pk for m in matters]).update(
        is_open=False, closed_at=timezone.now(), disposition=Disposition.COMPLETED
    )


# ---------------------------------------------------------------------------
# DATA-06 — «Vajab sekkumist · N rida»
# ---------------------------------------------------------------------------


def test_intervention_total_counts_every_row_beyond_the_sixty_shown(
    client, department_head, specialist, today
):
    """63 owned Teemad without a next step and 2 without an owner: 65 rows, 60 listed."""
    factories.MatterFactory.create_batch(63, owner=specialist)
    factories.MatterFactory.create_batch(2, owner=None)
    expected_rows = 63 + 2

    page = dep.build_department(department_head, is_head=True, today=today)

    assert len(page.interventions) == ov.INTERVENTION_LIMIT
    assert page.intervention_total == expected_rows
    client.force_login(department_head)
    body = client.get("/osakond/").content.decode()
    assert re.search(r'ovsection__meta">(\d+) teemat', body).group(1) == str(expected_rows)


def test_intervention_total_below_the_cap_is_the_list_length(department_head, specialist, today):
    factories.MatterFactory.create_batch(3, owner=specialist)
    factories.MatterFactory(owner=None)

    rows, total = ov.intervention_rows_and_total(
        department_head, today, [], pop=ov.Populations.for_user(department_head)
    )

    assert total == len(rows) == 4


# ---------------------------------------------------------------------------
# DATA-07 — Tehtud's numbers are counted before the 200-row cap
# ---------------------------------------------------------------------------


def test_tehtud_counts_closures_and_entries_beyond_the_row_cap(department_head, specialist, today):
    over_the_cap = dd.DIGEST_LIMIT + 3
    _close_in_bulk(factories.MatterFactory.create_batch(over_the_cap, owner=specialist))
    noted = factories.MatterFactory(owner=specialist)
    factories.EntryFactory.create_batch(over_the_cap, matter=noted, author=specialist)

    page = dep.build_department(department_head, is_head=True, today=today)

    assert page.digest.closed == over_the_cap
    assert page.digest.entries == over_the_cap
    # The rows stay capped: the disclosure is still a page somebody renders.
    assert sum(1 for row in page.digest.rows if row.kind == "closed") == dd.DIGEST_LIMIT


# ---------------------------------------------------------------------------
# CODE-02 / UX-12 — TEST Teemad are not Tehtud's output
# ---------------------------------------------------------------------------


def test_tehtud_rows_and_closed_count_leave_test_teemad_out(
    department_head, specialist, today, capture_evidence
):
    real = create_matter(title="Päris suletud", owner=specialist, actor=specialist)
    test = create_matter(title="TEST suletud", owner=specialist, actor=specialist)
    test_sent = create_matter(title="TEST saadetud", owner=specialist, actor=specialist)
    Matter.objects.filter(pk__in=[test.pk, test_sent.pk]).update(data_class=MatterDataClass.TEST)
    for matter in (real, test):
        close_matter(
            matter=Matter.objects.get(pk=matter.pk),
            disposition=Disposition.COMPLETED,
            actor=specialist,
        )
    version = capture_evidence(test_sent, b"%PDF-1.4 synthetic", "arvamus.pdf", "application/pdf")
    factories.SubmissionFactory(
        matter=test_sent,
        status=SubmissionStatus.SENT,
        sent_at=timezone.now(),
        final_version=version,
        sent_by=specialist,
    )

    page = dep.build_department(department_head, is_head=True, today=today)
    titles = {row.text for row in page.digest.rows}

    assert page.digest.closed == 1
    assert "Päris suletud" in titles
    assert "TEST suletud" not in titles
    assert "TEST saadetud" not in titles
    # The sent count is the one reader's, which already leaves TEST out.
    assert page.digest.sent == 0
    # Muudatused prints Tehtud's own digest for the same window.
    changes = dc.build_changes(department_head, params={}, today=today)
    assert changes.outputs is not None and changes.outputs.closed == 1


# ---------------------------------------------------------------------------
# DATA-09 — «uut läbi vaatamata» is the last 14 dates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("days_ago", "counted"), [(13, True), (14, False)])
def test_unreviewed_window_holds_fourteen_dates(department_head, today, days_ago, counted):
    factories.MatterFactory(owner=None, received_date=today - timedelta(days=days_ago))

    params = dd._unreviewed_params(today)
    count = register_population(department_head, params, today=today).count()

    assert params["saabus_alates"] == format_estonian_date(today - timedelta(days=13))
    assert count == (1 if counted else 0)


# ---------------------------------------------------------------------------
# DATA-08 / DATA-09 — Statistika «tähtaeg 30 p jooksul» is 30 dates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("days_ahead", "counted"), [(29, True), (30, False)])
def test_statistika_thirty_day_deadline_row_holds_thirty_dates(
    department_head, specialist, today, days_ahead, counted
):
    matter = create_matter(title="Tähtajaga", owner=specialist, actor=specialist)
    set_next_action(
        matter=matter,
        text="Esita",
        kind=ActionKind.DO,
        date_semantics=DateSemantics.DEADLINE,
        target_date=today + timedelta(days=days_ahead),
        actor=specialist,
    )

    praegu = overview_strip.rail(department_head, today, {})[0]
    row = next(row for row in praegu.rows if row.caption == "tähtaeg 30 p jooksul")

    assert row.value == (1 if counted else 0)
    assert f"too_kuni={(today + timedelta(days=29)).isoformat()}" in row.url


# ---------------------------------------------------------------------------
# CODE-06 / DATA-09 — Minu tähtajad and Minu jõustumised «Järgmised 30 päeva»
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("days_ahead", "bucket"),
    [(29, my_dates.BUCKET_NEXT_30), (30, my_dates.BUCKET_LATER)],
)
def test_my_deadlines_next_thirty_days_bucket_holds_thirty_dates(days_ahead, bucket):
    today = date(2026, 11, 30)
    assert my_dates.bucket_of(today + timedelta(days=days_ahead), today) == bucket


def _effective_row(start: date, end: date) -> Any:
    return SimpleNamespace(start=start, end=end)


@pytest.mark.parametrize(
    ("start_offset", "end_offset", "inside"),
    [
        (0, 0, True),
        (29, 29, True),
        (30, 30, False),
        # A period that began yesterday is under way, not «next 30 days»: it is
        # «Hiljem» on Jõustumised too (containment, `commencements.bucket_of`).
        (-1, 10, False),
        (5, 40, False),
    ],
)
def test_my_commencements_next_thirty_days_agrees_with_jõustumised(
    start_offset, end_offset, inside
):
    today = date(2026, 12, 20)  # the window crosses the year end
    start, end = today + timedelta(days=start_offset), today + timedelta(days=end_offset)

    assert my_dates.in_next_30(_effective_row(start, end), today) is inside
    register_bucket = commencements.bucket_of(
        SimpleNamespace(date_value=start, period_end=end),  # type: ignore[arg-type]
        today,
    )
    assert (register_bucket == commencements.BUCKET_SOON) is inside


# ---------------------------------------------------------------------------
# UX-05 — a count and its noun agree; the period is a phrase
# ---------------------------------------------------------------------------


def _result(value: int) -> Any:
    return SimpleNamespace(value=value, has_value=True, drillthrough_url="/x/")


def _context(viewer: Any, period: str, today: date) -> ReportingContext:
    return ReportingContext(
        viewer=viewer,
        period=parse_period(period, today),
        today=today,
        now=timezone.now(),
    )


@pytest.mark.parametrize(
    ("value", "open_caption", "new_caption", "sent_caption", "victory_caption"),
    [
        (
            1,
            "avatud teema",
            "uus teema käesoleval aastal",
            "arvamus välja käesoleval aastal",
            "teema töövõiduga",
        ),
        (
            2,
            "avatud teemat",
            "uut teemat käesoleval aastal",
            "arvamust välja käesoleval aastal",
            "teemat töövõiduga",
        ),
    ],
)
def test_statistika_strip_captions_agree_with_their_numbers(
    department_head, value, open_caption, new_caption, sent_caption, victory_caption
):
    today = date(2026, 11, 30)
    results = {
        "ACTIVE_FULL_MATTERS": _result(value),
        "NEW_NATIVE_FULL_MATTERS": _result(value),
        "SUBMISSIONS_SENT": _result(value),
    }
    victory = overview_strip.Figure(value, "teemat töövõiduga", "/v/")

    captions = [
        figure.caption
        for figure in overview_strip.strip(
            results,
            department_head,
            today,
            "Käesolev aasta",
            context=_context(department_head, "kaesolev", today),
            victory=victory,
        )
    ]

    assert captions == [open_caption, new_caption, sent_caption, f"{victory_caption} 2026"]


@pytest.mark.parametrize(
    ("period", "phrase"),
    [
        ("kaesolev", "käesoleval aastal"),
        ("eelmine", "eelmisel aastal"),
        ("viimased5", "viimase 5 aasta jooksul"),
        ("koik", "kõigil aastatel"),
        ("2024", "2024. aastal"),
        ("2022-2024", "aastatel 2022–2024"),
    ],
)
def test_statistika_period_reads_as_a_phrase_after_a_count(department_head, period, phrase):
    today = date(2026, 11, 30)
    context = _context(department_head, period, today)
    assert overview_strip.period_phrase(context, context.period.label) == phrase


def test_period_phrase_without_a_context_is_the_label_lower_cased():
    assert overview_strip.period_phrase(None, "Käesolev aasta") == "käesolev aasta"


@pytest.mark.parametrize(
    ("count", "phrase"),
    [(1, "Perioodil saadetud 1 arvamus ei ole"), (3, "Perioodil saadetud 3 arvamust ei ole")],
)
def test_unnamed_opinions_note_agrees_with_its_number(count, phrase):
    assert management.unnamed_opinions_note(count).startswith(phrase)


def test_tehtud_summary_says_one_in_the_nominative(client, department_head, specialist, today):
    matter = create_matter(title="Üks suletud", owner=specialist, actor=specialist)
    close_matter(matter=matter, disposition=Disposition.COMPLETED, actor=specialist)
    factories.EntryFactory(matter=factories.MatterFactory(owner=specialist), author=specialist)

    client.force_login(department_head)
    body = client.get("/osakond/").content.decode()

    assert "<b>1</b> teema suletud" in body
    assert "<b>1</b> sissekanne" in body
    assert "<b>0</b> arvamust välja" in body
