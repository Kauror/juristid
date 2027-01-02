"""Osakond, Minu asjad and Statistika at scale, without changing what they say (JPERF-005).

The 2026-10-17 audit measured the three pages growing linearly with open Matters:
2.0–3.3 s for one user and 1.7–2.2 MB of HTML at 10,000 open Matters. The changes
this file holds:

* **«Muutusteta 30 p»** leaves out, by an index probe, the files that plainly
  moved since the cutoff before annotating the rest with the per-Matter
  correlated maxima (`activity.known_active_since`);
* the **capped lists** that annotate (Osakond's quiet interventions, Minu asjad's
  quiet rail) draw their slice on the primary key first (`activity.annotated_slice`);
* **Minu asjad** stopped annotating every open file on the desk twice (the
  rail's *Viimati muudetud*, since replaced by *Viimased tegevused*, which
  annotates nothing — app/matters/recent_activity.py), and its month figures
  compare timestamps with a plain range instead of a `AT TIME ZONE` cast
  (`start_of_local_day`), as do Osakond's *Tehtud* and `sent_submissions` (`local_day_range`);
* **Statistika** reads the work model only up to the end of the one window its
  two work figures can reach;
* **sent opinions** (2026-12-09, measured on production): Minu asjad's «arvamusi
  välja» reads the one reader for the desk's own Teemad instead of loading the
  department's 2,400 to count one person's, and a read of the whole register —
  Minu statistika, Osakond, Statistika — asks for it as a subquery rather than
  writing every Teema's id into six statements (`opinions._scope`);
* **render caps**: Minu asjad's portfolio and each Osakond *Eesolev* window
  draw at most a fixed number of rows, keep counting all of them, and open the
  rest in the register.

Each is held against the code it replaced, in the same test, on one world with
restricted and TEST Matters, a restricted entry that makes a file quiet for one
reader and not for another, and readers who see different things: the old
behaviour is patched back in and the page must render byte for byte the same.
The render caps are the one deliberate difference, and they are tested on their
own: below the cap nothing changes, above it the rows are the head of the same
order and every count is still the whole population.
"""

from __future__ import annotations

import datetime
import re
from typing import Any

import pytest
from django.db import connection
from django.db.models import Q
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app.core.dates import local_day_range, start_of_local_day
from app.core.enums import Visibility
from app.matters import activity, my_work
from app.matters import department_changes as dc
from app.matters import department_dashboard as dd
from app.matters import overview as ov
from app.matters import work_items as wi
from app.matters.entry_services import add_entry
from app.matters.enums import MatterDataClass
from app.matters.models import Entry
from app.reporting import opinions, overview_strip
from app.workflow.enums import DatePrecision, Disposition
from app.workflow.models import NextAction
from tests import factories

pytestmark = pytest.mark.django_db

