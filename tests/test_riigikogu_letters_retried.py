"""A letter to koda is settled only once its file was read, or will never be (ADR 0225)."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from django.utils import timezone

from app.register_watch import candidate_notices
from app.register_watch.sources import http
from app.register_watch.sources.http import FetchError
from app.riigikogu import client, invitations
from app.riigikogu.enums import ExtractionStatus, KodaRole, TextStatus
from app.riigikogu.models import DocumentChange, Invitation, ParliamentDocument
from tests.test_riigikogu_programme import (
    KODA_AMONG,
    LETTER,
    LETTER_FILE,
    LETTER_HTML,
    api,  # noqa: F401  (the fixture)
    with_letter,
)

pytestmark = pytest.mark.django_db

FILE = f"/api/files/{LETTER_FILE}/download"


def _night(*, after: int = 0, until: dt.date = dt.date(2026, 11, 10)) -> invitations.Counts:
    return invitations.discover(
        since=until - dt.timedelta(days=7),
        until=until,
        now=timezone.now() + dt.timedelta(days=after),
    )


def _due() -> Any:
    return invitations.current_opinion_date(Invitation.objects.get())


def test_a_file_that_did_not_come_is_asked_for_again_the_next_night(api):  # noqa: F811
    with_letter(api, parties=KODA_AMONG)
    del api.files[FILE]
    assert len(_night().errors) == 1
    assert not Invitation.objects.exists()

    api.files[FILE] = LETTER_HTML
    counts = _night(after=1)

    assert (counts.invitations_new, counts.errors) == (1, [])
    assert _due().due_on == dt.date(2026, 11, 24)
    assert not DocumentChange.objects.exists()
    assert _night(after=2).changed == 0


def test_a_file_that_never_comes_leaves_the_invitation_unread_not_lost(api):  # noqa: F811
    with_letter(api, parties=KODA_AMONG)
    del api.files[FILE]
    _night()
    counts = _night(after=invitations.FILE_RETRY_DAYS)

    assert (counts.invitations_new, counts.errors) == (1, [])
    assert _due().extraction == ExtractionStatus.UNREADABLE


def test_a_file_over_the_size_limit_is_kept_as_unread_at_once(api, monkeypatch):  # noqa: F811
    with_letter(api, parties=KODA_AMONG)
    asked: list[int] = []

    def too_large(host, path, *, max_bytes, **_):
        asked.append(max_bytes)
        raise http.TooLarge("fail on liiga suur")

    monkeypatch.setattr(http, "get_bytes", too_large)
    counts = _night()

    assert asked == [http.FILE_MAX_BYTES]
    assert (counts.invitations_new, counts.errors) == (1, [])
    assert _due().extraction == ExtractionStatus.UNREADABLE


def test_a_letter_left_unread_by_an_earlier_release_is_read_now(api):  # noqa: F811
    with_letter(api, parties=KODA_AMONG)
    _night()
    Invitation.objects.all().delete()
    ParliamentDocument.objects.update(text_status=TextStatus.NOT_FETCHED, content_hash="")
    api.json["/api/documents"] = {"_embedded": {"content": []}, "page": {"totalPages": 0}}

    # Its registration day is outside this window.
    assert _night(until=dt.date(2026, 11, 25)).invitations_new == 1


@pytest.mark.parametrize(("until", "rings"), [(20, 1), (25, 0)])
def test_an_older_letter_read_late_rings_only_while_its_date_is_ahead(
    api,  # noqa: F811
    monkeypatch,
    until,
    rings,
):
    told: list[int] = []
    monkeypatch.setattr(candidate_notices, "notify_invitations", told.append)
    with_letter(api, parties=KODA_AMONG)
    _night()
    assert told == [1]  # in its own window it always rings
    Invitation.objects.all().delete()
    ParliamentDocument.objects.update(text_status=TextStatus.NOT_FETCHED, content_hash="")
    api.json["/api/documents"] = {"_embedded": {"content": []}, "page": {"totalPages": 0}}
    told.clear()

    _night(until=dt.date(2026, 11, until))  # the letter asks for an answer by the 24th

    assert sum(told) == rings
    assert Invitation.objects.get().candidate is not None


def test_a_changed_letter_whose_file_did_not_come_is_still_changed_the_next_night(api):  # noqa: F811
    with_letter(api, parties=KODA_AMONG)
    _night()
    with_letter(
        api,
        parties=KODA_AMONG,
        title="Kaasamiskiri eelnõu 1082 SE kohta (parandatud)",
        html=LETTER_HTML.replace(b"24.11.26", b"30.11.26"),
    )
    api.fail_file = api.files.pop(FILE)
    _night(after=1)
    api.files[FILE] = api.fail_file

    assert _night(after=2).deadlines_changed == 1
    assert _due().due_on == dt.date(2026, 11, 30)


@pytest.mark.parametrize("volume", ["15-1082", "ei-ole-tunnus"])
def test_an_odd_volume_id_does_not_stop_the_stage(api, volume):  # noqa: F811
    with_letter(api, parties=KODA_AMONG, volume=volume)
    counts = _night()

    assert (counts.invitations_new, counts.errors) == (1, [])
    document = ParliamentDocument.objects.get(uuid=LETTER)
    assert (document.koda_role, document.volume_uuid) == (KodaRole.ADDRESSEE, None)


def test_one_letters_defect_does_not_stop_the_others(api, monkeypatch):  # noqa: F811
    with_letter(api, parties=KODA_AMONG)
    listed = api.json["/api/documents"]({})
    listed["_embedded"]["content"].insert(0, {"uuid": "11111111-1111-4111-8111-111111111111"})
    api.json["/api/documents"] = listed
    api.json["/api/documents/11111111-1111-4111-8111-111111111111"] = {
        "uuid": "11111111-1111-4111-8111-111111111111",
        "files": 5,
    }
    counts = _night()

    assert counts.invitations_new == 1
    assert [error["viga"] for error in counts.errors] == ["TypeError"]


def test_a_full_page_without_a_page_count_is_an_error(monkeypatch):
    full = {"_embedded": {"content": [{"uuid": str(n)} for n in range(client.PAGE_SIZE)]}}
    monkeypatch.setattr(client, "get_json", lambda *args, **kwargs: full)
    with pytest.raises(FetchError):
        list(client.pages("/api/documents", {}))

    short = {"_embedded": {"content": [{"uuid": "1"}]}}
    monkeypatch.setattr(client, "get_json", lambda *args, **kwargs: short)
    assert len(list(client.pages("/api/documents", {}))) == 1
