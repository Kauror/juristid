"""The last words of a private note are kept when the page is left mid-save.

The page sends the box once more as it is left. If an earlier autosave is still
travelling, that last save carries the revision from before it, and names the
text it is still waiting for. Only that text may be written over: anything else
stored since is another tab's and is refused as before.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.matters.matter_edit_services import (
    PersonalNoteConflict,
    personal_note_revision,
    save_personal_note,
)
from app.matters.models import MatterPersonalNote
from app.matters.view_support import NOTE_PREFIX

pytestmark = pytest.mark.django_db

EARLIER = "Helista ministeeriumi"
LAST = "Helista ministeeriumi enne reedet."
OTHER_TAB = "Teise akna märge."


def _post(client, matter, body, revision, *sent):
    return client.post(
        reverse("matters:save_note", kwargs={"pk": matter.pk}),
        {
            f"{NOTE_PREFIX}-body": body,
            f"{NOTE_PREFIX}-revision": revision,
            f"{NOTE_PREFIX}-sent": list(sent),
        },
    )


def _stored(matter, person) -> str:
    return MatterPersonalNote.objects.get(matter=matter, author=person).body


@pytest.mark.parametrize("before", ["", "Vana märge"])
def test_the_last_words_follow_the_autosave_they_overtook(
    signed_in, normal_matter, specialist, before
):
    revision = ""
    if before:
        revision = personal_note_revision(
            save_personal_note(matter=normal_matter, author=specialist, body=before)
        )
    assert _post(signed_in, normal_matter, EARLIER, revision).status_code == 200

    answer = _post(signed_in, normal_matter, LAST, revision, EARLIER)

    assert answer.status_code == 200
    assert _stored(normal_matter, specialist) == LAST


def test_the_last_words_win_when_they_arrive_first(signed_in, normal_matter, specialist):
    assert _post(signed_in, normal_matter, LAST, "", EARLIER).status_code == 200

    assert _post(signed_in, normal_matter, EARLIER, "").status_code == 409
    assert _stored(normal_matter, specialist) == LAST


def test_another_tabs_note_is_still_not_written_over(signed_in, normal_matter, specialist):
    shared = personal_note_revision(
        save_personal_note(matter=normal_matter, author=specialist, body="Vana märge")
    )
    assert _post(signed_in, normal_matter, OTHER_TAB, shared).status_code == 200

    answer = _post(signed_in, normal_matter, LAST, shared, EARLIER)

    assert answer.status_code == 409
    assert OTHER_TAB in answer.content.decode()
    assert _stored(normal_matter, specialist) == OTHER_TAB


def test_a_line_break_is_the_same_text_however_it_was_sent(normal_matter, specialist):
    """One way of sending writes a line break as two characters, the other as one."""
    save_personal_note(matter=normal_matter, author=specialist, body="Üks\nkaks")

    save_personal_note(
        matter=normal_matter,
        author=specialist,
        body=LAST,
        expected_revision="",
        sent_before=["Üks\r\nkaks\r\n"],
    )

    assert _stored(normal_matter, specialist) == LAST


@pytest.mark.parametrize("own", [True, False])
def test_two_first_saves_at_the_same_instant(normal_matter, specialist, monkeypatch, own):
    """The earlier save lands after this one looked for a row and before it wrote."""
    from django.db.models import QuerySet

    real = QuerySet.first
    landed = []

    def first(self):
        found = real(self)
        if self.model is MatterPersonalNote and not landed:
            landed.append(True)
            MatterPersonalNote.objects.create(matter=normal_matter, author=specialist, body=EARLIER)
        return found

    monkeypatch.setattr(QuerySet, "first", first)

    def save():
        save_personal_note(
            matter=normal_matter,
            author=specialist,
            body=LAST,
            expected_revision="",
            sent_before=[EARLIER] if own else [],
        )

    if own:
        save()
        assert _stored(normal_matter, specialist) == LAST
    else:
        with pytest.raises(PersonalNoteConflict) as raised:
            save()
        assert raised.value.current.body == EARLIER