#: PERFORMANCE-AUDIT.md §10, query counts (deterministic, so CI holds them).
#: Osakond +1 since docs/adr/0188: the rail asks once for commencement checks on
#: Teemad with no Vastutaja, for the holder of the management view.
#: +3 since the department calendar at the top of the rail and the remembered
#: Eesolev windows: the calendar's commencements and estimates, read once each
#: (its work is the page's own list), and the reader's remembered blocks, read
#: once for the page (app/accounts/disclosures.py).
#: −1 since the 2026-10-28 audit (D-03): «Uut läbi vaatamata» is counted once
#: for the strip and the rail, which had baked the duplicate into the 49.
#: +3 since one count of sent opinions (docs/adr/0214 §6, quality audit 2026-11-19): the
#: strip, the rail and the team table count from one read of the one reader — its
#: Teemad, their instruments, areas and senders, and the three sent records.
#: +13 for «Selle nädala ülevaade» (r97, docs/adr/0235), then +8 for the department's incoming
#: monitoring (one read of the five sources) and coverage: fixed reads, constant in the
#: size of the department — the 36- and 72-Teema worlds cost the same.
#: −20 since r100 (owner's decision of 2026-11-29): the pre-r97 Osakond is restored and
#: «Selle nädala ülevaade» is not built on it any more — measured 49–51.
# +1 since L-158 (live user test 10.12): the shared work model reads withdrawn-answer reviews.
OSAKOND_BUDGET = 53
#: Minu asjad +1 since the rail's Kalender (docs/adr/0158, amendment of
#: 2026-10-26): its commencements, read once; its work is the page's own list.
#: +1 since docs/adr/0120's amendment of 2026-10-27: planned and estimated
#: commencements left the work model and the calendar reads them once itself.
#: +10 since «Viimased tegevused» (owner's UX package, 2026-10-28): one capped
#: read per activity source (entries, sends, steps, Kaasamine, Märge, Väline
#: seisukoht, Ülevaade, the Matter's own closure/arrival, OneNote pages) and
#: one for the audit rows that group them — fixed, whatever the desk holds
#: (`tests/test_my_work_recent_activity.py`). «Minu viimased sissekanded»'s
#: one read went with it.
#: +3 since the one inbox (docs/adr/0198): the reader's notification
#: preferences, their pause setting and their own live deadline rows — read
#: once each, whatever the desk holds; «Uus asi» and «Kontrolli jõustumist»
#: keep the reads they already had.
#: +1 for «Lisa meeldetuletus» (owner, 2026-11-16): the reader's own due
#: reminders, one read whatever the desk holds. The rows' «!» markers reuse the
#: inbox the block reads, so the page still reads it once.
#: +1 for «Registris uus dokument» (docs/adr/0217 §6): the reader's own unread
#: register notices, one read whatever the desk holds.
#: +5 for the foldout's «arvamusi välja» from the one reader (docs/adr/0214 §6):
#: one read of its Teemad and sent records, whatever the desk holds.
#: +1 for «Uued eelnõud registrites» (docs/adr/0218 §7): the reader's own unread
#: notice of the nightly sweep, one read whatever the desk holds (the audience
#: and the list's state are conditions inside it, not reads of their own).
#: +1 for «Monitooring» on the bar (docs/adr/0219): for anybody but the head,
#: whether the head opened the tab to everyone — one row, read once per page.
#: +31 for «Selle nädala ülevaade» (r97, docs/adr/0235): one `load_series` read of the
#: person's history (shared by the current and the previous week and by the previews),
#: plus the week's ended actions, reviews, requests and commencements. Constant in the
#: size of the desk — the 36- and 72-Teema worlds cost the same.
#: −30 since r100 (owner's decision of 2026-11-29, audit PERF-01): the pre-r97 Minu
#: asjad is restored and the band — with its second department-wide read of the sent
#: opinions inside `load_series` — is not built on it any more. Measured 54.
MINU_ASJAD_BUDGET = 56  # L-158 +1
#: Statistika +1 since the UX package of 2026-10-28: «Mida need arvud
#: tähendavad» is a remembered block, and the reader's saved block states are
#: read once per request (app/accounts/disclosures.py).
#: −1 since the 2026-10-28 audit (D-02): «teemat töövõiduga» is counted once for
#: the strip and the rail.
#: +6 since Seis counts sent opinions from the one reader (docs/adr/0214 §6): one
#: read for the page's period and one for the rail's calendar year.
#: +1 for «Monitooring» on the bar (docs/adr/0219), as Minu asjad.
STATISTIKA_BUDGET = 41  # L-158 +1
#: Teemad (the register) on the same world. Its per-row flatness is
#: `tests/test_matter_workflow.py::test_the_register_does_not_query_per_row`;
#: this is the page's whole count, measured at 27 after D-04 (one organisation
#: catalogue read for the three choosers, one worker list for the row control
#: and `colleagues`), 30 before. +1 since the 2026-11-02 package (ADR 0200):
#: Täpsem otsing's «Õigusakt» checkbox group reads the legal-instrument
#: vocabulary once — a fixed cost of the page, never per row.
#: +1 for «Monitooring» on the bar (docs/adr/0219), as Minu asjad.
#: +1 for «Minu vaated» (UX-007, docs/adr/0222): the signed-in person's own saved
#: views, read once for the chip strip — a fixed cost of the page, measured the
#: same at 36 and 72 rows, never per row.
#: +1 for the scheduled steps the «Järgmiseks» cell names (22.12.2026, P3-022): one
#: prefetch for the page, never per row.
#: +1 for whether Lovable alone may set the owner of the page's ownerless rows
#: (26.12.2026): one read, only when the page shows such a row, never per row.
#: 33 since 02.01.2027: the «Failid teemata» tab's figure, one count (docs/adr/0289).
TEEMAD_BUDGET = 33


