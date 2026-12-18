"""Every «lisas dokumendi» row of one day is one row (owner 2026-12-18).

«If they're added on the same day, we put them under the same bullet point and
just say, 4 files were added» — and a news item, a round or an opinion added the
same day keeps its own row. Whoever added them; never across a stage change.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta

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


def test_two_people_on_one_day_share_the_row_and_each_file_says_whose(
    signed_in, normal_matter, specialist, other_specialist, capture_evidence
):
    _upload(normal_matter, capture_evidence, "minu.pdf", at=_at(1, 9), actor=specialist)
    _upload(normal_matter, capture_evidence, "tema.pdf", at=_at(1, 14), actor=other_specialist)

    (row,) = _file_rows(normal_matter, specialist)

    assert row.mixed_actors
    assert row.actor is None
    assert [(file.label, file.added_by) for file in row.files] == [
        ("minu.pdf", specialist),
        ("tema.pdf", other_specialist),
    ]
    html = signed_in.get(reverse("matters:matter_detail", kwargs={"pk": normal_matter.pk}))
    assert html.content.decode().count('class="uxtl__fileby"') == 2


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
