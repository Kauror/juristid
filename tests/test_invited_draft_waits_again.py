"""A dismissed draft waits again when the Riigikogu invites koda to comment on it."""

from __future__ import annotations

import datetime as dt

import pytest
from django.urls import reverse

from app.register_watch import candidates
from app.register_watch.models import (
    CandidateItem,
    CandidateStatus,
    Strength,
    TopicCandidate,
    WatchSource,
)
from app.riigikogu import invitations
from tests import factories
from tests.test_riigikogu_programme import (  # noqa: F401
    BILL,
    KODA_AMONG,
    LETTER,
    LETTER_FILE,
    LETTER_HTML,
    api,
    discover,
    letter_detail,
    with_letter,
)

pytestmark = pytest.mark.django_db

SECOND = "27764765-981b-4f32-9d35-7d0c9b4470f4"


def _draft(**extra) -> TopicCandidate:
    candidate = TopicCandidate.objects.create(
        title="Äriseadustiku muutmise seadus", match_key="äriseadustiku", **extra
    )
    CandidateItem.objects.create(
        candidate=candidate,
        source=WatchSource.RIIGIKOGU,
        external_id=f"draft:{BILL}",
        title=candidate.title,
        occurred_on=dt.date(2026, 11, 9),
    )
    return candidate


def _status(candidate: TopicCandidate) -> str:
    candidate.refresh_from_db()
    return candidate.status


def test_an_invitation_brings_it_back_once(api, department_head) -> None:  # noqa: F811
    draft = candidates.dismiss(_draft(strength=Strength.WEAK), actor=department_head)
    with_letter(api, parties=KODA_AMONG)

    discover()

    assert _status(draft) == CandidateStatus.NEW
    assert draft.decided_by is None and draft.decided_at is None
    # The row says «jõudis Riigikokku» from this, which is not why it came back.
    assert draft.reopened_at is None
    assert list(candidates.worth_telling()) == [draft]
    assert TopicCandidate.objects.count() == 1

    # Dismissed again: neither the same letter nor its new deadline brings it back.
    candidates.dismiss(draft, actor=department_head)
    discover()
    api.files[f"/api/files/{LETTER_FILE}/download"] = LETTER_HTML.replace(b"24.11.26", b"28.11.26")
    api.json[f"/api/documents/{LETTER}"]["files"] = [
        {"uuid": LETTER_FILE, "fileName": "Kaasamiskiri.html"}
    ]
    assert discover().deadlines_changed == 1
    assert _status(draft) == CandidateStatus.DISMISSED

    # Another letter is another invitation.
    title = "Teine kaasamiskiri eelnõu 1082 SE kohta"
    api.json["/api/documents"] = {
        "_embedded": {
            "content": [{"uuid": SECOND, "title": title, "created": "2026-11-10T09:00:00"}]
        },
        "page": {"totalPages": 1, "number": 0},
    }
    api.json[f"/api/documents/{SECOND}"] = letter_detail(SECOND, parties=KODA_AMONG, title=title)
    assert discover().invitations_new == 1
    assert _status(draft) == CandidateStatus.NEW


def test_a_draft_dismissed_after_the_invitation_stays_dismissed(
    api,  # noqa: F811
    department_head,
) -> None:
    with_letter(api, parties=KODA_AMONG)
    discover()
    [draft] = TopicCandidate.objects.all()
    candidates.dismiss(draft, actor=department_head)

    discover()

    assert _status(draft) == CandidateStatus.DISMISSED


@pytest.mark.parametrize("status", [CandidateStatus.ADDED, CandidateStatus.ATTACHED])
def test_a_draft_that_has_a_teema_is_not_touched(api, status) -> None:  # noqa: F811
    draft = _draft(status=status, matter=factories.MatterFactory())
    with_letter(api, parties=KODA_AMONG)

    discover()

    assert _status(draft) == status
    assert draft.reopened_at is None


def test_an_old_letter_whose_date_has_passed_brings_nothing_back(
    api,  # noqa: F811
    department_head,
) -> None:
    draft = candidates.dismiss(_draft(), actor=department_head)
    with_letter(api, parties=KODA_AMONG)

    invitations.discover(since=dt.date(2026, 12, 13), until=dt.date(2026, 12, 20))

    assert draft.invitations.count() == 1
    assert _status(draft) == CandidateStatus.DISMISSED


MARK = "Riigikogu kutsus koda arvamust avaldama"


def _page(client, reader) -> str:
    client.force_login(reader)
    return client.get(reverse("register_watch:candidates")).content.decode()


def test_the_row_says_the_invitation_brought_it_back(
    api,  # noqa: F811
    client,
    department_head,
) -> None:
    draft = candidates.dismiss(_draft(), actor=department_head)
    TopicCandidate.objects.filter(pk=draft.pk).update(reopened_at=draft.listed_at)
    with_letter(api, parties=KODA_AMONG)

    discover()

    page = _page(client, department_head)
    assert MARK in page
    assert "jõudis Riigikokku" not in page


@pytest.mark.parametrize("waiting", [True, False])
def test_a_draft_that_was_never_dismissed_says_nothing_of_it(
    api,  # noqa: F811
    client,
    department_head,
    waiting,
) -> None:
    if waiting:
        _draft()
    with_letter(api, parties=KODA_AMONG)

    discover()

    assert TopicCandidate.objects.get().invitations.count() == 1
    assert MARK not in _page(client, department_head)