def _days_ago(days: int) -> datetime.datetime:
    return timezone.now() - datetime.timedelta(days=days)


def _world(specialist, other_specialist, organisation, *, count: int = 36) -> list[Any]:
    """Open work that differs in every way the three pages read.

    Restricted and TEST Matters; three owners (one of them nobody); files whose
    last activity is old (an entry, or only the received date), recent (an
    entry, a step a person set, a sent opinion, a recent arrival) or old *except*
    for a restricted entry yesterday — quiet for a READER and not for a
    specialist. Steps due in the past, this week, next month and far ahead, one
    recorded to a month; response deadlines on half of them.
    """
    today = timezone.localdate()
    matters = []
    for index in range(count):
        matter = factories.MatterFactory(
            owner=(specialist, other_specialist, None)[index % 3],
            title=("Ärimaksu", "Õigusabi", "Zooloogia", "keskkonnatasu")[index % 4]
            + f" eelnõu {index:02d}",
            visibility=Visibility.RESTRICTED if index % 7 == 0 else Visibility.NORMAL,
            data_class=MatterDataClass.TEST if index % 5 == 1 else MatterDataClass.REAL,
            received_date=today - datetime.timedelta(days=3 if index % 11 == 0 else 90),
            response_deadline=(
                today + datetime.timedelta(days=(index * 3) % 50 - 12) if index % 2 == 0 else None
            ),
            source_organisations=[organisation],
        )
        shape = index % 4
        if shape == 0:
            add_entry(
                matter=matter, body="<p>Vana</p>", author=specialist, occurred_at=_days_ago(60)
            )
        elif shape == 1:
            add_entry(matter=matter, body="<p>Uus</p>", author=specialist, occurred_at=_days_ago(2))
        elif shape == 2:
            add_entry(
                matter=matter, body="<p>Vana</p>", author=specialist, occurred_at=_days_ago(45)
            )
            add_entry(
                matter=matter,
                body="<p>Piiratud</p>",
                author=specialist,
                occurred_at=_days_ago(1),
                visibility_override=Visibility.RESTRICTED,
            )
        if index % 3 == 1:
            offset = (-20, -3, 2, 25, 140)[index % 5]
            action = factories.NextActionFactory(
                matter=matter,
                target_date=today + datetime.timedelta(days=offset),
                date_precision=DatePrecision.MONTH if index % 9 == 7 else DatePrecision.EXACT,
                responsible=matter.owner,
                created_by=specialist,
            )
            if index % 2:
                # A step a person set long ago does not make the file recent.
                NextAction.objects.filter(pk=action.pk).update(created_at=_days_ago(40))
        if index % 10 == 7:
            factories.send_opinion_through_services(matter, specialist)
        matters.append(matter)
    closed = factories.MatterFactory(
        owner=specialist,
        title="Suletud eelnõu",
        is_open=False,
        disposition=Disposition.COMPLETED,
        closed_at=_days_ago(1),
    )
    matters.append(closed)
    return matters


_TOKENS = [
    (
        re.compile(r'name="csrfmiddlewaretoken" value="[^"]+"'),
        'name="csrfmiddlewaretoken" value=""',
    ),
    (re.compile(r'name="salvestus" value="[^"]+"'), 'name="salvestus" value=""'),
]


def _html(response) -> str:
    assert response.status_code == 200
    text = response.content.decode()
    for pattern, replacement in _TOKENS:
        text = pattern.sub(replacement, text)
    return text


