"""Every «lisas dokumendi» row of one day is one row (owner 2026-12-18).

«If they're added on the same day, we put them under the same bullet point and
just say, 4 files were added» — and a news item, a round or an opinion added the
same day keeps its own row. Whoever added them; never across a stage change.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.audit.operations import separate_operation
from app.matters.timeline import (
    TIMELINE_FILTER_ALL,
    TimelineItem,
    _one_row_per_day_of_files,
    matter_timeline,
)
from app.matters.timeline_links import locate_row
from app.matters.workspace import add_procedural_development

pytestmark = pytest.mark.django_db

PDF = "application/pdf"


def _at(days_ago: int, hour: int) -> datetime:
    day = timezone.localdate() - timedelta(days=days_ago)
    return timezone.make_aware(datetime(day.year, day.month, day.day, hour, 0))


@contextmanager
def _recorded_at(at: datetime) -> Iterator[None]:
    """Audit rows written inside are stamped ``at`` (the table is append-only)."""
    field = ChangeEvent._meta.get_field("occurred_at")
    cached = field.__dict__.pop("_get_default", None)
    field.__dict__["_get_default"] = lambda: at  # Field caches its default callable
    try:
        yield
    finally:
        field.__dict__.pop("_get_default", None)
        if cached is not None:
            field.__dict__["_get_default"] = cached


def _upload(matter, capture_evidence, name: str, *, at: datetime, actor=None):
    """One upload of its own, as the intake and «Lisa dokument» each file one."""
    with _recorded_at(at), separate_operation(uuid.uuid4()):
        return capture_evidence(
            matter, b"%PDF-1.4 " + name.encode(), name, PDF, created_by=actor, uploaded_by=actor
        )


def _file_rows(matter, user, **kwargs) -> list[TimelineItem]:
    items, _more = matter_timeline(matter=matter, user=user, **kwargs)
    return [item for item in items if item.files_day is not None]


def test_a_days_uploads_are_one_row_that_says_how_many(normal_matter, specialist, capture_evidence):
    for hour, name in ((9, "kiri.pdf"), (11, "lisa-1.pdf"), (15, "lisa-2.pdf")):
        _upload(normal_matter, capture_evidence, name, at=_at(2, hour), actor=specialist)

    (row,) = _file_rows(normal_matter, specialist)

    assert row.summary_sentence == "lisas 3 dokumenti"
    assert [file.label for file in row.files] == ["kiri.pdf", "lisa-1.pdf", "lisa-2.pdf"]
    assert row.actor == specialist
    assert not row.mixed_actors
    assert len(row.row_aliases) == 2


def test_different_days_stay_different_rows(normal_matter, specialist, capture_evidence):
    _upload(normal_matter, capture_evidence, "esimene.pdf", at=_at(3, 10), actor=specialist)
    _upload(normal_matter, capture_evidence, "teine.pdf", at=_at(2, 10), actor=specialist)

    rows = _file_rows(normal_matter, specialist)

    assert [[file.label for file in row.files] for row in rows] == [
        ["teine.pdf"],
        ["esimene.pdf"],
    ]
    assert all(row.summary_sentence == "lisas dokumendi" for row in rows)


def test_two_people_on_one_day_share_the_row_which_names_nobody(
    signed_in, normal_matter, specialist, other_specialist, capture_evidence
):
    _upload(normal_matter, capture_evidence, "minu.pdf", at=_at(1, 9), actor=specialist)
    _upload(normal_matter, capture_evidence, "tema.pdf", at=_at(1, 14), actor=other_specialist)

    (row,) = _file_rows(normal_matter, specialist)

    assert row.mixed_actors
    assert row.actor is None
    assert [file.label for file in row.files] == ["minu.pdf", "tema.pdf"]
    html = signed_in.get(reverse("matters:matter_detail", kwargs={"pk": normal_matter.pk}))
    # No per-file adder: the row names nobody, and nothing is added in its place.
    assert "uxtl__fileby" not in html.content.decode()


def test_a_record_added_the_same_day_keeps_its_own_row(normal_matter, specialist, capture_evidence):
    from django.core.files.uploadedfile import SimpleUploadedFile

    _upload(normal_matter, capture_evidence, "eraldi.pdf", at=timezone.now(), actor=specialist)
    add_procedural_development(
        matter=normal_matter,
        author=specialist,
        title="Rääkisin MKM-iga",
        uploads=[SimpleUploadedFile("protokoll.pdf", b"%PDF-1.4 minutes")],
    )
    _upload(normal_matter, capture_evidence, "teine.pdf", at=timezone.now(), actor=specialist)

    items, _more = matter_timeline(matter=normal_matter, user=specialist)
    (files_row,) = [item for item in items if item.files_day is not None]
    (marge,) = [item for item in items if item.record is not None and item.files]

    assert {file.label for file in files_row.files} == {"eraldi.pdf", "teine.pdf"}
    assert files_row.summary_sentence == "lisas 2 dokumenti"
    assert marge.files_day is None


def test_a_stage_change_inside_the_day_splits_the_row():
    before, after = uuid.uuid4(), uuid.uuid4()

    def upload_row(hour: int, key: str, episode: uuid.UUID) -> TimelineItem:
        event = ChangeEvent(
            id=uuid.uuid4(),
            stage_episode_id=episode,
            event_type=ChangeEventType.EVIDENCE_VERSION_ADDED,
            occurred_at=_at(1, hour),
            created_at=_at(1, hour),
            object_id=uuid.uuid4(),
        )
        return TimelineItem(
            occurred_at=_at(1, hour),
            created_at=_at(1, hour),
            sort_key=key,
            item_type=ChangeEventType.EVIDENCE_VERSION_ADDED,
            event=event,
            events=(event,),
        )

    rows = _one_row_per_day_of_files(
        [upload_row(9, "a", before), upload_row(10, "b", before), upload_row(15, "c", after)]
    )

    assert sorted(len(row.events) for row in rows) == [1, 2]


def test_a_link_to_a_row_that_was_merged_still_finds_it(
    signed_in, normal_matter, specialist, capture_evidence
):
    _upload(normal_matter, capture_evidence, "kiri.pdf", at=_at(2, 9), actor=specialist)
    _upload(normal_matter, capture_evidence, "lisa.pdf", at=_at(2, 11), actor=specialist)
    (row,) = _file_rows(normal_matter, specialist)
    (old_key,) = row.row_aliases

    _items, _more, index = locate_row(
        matter=normal_matter,
        user=specialist,
        key=old_key,
        only=TIMELINE_FILTER_ALL,
        intelligence=None,
        current_action=None,
    )

    assert index is not None
    html = signed_in.get(
        reverse("matters:matter_detail", kwargs={"pk": normal_matter.pk}) + f"?kirje={old_key}"
    ).content.decode()
    assert f'id="kaik-{old_key}-rida"' in html


def test_a_page_never_cuts_a_day_in_two(normal_matter, specialist, capture_evidence):
    for hour in (8, 9, 10, 11, 12):
        _upload(normal_matter, capture_evidence, f"f{hour}.pdf", at=_at(4, hour), actor=specialist)
    _upload(normal_matter, capture_evidence, "uus.pdf", at=_at(1, 9), actor=specialist)

    first = _file_rows(normal_matter, specialist, limit=1)
    second = _file_rows(normal_matter, specialist, limit=1, offset=1)

    assert [file.label for file in first[0].files] == ["uus.pdf"]
    assert len(second[0].files) == 5


def test_an_opinion_and_a_kaasamine_on_the_same_day_keep_their_own_rows(
    normal_matter, specialist, capture_evidence
):
    from app.matters.engagement_services import add_engagement
    from app.matters.enums import EngagementKind
    from app.submissions.enums import SubmissionStatus
    from tests import factories

    _upload(normal_matter, capture_evidence, "esimene.pdf", at=timezone.now(), actor=specialist)
    with separate_operation(uuid.uuid4()):
        letter = capture_evidence(
            normal_matter, b"%PDF-1.4 opinion", "arvamus.pdf", PDF, created_by=specialist
        )
        factories.SubmissionFactory(
            matter=normal_matter,
            status=SubmissionStatus.SENT,
            sent_at=timezone.now(),
            final_version=letter,
        )
    with separate_operation(uuid.uuid4()):
        add_engagement(
            matter=normal_matter,
            kind=EngagementKind.values[0],
            title="Liikmete küsitlus",
            occurred_on=timezone.localdate(),
            actor=specialist,
        )
    _upload(normal_matter, capture_evidence, "teine.pdf", at=timezone.now(), actor=specialist)

    items, _more = matter_timeline(matter=normal_matter, user=specialist)

    opinions = [item for item in items if item.submission is not None]
    rounds = [item for item in items if item.is_engagement]
    assert len(opinions) == 1 and opinions[0].files_day is None
    assert len(rounds) == 1 and rounds[0].files_day is None
    (files_row,) = [item for item in items if item.files_day is not None]
    assert {"esimene.pdf", "teine.pdf"} <= {file.label for file in files_row.files}


def test_records_of_one_day_never_straddle_a_page(normal_matter, specialist, capture_evidence):
    """Offset paging repeats and skips nothing: every row of a day is on one page."""
    for hour in (8, 10, 12):
        with _recorded_at(_at(3, hour)), separate_operation(uuid.uuid4()):
            normal_matter.refresh_from_db()
            add_procedural_development(
                matter=normal_matter, author=specialist, title=f"Märge {hour}"
            )
    for hour in (9, 11):
        _upload(normal_matter, capture_evidence, f"f{hour}.pdf", at=_at(3, hour), actor=specialist)
    _upload(normal_matter, capture_evidence, "uus.pdf", at=_at(1, 9), actor=specialist)

    everything, _more = matter_timeline(matter=normal_matter, user=specialist, limit=500)
    seen: list[str] = []
    offset = 0
    while True:
        page, more = matter_timeline(matter=normal_matter, user=specialist, limit=2, offset=offset)
        seen.extend(item.row_key for item in page)
        offset += len(page)
        if not more or not page:
            break

    assert sorted(seen) == sorted(item.row_key for item in everything)
    assert len(seen) == len(set(seen))


def test_a_merged_row_carries_no_one_uploads_details_and_days_follow_tallinn(
    normal_matter, specialist, capture_evidence
):
    """00:30 in Tallinn is still the previous day in UTC; the row goes by Tallinn."""
    day = timezone.localdate() - timedelta(days=2)
    half_past_midnight = timezone.make_aware(datetime(day.year, day.month, day.day, 0, 30))
    late = timezone.make_aware(datetime(day.year, day.month, day.day, 23, 30))
    the_evening_before = half_past_midnight - timedelta(hours=1)
    _upload(normal_matter, capture_evidence, "eelmine.pdf", at=the_evening_before, actor=specialist)
    _upload(normal_matter, capture_evidence, "oo.pdf", at=half_past_midnight, actor=specialist)
    _upload(normal_matter, capture_evidence, "ohtu.pdf", at=late, actor=specialist)

    rows = _file_rows(normal_matter, specialist)

    assert half_past_midnight.astimezone(UTC).date() < day
    by_day = {row.files_day: [file.label for file in row.files] for row in rows}
    assert by_day[day] == ["oo.pdf", "ohtu.pdf"]
    assert by_day[day - timedelta(days=1)] == ["eelmine.pdf"]
    merged = next(row for row in rows if row.files_day == day)
    assert merged.event is None
    assert merged.actor == specialist
    assert merged.summary_sentence == "lisas 2 dokumenti"
