"""The nightly clean-up: pictures of long closed comments and long used save marks."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from app.core import extensions
from app.core.management.commands import nightly_maintenance
from app.core.nightly_outcome import RETENTION_COUNTS
from app.feedback.models import FeedbackStatus, PageComment
from app.matters.models import MatterSaveOnce
from app.matters.workspace import ALREADY_SAVED, _spend_once
from tests import factories
from tests.refusals import refused

pytestmark = pytest.mark.django_db

DAY = timedelta(days=1)


def _comment(status: str, closed_days_ago: int | None, picture: bytes | None = b"png") -> Any:
    closed = None if closed_days_ago is None else timezone.now() - closed_days_ago * DAY
    return PageComment.objects.create(
        number=PageComment.objects.count() + 1,
        author=factories.UserFactory(),
        body="Nupp on vales kohas",
        path="/teemad/",
        status=status,
        resolved_at=closed,
        screenshot=picture,
    )


def _mark(days_ago: int) -> MatterSaveOnce:
    mark = MatterSaveOnce.objects.create(
        token=uuid.uuid4(), matter=factories.MatterFactory(), purpose="muu"
    )
    MatterSaveOnce.objects.filter(pk=mark.pk).update(created_at=timezone.now() - days_ago * DAY)
    return mark


def _night(**kwargs: Any) -> dict[str, Any]:
    counts = nightly_maintenance.run(**kwargs)
    assert counts["failed"] == []
    return counts


def test_the_picture_goes_180_days_after_the_comment_was_closed():
    fixed, refused = _comment(FeedbackStatus.FIXED, 181), _comment(FeedbackStatus.WONT_FIX, 181)
    recent, still_open = _comment(FeedbackStatus.FIXED, 179), _comment(FeedbackStatus.OPEN, None)

    assert _night(dry_run=True)["pictures_deleted"] == 2
    assert PageComment.objects.filter(screenshot__isnull=False).count() == 4
    assert _night()["pictures_deleted"] == 2
    assert _night()["pictures_deleted"] == 0

    with_picture = PageComment.objects.filter(screenshot__isnull=False)
    assert set(with_picture.values_list("pk", flat=True)) == {recent.pk, still_open.pk}
    for comment in (fixed, refused):
        comment.refresh_from_db()
        assert comment.body == "Nupp on vales kohas"


def test_a_used_save_mark_goes_after_90_days():
    old, recent = _mark(91), _mark(89)

    assert _night(dry_run=True)["save_marks_deleted"] == 1
    assert MatterSaveOnce.objects.count() == 2
    assert _night()["save_marks_deleted"] == 1

    assert MatterSaveOnce.objects.get().pk == recent.pk
    # The Teema stays, and a form sent a second time within the time is still refused.
    old.matter.refresh_from_db()
    with refused(ALREADY_SAVED):
        _spend_once(recent.matter, recent.pk, "muu")


def test_every_deleting_part_is_counted_in_the_nights_outcome():
    parts = (*nightly_maintenance.PARTS, *extensions.nightly_parts())
    deleting = {name for name, _part in parts if name.endswith("_deleted")}
    assert deleting == set(RETENTION_COUNTS)