def _old_behaviour(monkeypatch) -> None:
    """Put back, for the length of a `monkeypatch.context()`, what each change replaced."""

    def old_slice(queryset, user, *order, limit):
        return list(activity.annotate_last_activity(queryset, user).order_by(*order)[:limit])

    def old_day_range(field, first, last=None):
        condition = Q(**{f"{field}__date__gte": first})
        if last is not None:
            condition &= Q(**{f"{field}__date__lte": last})
        return condition

    reading = wi.work_items

    monkeypatch.setattr(activity, "known_active_since", lambda user, since: Q(pk__in=[]))
    monkeypatch.setattr(ov, "annotated_slice", old_slice)
    monkeypatch.setattr(my_work, "annotated_slice", old_slice)
    for module in (dd, dc, ov, my_work, activity):
        monkeypatch.setattr(module, "local_day_range", old_day_range)
    monkeypatch.setattr(
        overview_strip.work_items,
        "work_items",
        lambda user, *, today=None, responsible=None, latest=None: reading(
            user, today=today, responsible=responsible
        ),
    )
    monkeypatch.setattr(my_work, "PORTFOLIO_LIMIT", 10**9)
    monkeypatch.setattr(dd, "UPCOMING_LIMIT", 10**9)
    # Sent opinions as they were read until 2026-12-09: always the whole
    # register, and every Teema's id written into each statement.
    whole_register = opinions.matter_facts
    monkeypatch.setattr(opinions, "matter_facts", lambda user, only=None: whole_register(user))
    monkeypatch.setattr(opinions, "_scope", lambda user, matters, known: list(known))


PAGES = [
    ("department_head", "matters:department", None),
    ("department_head", "matters:department", {"vaade": "valdkonniti"}),
    ("specialist", "matters:department", None),
    ("reader", "matters:department", None),
    ("specialist", "matters:my_work", None),
    ("other_specialist", "matters:my_work", {"vaade": "jargmiseta"}),
    ("department_head", "matters:person_work", "specialist"),
    ("specialist", "matters:my_statistics", None),
    ("other_specialist", "matters:my_statistics", {"periood": "aasta", "naitaja": "saadetud"}),
    ("department_head", "matters:my_statistics", {"periood": "kuu"}),
    ("specialist", "reporting:dashboard", None),
    ("department_head", "reporting:dashboard", {"periood": "koik"}),
]


@pytest.mark.parametrize(("who", "route", "extra"), PAGES)
def test_each_page_renders_what_the_code_it_replaced_rendered(
    client,
    specialist,
    other_specialist,
    department_head,
    reader,
    organisation,
    monkeypatch,
    who,
    route,
    extra,
):
    """Old against new, byte for byte, on the same world in the same test."""
    people = {
        "specialist": specialist,
        "other_specialist": other_specialist,
        "department_head": department_head,
        "reader": reader,
    }
    _world(specialist, other_specialist, organisation)
    client.force_login(people[who])
    if route == "matters:person_work":
        url, params = reverse(route, kwargs={"pk": people[extra].pk}), {}
    else:
        url, params = reverse(route), extra or {}

    new = _html(client.get(url, params))
    with monkeypatch.context() as old:
        _old_behaviour(old)
        before = _html(client.get(url, params))

    assert new == before


def test_a_restricted_entry_keeps_a_file_active_for_every_reader_alike(
    specialist, other_specialist, reader, administrator, organisation
):
    """A restricted entry yesterday makes a file active for every authorized reader.

    It used to make the file active for the specialist and quiet for a READER,
    which is what let the comparison below fail. Since docs/adr/0181 a READER
    sees yesterday's entry too, so the two populations are one; an
    administrator without a business role has no quiet files at all.
    """
    matters = _world(specialist, other_specialist, organisation)
    # Old work and a restricted entry yesterday (shape 2), on a NORMAL Matter.
    restricted_activity = [
        m
        for index, m in enumerate(matters[:-1])
        if index % 4 == 2 and m.visibility == Visibility.NORMAL
    ]

    for_specialist = set(wi.quiet_matters(specialist))
    for_reader = set(wi.quiet_matters(reader))

    assert for_reader == for_specialist
    # The restricted entry is what keeps these active, for both alike.
    kept_active = [m for m in restricted_activity if m.pk not in for_specialist]
    assert kept_active
    assert set(wi.quiet_matters(administrator)) == set()


def _old_quiet(user, today):
    """`work_items.quiet_matters` as it stood: every open file annotated, as Matters."""
    cutoff = today - datetime.timedelta(days=wi.QUIET_DAYS)
    quiet = []
    for matter in activity.annotate_last_activity(wi.open_matters(user), user):
        fact = activity.activity_of(matter)
        if fact is not None and fact.occurred_on < cutoff:
            quiet.append(matter.pk)
    return quiet


