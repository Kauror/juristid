"""QA-04 §3 and §5: the day a `Kohtumine` or a `Muu` happened is correctable —
kept in the revision chain, refused where it would say something untrue, and
never a side effect on anything else.

The four meanings stay apart: `occurred_at` is when it happened (corrected
here); `created_at` is when Juristid recorded it, and the author is who did —
neither moves; the correction itself is `edited_at` / `EntryRevision.edited_by`
/ the `ENTRY_EDITED` event; and nothing here is a moment somebody must act.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.dates import start_of_local_day
from app.core.errors import DomainError
from app.matters.entry_enums import EntryKind
from app.matters.models import Entry, EntryRevision, MatterPersonalNote
from app.matters.services import (
    ENTRY_DATE_AHEAD,
    ENTRY_DATE_NOT_CORRECTABLE,
    ENTRY_DATE_ON_CLOSED,
    EntryEditConflict,
    add_entry,
    edit_entry,
    entry_revision_token,
)
from app.matters.stage_episodes import episodes_of
from app.workflow.models import NextAction
from tests import factories

pytestmark = pytest.mark.django_db

TODAY = timezone.localdate()


def _dated(matter, author, kind=EntryKind.MEETING, day=None, body="<p>Arutelu ministeeriumis.</p>"):
    return add_entry(
        matter=matter,
        body=body,
        author=author,
        kind=kind,
        occurred_at=start_of_local_day(day or TODAY - timedelta(days=3)),
    )


def _url(entry):
    return reverse("matters:edit_entry", kwargs={"pk": entry.matter_id, "entry_id": entry.pk})


def _post(client, entry, **data):
    payload = {"body": entry.body, "revision": entry_revision_token(entry), **data}
    return client.post(_url(entry), payload, headers={"HX-Request": "true"})


# ---------------------------------------------------------------------------
# What the controls create (QA-04 §3: «first establish which record types»)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", [EntryKind.MEETING, EntryKind.OTHER])
def test_the_form_opens_on_the_stored_day(signed_in, normal_matter, specialist, kind):
    entry = _dated(normal_matter, specialist, kind=kind, day=date(2026, 9, 10))
    html = signed_in.get(_url(entry), headers={"HX-Request": "true"}).content.decode()
    assert "Toimumise kuupäev" in html
    assert "10.9.2026" in html


def test_a_note_keeps_its_body_only_form(signed_in, normal_matter, specialist):
    entry = add_entry(
        matter=normal_matter, body="<p>Märkus</p>", author=specialist, kind=EntryKind.NOTE
    )
    html = signed_in.get(_url(entry), headers={"HX-Request": "true"}).content.decode()
    assert "Toimumise kuupäev" not in html
    with pytest.raises(DomainError, match=ENTRY_DATE_NOT_CORRECTABLE):
        edit_entry(entry=entry, body=entry.body, occurred_on=TODAY - timedelta(days=9))


# ---------------------------------------------------------------------------
# The correction itself
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", [EntryKind.MEETING, EntryKind.OTHER])
def test_a_corrected_day_is_kept_in_the_revision_and_moves_nothing_else(
    signed_in, normal_matter, specialist, other_specialist, kind
):
    entry = _dated(normal_matter, other_specialist, kind=kind, day=date(2026, 11, 20))
    created_at, author, before = entry.created_at, entry.author_id, entry.occurred_at
    actions = NextAction.objects.filter(matter=normal_matter).count()
    episodes = [episode.pk for episode in episodes_of(normal_matter)]
    stage = normal_matter.stage_id

    response = _post(signed_in, entry, occurred_on="03.09.2026")

    assert response.status_code == 200
    assert response.headers.get("HX-Refresh") == "true", "the row moves, so the page is redrawn"
    entry.refresh_from_db()
    assert entry.occurred_at == start_of_local_day(date(2026, 9, 3))
    assert (entry.created_at, entry.author_id) == (created_at, author)
    revision = EntryRevision.objects.get(entry=entry)
    assert (revision.occurred_at, revision.edited_by_id, revision.body) == (
        before,
        specialist.pk,
        entry.body,
    )
    event = ChangeEvent.objects.filter(event_type=ChangeEventType.ENTRY_EDITED).get()
    assert event.payload["occurred_on_from"] == "2026-11-20"
    assert event.payload["occurred_on_to"] == "2026-09-03"
    assert event.actor_id == specialist.pk
    # Only a correction: no action, no stage, no period, no new entry.
    assert NextAction.objects.filter(matter=normal_matter).count() == actions
    assert [episode.pk for episode in episodes_of(normal_matter)] == episodes
    normal_matter.refresh_from_db()
    assert normal_matter.stage_id == stage
    assert Entry.objects.filter(matter=normal_matter).count() == 1


def test_a_text_only_correction_records_no_earlier_day(signed_in, normal_matter, specialist):
    entry = _dated(normal_matter, specialist, day=date(2026, 11, 20))
    _post(signed_in, entry, body="<p>Parandatud</p>", occurred_on="20.11.2026")
    revision = EntryRevision.objects.get(entry=entry)
    assert revision.occurred_at is None
    event = ChangeEvent.objects.get(event_type=ChangeEventType.ENTRY_EDITED)
    assert "occurred_on_from" not in event.payload


def test_the_same_day_reposted_writes_nothing(signed_in, normal_matter, specialist):
    entry = _dated(normal_matter, specialist, day=date(2026, 11, 20))
    response = _post(signed_in, entry, occurred_on="20.11.2026")
    assert response.status_code == 200 and "HX-Refresh" not in response.headers
    assert not EntryRevision.objects.filter(entry=entry).exists()


@pytest.mark.parametrize(
    ("typed", "status", "message"),
    [
        ((TODAY + timedelta(days=1)).strftime("%d.%m.%Y"), 400, ENTRY_DATE_AHEAD),
        ("", 400, "Sisesta toimumise kuupäev."),
        ("31.02.2026", 400, None),
        ("29.02.2027", 400, None),
    ],
    ids=["tomorrow", "cleared", "impossible-day", "not-a-leap-year"],
)
def test_a_day_that_cannot_be_is_refused_and_nothing_written(
    signed_in, normal_matter, specialist, typed, status, message
):
    entry = _dated(normal_matter, specialist)
    before = entry.occurred_at
    response = _post(signed_in, entry, occurred_on=typed)
    assert response.status_code == status
    if message:
        assert message in response.content.decode()
    entry.refresh_from_db()
    assert entry.occurred_at == before
    assert not EntryRevision.objects.filter(entry=entry).exists()


@pytest.mark.parametrize(
    "day",
    [
        TODAY,
        TODAY - timedelta(days=1),
        date(2024, 2, 29),
        date(2025, 12, 31),
        date(2026, 1, 1),
        date(2026, 10, 31),
        date(2026, 11, 28),  # a Saturday
    ],
    ids=["today", "yesterday", "leap-day", "end-of-year", "new-year", "end-of-month", "weekend"],
)
def test_a_day_is_stored_as_that_tallinn_day(signed_in, normal_matter, specialist, day):
    entry = _dated(normal_matter, specialist, day=date(2023, 6, 1))
    assert _post(signed_in, entry, occurred_on=day.strftime("%d.%m.%Y")).status_code == 200
    entry.refresh_from_db()
    assert timezone.localdate(entry.occurred_at) == day
    assert entry.occurred_at == start_of_local_day(day)


def test_a_closed_teema_keeps_its_day_but_its_wording_stays_correctable(normal_matter, specialist):
    from app.matters.services import close_matter
    from app.workflow.enums import Disposition

    entry = _dated(normal_matter, specialist, day=date(2026, 11, 20))
    close_matter(matter=normal_matter, disposition=Disposition.OTHER, actor=specialist)
    with pytest.raises(DomainError, match=ENTRY_DATE_ON_CLOSED):
        edit_entry(entry=entry, body=entry.body, occurred_on=date(2026, 9, 3), actor=specialist)
    edit_entry(
        entry=entry, body="<p>Uus sõnastus</p>", occurred_on=date(2026, 11, 20), actor=specialist
    )
    entry.refresh_from_db()
    assert entry.body == "<p>Uus sõnastus</p>"
    assert timezone.localdate(entry.occurred_at) == date(2026, 11, 20)


def test_a_stale_form_is_refused_for_a_date_too(normal_matter, specialist):
    entry = _dated(normal_matter, specialist, day=date(2026, 11, 20))
    stale = entry_revision_token(entry)
    edit_entry(entry=entry, body="<p>Teine</p>", actor=specialist)
    with pytest.raises(EntryEditConflict):
        edit_entry(
            entry=entry, body=entry.body, occurred_on=date(2026, 9, 3), expected_revision=stale
        )
    entry.refresh_from_db()
    assert timezone.localdate(entry.occurred_at) == date(2026, 11, 20)


def test_two_corrections_keep_the_whole_chain(normal_matter, specialist):
    entry = _dated(normal_matter, specialist, day=date(2026, 11, 20))
    edit_entry(entry=entry, body=entry.body, occurred_on=date(2026, 10, 1), actor=specialist)
    edit_entry(entry=entry, body=entry.body, occurred_on=date(2026, 9, 3), actor=specialist)
    chain = list(
        EntryRevision.objects.filter(entry=entry)
        .order_by("revision_number")
        .values_list("revision_number", "occurred_at")
    )
    assert chain == [
        (1, start_of_local_day(date(2026, 11, 20))),
        (2, start_of_local_day(date(2026, 10, 1))),
    ]


def test_a_reader_cannot_correct_a_day(client, normal_matter, specialist, reader):
    entry = _dated(normal_matter, specialist, day=date(2026, 11, 20))
    client.force_login(reader)
    response = _post(client, entry, occurred_on="03.09.2026")
    assert response.status_code == 404
    entry.refresh_from_db()
    assert timezone.localdate(entry.occurred_at) == date(2026, 11, 20)


def test_private_notes_are_untouched_and_unseen(
    signed_in, normal_matter, specialist, other_specialist
):
    MatterPersonalNote.objects.create(matter=normal_matter, author=other_specialist, body="minu")
    entry = _dated(normal_matter, specialist, day=date(2026, 11, 20))
    response = _post(signed_in, entry, occurred_on="03.09.2026")
    assert "minu" not in response.content.decode()
    assert MatterPersonalNote.objects.get().body == "minu"


def test_the_corrected_row_reads_on_its_new_day_in_tegevused(signed_in, normal_matter, specialist):
    from app.matters.timeline import matter_timeline

    late = _dated(normal_matter, specialist, day=TODAY - timedelta(days=1), body="<p>Hiline</p>")
    early = _dated(normal_matter, specialist, day=TODAY - timedelta(days=10), body="<p>Varane</p>")

    def order():
        items, _ = matter_timeline(matter=normal_matter, user=specialist, limit=50)
        return [item.entry.pk for item in items if getattr(item, "entry", None)]

    assert order().index(late.pk) < order().index(early.pk)  # newest first
    edit_entry(entry=early, body=early.body, occurred_on=TODAY, actor=specialist)
    assert order().index(early.pk) < order().index(late.pk)


def test_old_revisions_without_a_day_read_as_unknown(normal_matter, specialist):
    entry = _dated(normal_matter, specialist)
    edit_entry(entry=entry, body="<p>Esimene parandus</p>", actor=specialist)
    assert EntryRevision.objects.get(entry=entry).occurred_at is None
    assert factories is not None
