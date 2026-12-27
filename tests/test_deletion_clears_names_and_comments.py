"""A permanently deleted Teema leaves none of its names and none of its comments' text."""

from __future__ import annotations

import pytest

from app.feedback.models import PageComment
from app.matters.deletion import (
    TOMBSTONE_TITLE,
    permanently_delete_matter,
    plan_matter_deletion,
)
from app.matters.models import Matter
from tests import factories

pytestmark = pytest.mark.django_db

WORDS = "Salajane sünteetiline sõna"


@pytest.fixture
def head():
    return factories.DepartmentHeadFactory()


def _comment(matter, number, author, **extra):
    return PageComment.objects.create(
        number=number,
        author=author,
        page_type="matters:matter_detail",
        page_family="teema",
        path=f"/teemad/{matter.pk}/?otsi={WORDS}",
        page_title=WORDS,
        matter=matter,
        selector="main > h1",
        element_text=WORDS,
        context_heading=WORDS,
        selected_text=WORDS,
        selection_before=WORDS,
        selection_after=WORDS,
        body=WORDS,
        screenshot=b"\x89PNG\r\n\x1a\nsynthetic",
        resolution_note=WORDS,
        **extra,
    )


def _delete(matter, head):
    permanently_delete_matter(
        matter=matter, actor=head, confirmation=plan_matter_deletion(matter).digest
    )


def test_the_other_names_go_with_the_title(head):
    matter = factories.MatterFactory(
        title=WORDS, aliases=[WORDS], alternate_titles=[WORDS], former_owner_name=WORDS
    )

    _delete(matter, head)

    left = Matter.all_objects.filter(pk=matter.pk).values().get()
    assert left["title"] == TOMBSTONE_TITLE
    assert (left["aliases"], left["alternate_titles"]) == ([], [])
    assert WORDS not in str(left)


def test_its_comments_keep_their_place_and_lose_their_text(head, specialist):
    matter = factories.MatterFactory()
    comment = _comment(matter, 1, specialist, status="FIXED")

    _delete(matter, head)

    left = PageComment.objects.filter(pk=comment.pk).values().get()
    assert WORDS not in str(left)
    assert left["screenshot"] is None
    assert (left["number"], left["author_id"], left["status"]) == (1, specialist.pk, "FIXED")
    assert left["body"] == TOMBSTONE_TITLE
    assert left["path"] == f"/teemad/{matter.pk}/"


def test_another_teemas_comment_is_untouched(head, specialist):
    other = _comment(factories.MatterFactory(), 1, specialist)
    before = PageComment.objects.filter(pk=other.pk).values().get()

    _delete(factories.MatterFactory(), head)

    assert PageComment.objects.filter(pk=other.pk).values().get() == before


def test_a_comment_that_cannot_be_cleared_stops_the_deletion(head, specialist, monkeypatch):
    matter = factories.MatterFactory(title=WORDS)
    comment = _comment(matter, 1, specialist)

    def fail(*_args, **_kwargs):
        raise RuntimeError("synthetic")

    monkeypatch.setattr("app.feedback.services.clear_text_about", fail)
    with pytest.raises(RuntimeError):
        _delete(matter, head)

    assert Matter.objects.get(pk=matter.pk).title == WORDS
    assert PageComment.objects.get(pk=comment.pk).body == WORDS