@pytest.mark.parametrize("who", ["specialist", "reader", "department_head"])
def test_the_quiet_population_is_the_one_every_file_annotated_would_give(
    specialist, other_specialist, reader, department_head, organisation, who
):
    """The probe only skips work, and values read as values: the same ids as before."""
    _world(specialist, other_specialist, organisation)
    user = {"specialist": specialist, "reader": reader, "department_head": department_head}[who]
    today = timezone.localdate()

    new = wi.quiet_matters(user, today)
    before = _old_quiet(user, today)

    assert sorted(map(str, new)) == sorted(map(str, before))
    assert new, "the world must hold quiet files, or the comparison proves nothing"


def _old_work_items(user, today, responsible=None, latest=None):
    """`work_items.work_items` as it stood: every row joining its people and stage."""
    actions = wi.dated_actions(user, responsible=responsible)
    deadlines = wi.important_deadlines(user, owner=responsible)
    responses = wi.outstanding_response_deadlines(user, owner=responsible)
    waits = wi.dated_feedback_waits(user, owner=responsible)
    if latest is not None:
        actions = actions.filter(target_date__lte=latest)
        deadlines = deadlines.filter(date_value__lte=latest)
        responses = responses.filter(response_deadline__lte=latest)
        waits = waits.filter(feedback_deadline__lte=latest)
    action_rows = list(actions)
    subjects = wi.follow_up_subjects(action_rows, user)
    items = [
        wi.action_item(action, today, subject=subjects.get(action.follow_up_id))
        for action in action_rows
    ]
    items += [wi._deadline_item(record, today) for record in deadlines]
    items += [wi._response_deadline_item(matter, today) for matter in responses]
    items += [wi.feedback_wait_item(engagement, today) for engagement in waits]
    return wi.sort_items(items)


def _described(items):
    """Every field of every item, and what its Matter, owner, stage and person say."""
    return [
        (
            item,
            item.matter.pk,
            item.matter.title,
            getattr(item.matter.owner, "pk", None),
            getattr(item.matter.owner, "display_name", None),
            getattr(item.matter.stage, "pk", None),
            getattr(item.matter.stage, "label_et", None),
            getattr(item.responsible, "pk", None),
            getattr(item.responsible, "display_name", None),
        )
        for item in items
    ]


@pytest.mark.parametrize("who", ["specialist", "reader", "department_head"])
def test_the_work_model_is_the_one_the_joins_built(
    specialist, other_specialist, reader, department_head, organisation, stage, who
):
    """People and stages read once give every row what its own join gave it."""
    matters = _world(specialist, other_specialist, organisation)
    for matter in matters[:12]:
        matter.stage = stage
        matter.save(update_fields=["stage"])
    user = {"specialist": specialist, "reader": reader, "department_head": department_head}[who]
    today = timezone.localdate()

    assert _described(wi.work_items(user, today=today)) == _described(_old_work_items(user, today))
    mine = wi.work_items(user, today=today, responsible=specialist)
    assert _described(mine) == _described(_old_work_items(user, today, responsible=specialist))
    bounded = wi.work_items(user, today=today, latest=today + datetime.timedelta(days=30))
    assert _described(bounded) == _described(
        _old_work_items(user, today, latest=today + datetime.timedelta(days=30))
    )
    assert any(item.matter.stage is not None for item in mine + bounded)


def test_the_quiet_probe_spares_the_annotation_for_files_that_moved(
    specialist, other_specialist, organisation
):
    """The annotated read covers only the files the probe could not settle."""
    matters = _world(specialist, other_specialist, organisation)
    with CaptureQueriesContext(connection) as captured:
        wi.quiet_matters(specialist)

    (annotated,) = [
        q["sql"] for q in captured.captured_queries if 'AS "activity_entry_at"' in q["sql"]
    ]
    assert "NOT (" in annotated and "EXISTS" in annotated
    assert len(matters) > 0


# ---------------------------------------------------------------------------
# Local-day ranges
# ---------------------------------------------------------------------------


def test_a_local_day_range_is_the_same_rows_as_the_date_cast(specialist, normal_matter):
    """Around Tallinn midnight and across the October DST change, both spellings agree."""
    tallinn_midnights = [
        start_of_local_day(datetime.date(2026, 10, 1)),
        start_of_local_day(datetime.date(2026, 10, 25)),  # DST ends that night
        start_of_local_day(datetime.date(2026, 10, 26)),
        start_of_local_day(datetime.date(2026, 3, 29)),  # DST starts that night
    ]
    for midnight in tallinn_midnights:
        for delta in (-1, 0, 1):
            add_entry(
                matter=normal_matter,
                body="<p>Piiril</p>",
                author=specialist,
                occurred_at=midnight + datetime.timedelta(seconds=delta),
            )
    entries = Entry.objects.filter(matter=normal_matter)
    days = [datetime.date(2026, 3, 28), datetime.date(2026, 3, 29), datetime.date(2026, 10, 1)]
    days += [datetime.date(2026, 10, 25), datetime.date(2026, 10, 26), datetime.date(2026, 9, 30)]
    for first in days:
        assert set(entries.filter(occurred_at__gte=start_of_local_day(first))) == set(
            entries.filter(occurred_at__date__gte=first)
        ), first
        for last in days:
            ranged = set(entries.filter(local_day_range("occurred_at", first, last)))
            cast = set(entries.filter(occurred_at__date__gte=first, occurred_at__date__lte=last))
            assert ranged == cast, (first, last)


def test_the_month_figures_no_longer_cast_every_entry_to_a_local_date(specialist, organisation):
    """The person's entries this month are counted by a plain range on `occurred_at`."""
    matter = factories.MatterFactory(owner=specialist, source_organisations=[organisation])
    add_entry(matter=matter, body="<p>Kirje</p>", author=specialist)
    with CaptureQueriesContext(connection) as captured:
        my_work.person_stats(specialist, specialist, timezone.localdate())

    counted = [q["sql"] for q in captured.captured_queries if 'FROM "matters_entry"' in q["sql"]]
    assert counted
    assert not any("AT TIME ZONE" in sql for sql in counted), counted


# ---------------------------------------------------------------------------
# Render caps (the deliberate, visible change)
# ---------------------------------------------------------------------------


def test_the_portfolio_renders_the_head_of_its_order_and_counts_the_whole_desk(
    client, specialist, other_specialist, organisation, monkeypatch
):
    _world(specialist, other_specialist, organisation)
    whole = my_work.build_my_work(specialist).portfolio
    monkeypatch.setattr(my_work, "PORTFOLIO_LIMIT", 4)
    capped = my_work.build_my_work(specialist).portfolio

    assert whole.beyond_cap == 0
    assert [row.matter.pk for row in capped.rows] == [row.matter.pk for row in whole.rows[:4]]
    assert capped.count == whole.count == len(whole.rows) > 4
    assert capped.total == whole.total
    assert capped.beyond_cap == whole.count - 4
    assert [chip.count for chip in capped.chips] == [chip.count for chip in whole.chips]

    client.force_login(specialist)
    page = _html(client.get(reverse("matters:my_work")))
    assert f"Siin on 4 esimest {whole.count}-st." in page
    assert f'href="{whole.register_url.replace("&", "&amp;")}"' in page


def test_an_eesolev_window_renders_its_head_and_still_counts_every_deadline(
    client, specialist, other_specialist, department_head, organisation, monkeypatch
):
    _world(specialist, other_specialist, organisation)
    groups = {group.key: group for group in dd.upcoming_groups(department_head)}
    window = max(groups.values(), key=lambda group: group.count)
    assert window.count > 2
    assert window.rendered == window.items and window.beyond_cap == 0

    monkeypatch.setattr(dd, "UPCOMING_LIMIT", 2)
    capped = {group.key: group for group in dd.upcoming_groups(department_head)}[window.key]

    assert capped.rendered == window.items[:2]
    assert capped.count == window.count
    assert capped.beyond_cap == window.count - 2

    client.force_login(department_head)
    page = _html(client.get(reverse("matters:department")))
    assert f"Siin on 2 esimest {window.count}-st." in page
    assert capped.url.replace("&", "&amp;") in page


# ---------------------------------------------------------------------------
# Budgets
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("who", "route", "budget"),
    [
        ("department_head", "matters:department", OSAKOND_BUDGET),
        ("specialist", "matters:my_work", MINU_ASJAD_BUDGET),
        ("specialist", "reporting:dashboard", STATISTIKA_BUDGET),
        ("specialist", "matters:matter_list", TEEMAD_BUDGET),
    ],
)
@pytest.mark.parametrize("population", [36, 72])
def test_each_page_stays_within_its_query_budget(
    client,
    specialist,
    other_specialist,
    department_head,
    organisation,
    who,
    route,
    budget,
    population,
):
    """PERFORMANCE-AUDIT.md §10, flat in the number of open Matters."""
    _world(specialist, other_specialist, organisation, count=population)
    client.force_login({"specialist": specialist, "department_head": department_head}[who])
    with CaptureQueriesContext(connection) as captured:
        response = client.get(reverse(route))
    assert response.status_code == 200
    assert len(captured.captured_queries) <= budget


# ---------------------------------------------------------------------------
# Sent opinions: the desk's own, and the register never written out (2026-12-09)
# ---------------------------------------------------------------------------
#
# Measured on production with 2,386 Teemad: Minu asjad spent 0.3 s of its 0.7 s
# building every Teema's opinion facts to count one person's, and each of the
# six statements behind a department-wide read carried 100 kB of ids.


@pytest.mark.parametrize("who", ["specialist", "other_specialist", "reader", "department_head"])
def test_a_desks_sent_opinions_are_the_registers_count_for_that_person(
    specialist, other_specialist, reader, department_head, organisation, monkeypatch, who
):
    """«arvamusi välja» for every desk a reader may open, new against old.

    The world sends one opinion on a restricted Teema of one specialist and one
    on an ordinary Teema of the other, so a reader who may not see the first
    and one who may are both counted.
    """
    viewer = {
        "specialist": specialist,
        "other_specialist": other_specialist,
        "reader": reader,
        "department_head": department_head,
    }[who]
    _world(specialist, other_specialist, organisation)
    today = timezone.localdate()

    counted = set()
    for subject in (specialist, other_specialist, reader):
        new = my_work.person_stats(viewer, subject, today)
        with monkeypatch.context() as old:
            _old_behaviour(old)
            before = my_work.person_stats(viewer, subject, today)
        assert new == before
        counted.add(new.year[0].value)
    # Not a comparison of zeroes: somebody's desk has a sent opinion.
    assert counted - {0}


def test_minu_asjad_reads_sent_opinions_for_the_desk_only(
    client, specialist, other_specialist, organisation, monkeypatch
):
    _world(specialist, other_specialist, organisation)
    read = []
    reader = opinions.matter_facts

    def recorded(user, only=None):
        facts = reader(user, only)
        read.append(facts)
        return facts

    monkeypatch.setattr(opinions, "matter_facts", recorded)
    client.force_login(specialist)
    assert client.get(reverse("matters:my_work")).status_code == 200

    (facts,) = read
    assert facts
    assert {fact.owner_id for fact in facts.values()} == {specialist.pk}


@pytest.mark.parametrize("route", ["matters:my_work", "matters:my_statistics"])
def test_no_statement_of_a_persons_page_grows_with_the_register(
    client, specialist, other_specialist, organisation, route
):
    """Forty more Teemad on nobody's desk add nothing to what a person's page sends.

    A statement that names the register's Teemad one by one is 38 characters
    longer for each of them — 100 kB on production — and that is what this
    holds off: the same statements, the same length, whatever the register
    holds. (Osakond is not held to it: a Teema with no Vastutaja is that
    page's own content.)
    """
    _world(specialist, other_specialist, organisation)
    client.force_login(specialist)
    url = reverse(route)

    def sent() -> list[int]:
        with CaptureQueriesContext(connection) as captured:
            assert client.get(url).status_code == 200
        return [len(query["sql"]) for query in captured.captured_queries]

    before = sent()
    for index in range(40):
        factories.MatterFactory(
            owner=None,
            title=f"Kellegi teise eelnõu {index:02d}",
            received_date=timezone.localdate() - datetime.timedelta(days=200),
            source_organisations=[organisation],
        )
    assert sent() == before


# ---------------------------------------------------------------------------
# The statements the 2026-10-28 audit found sent twice (D-02, D-03, D-04)
# ---------------------------------------------------------------------------
#
# Narrow on purpose: each names one statement a page used to send twice, not a
# blanket «no SQL repeats» rule — a page may legitimately ask one question in
# two places as long as it is a cheap and deliberate choice.


def _statements(client, user, url):
    client.force_login(user)
    with CaptureQueriesContext(connection) as captured:
        response = client.get(url)
    assert response.status_code == 200
    return [q["sql"] for q in captured.captured_queries]


def _repeated(statements, *needles):
    """Statements containing every needle that were sent more than once."""
    matching = [sql for sql in statements if all(needle in sql for needle in needles)]
    assert matching, f"no statement matched {needles}; the check proves nothing"
    return {sql[:200]: matching.count(sql) for sql in set(matching) if matching.count(sql) > 1}


def test_statistika_counts_the_work_victories_once(
    client, specialist, other_specialist, organisation
):
    """D-02: the strip's and the rail's «teemat töövõiduga» are one count."""
    _world(specialist, other_specialist, organisation)
    statements = _statements(client, specialist, reverse("reporting:dashboard"))

    victory_counts = [
        sql
        for sql in statements
        if 'SELECT COUNT(*) AS "__count" FROM "matters_matter"' in sql
        and "intelligence_matterworkvictory" in sql
    ]
    assert len(victory_counts) == 1


def test_osakond_sends_no_matter_count_twice(
    client, specialist, other_specialist, department_head, organisation
):
    """D-03: «Uut läbi vaatamata» on the strip and the rail is one count."""
    _world(specialist, other_specialist, organisation)
    statements = _statements(client, department_head, reverse("matters:department"))

    assert _repeated(statements, 'SELECT COUNT(*) AS "__count" FROM "matters_matter"') == {}


def test_teemad_reads_the_catalogue_and_the_workers_once(
    client, specialist, other_specialist, organisation
):
    """D-04: three choosers, one catalogue read; one worker list for the page."""
    _world(specialist, other_specialist, organisation)
    statements = _statements(client, specialist, reverse("matters:matter_list"))

    assert _repeated(statements, 'FROM "organisations_organisation"') == {}
    assert _repeated(statements, 'FROM "accounts_user"', '"accounts_user"."is_staff"') == {}


def test_a_colleagues_desk_reads_the_workers_once(
    client, specialist, other_specialist, department_head, organisation
):
    """D-04: the switcher's people are the page's `colleagues`."""
    _world(specialist, other_specialist, organisation)
    url = reverse("matters:person_work", kwargs={"pk": specialist.pk})
    statements = _statements(client, department_head, url)

    assert _repeated(statements, 'FROM "accounts_user"', '"accounts_user"."is_staff"') == {}


@pytest.mark.parametrize("who", ["specialist", "reader", "department_head"])
@pytest.mark.parametrize("narrowed", [False, True])
def test_a_large_set_asked_by_subquery_reads_the_facts_its_ids_did(
    specialist, other_specialist, reader, department_head, organisation, monkeypatch, who, narrowed
):
    """Statistika's whole register, or one lawyer's part of it, both ways (2026-12-09).

    Above `opinions.SCOPE_BY_ID_LIMIT` Teemad the reads ask for the reader's
    register as a subquery and skip what the caller did not bring. With the
    limit at zero every set goes that way; with it past the world every set is
    named by its ids, as before. Sent, declined and deadlines must not differ.
    """
    viewer = {"specialist": specialist, "reader": reader, "department_head": department_head}[who]
    _world(specialist, other_specialist, organisation)
    known = opinions.matter_facts(viewer)
    if narrowed:
        known = {k: m for k, m in known.items() if m.owner_id == other_specialist.pk}

    def read() -> tuple[Any, ...]:
        return (
            opinions.opinion_facts(viewer, known),
            opinions.declined_facts(viewer, known),
            opinions.matter_deadlines(viewer, known),
        )

    monkeypatch.setattr(opinions, "SCOPE_BY_ID_LIMIT", 0)
    by_subquery = read()
    monkeypatch.setattr(opinions, "SCOPE_BY_ID_LIMIT", 10_000)
    by_ids = read()
    assert by_subquery == by_ids
    assert known and (by_ids[0] or by_ids[2])
