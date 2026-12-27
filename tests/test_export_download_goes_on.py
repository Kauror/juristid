"""A broken download of an export file goes on from where it stopped (docs/adr/0268 §10)."""

from __future__ import annotations

import datetime as dt

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.utils import timezone

from app.accounts import admin_session
from app.audit.enums import SecurityEventType
from app.data_export import requests, slots
from app.data_export.models import ExportRequest, ExportState
from tests.test_haldus_export import _events, _finished, _link, folder, signed  # noqa: F401

pytestmark = pytest.mark.django_db

CONTENT = bytes(range(200))


@pytest.fixture
def item(signed, folder, monkeypatch):  # noqa: F811
    """Closing a response ends the request, and Django then drops the test's own connection."""
    monkeypatch.setattr(connection, "close_if_unusable_or_obsolete", lambda: None)
    monkeypatch.setattr("app.haldus.export_views.BLOCK", 30)
    made = _finished(folder, signed.admin)
    (folder / made.folder / made.parts[0]["name"]).write_bytes(CONTENT)
    return made


def _ask(client, item, **headers):
    response = client.get(_link(item), headers=headers)
    body = b"".join(response.streaming_content) if response.streaming else response.content
    response.close()
    return response, body


def test_the_rest_of_a_broken_download_is_sent(signed, item):  # noqa: F811
    whole, body = _ask(signed, item)
    assert (whole.status_code, body) == (200, CONTENT)
    assert whole["Accept-Ranges"] == "bytes"

    rest, body = _ask(signed, item, Range="bytes=70-", **{"If-Range": whole["ETag"]})

    assert (rest.status_code, body) == (206, CONTENT[70:])
    assert rest["Content-Range"] == "bytes 70-199/200"
    assert rest["Content-Length"] == "130"
    assert "no-store" in rest["Cache-Control"]
    # Each request is in the security log, as each whole download is.
    assert len(_events(SecurityEventType.DATA_EXPORT_DOWNLOADED)) == 2


@pytest.mark.parametrize(
    ("asked", "content_range", "body"),
    [
        ("bytes=10-19", "bytes 10-19/200", CONTENT[10:20]),
        ("bytes=190-900", "bytes 190-199/200", CONTENT[190:]),
        ("bytes=0-", "bytes 0-199/200", CONTENT),
    ],
)
def test_one_range_is_answered_exactly(signed, item, asked, content_range, body):  # noqa: F811
    response, sent = _ask(signed, item, Range=asked)
    assert (response.status_code, response["Content-Range"], sent) == (206, content_range, body)


@pytest.mark.parametrize("asked", ["bytes=0-1,5-9", "bytes=-5", "bytes=9-5", "lehed=1-2", "bytes="])
def test_any_other_form_gets_the_whole_file(signed, item, asked):  # noqa: F811
    response, body = _ask(signed, item, Range=asked)
    assert (response.status_code, body) == (200, CONTENT)
    assert not response.has_header("Content-Range")


def test_a_file_that_changed_since_is_sent_whole(signed, item, folder):  # noqa: F811
    before, _ = _ask(signed, item)
    (folder / item.folder / item.parts[0]["name"]).write_bytes(CONTENT + b"uus")

    response, body = _ask(signed, item, Range="bytes=70-", **{"If-Range": before["ETag"]})

    assert (response.status_code, body) == (200, CONTENT + b"uus")


def test_a_start_past_the_end_hands_out_nothing(signed, item):  # noqa: F811
    for _ in range(slots.SLOTS + 1):  # and keeps no place either
        response, body = _ask(signed, item, Range="bytes=200-")
        assert (response.status_code, body) == (416, b"")
        assert response["Content-Range"] == "bytes */200"
    assert not _events(SecurityEventType.DATA_EXPORT_DOWNLOADED)


def test_the_rest_needs_the_same_fresh_proof(signed, item, monkeypatch):  # noqa: F811
    monkeypatch.setattr(admin_session, "needs_fresh_proof", lambda request: True)

    response, body = _ask(signed, item, Range="bytes=70-")

    # Not a redirect: the browser would add the page it leads to to the file.
    assert (response.status_code, body) == (403, b"")
    assert _ask(signed, item)[0].status_code == 302
    assert not _events(SecurityEventType.DATA_EXPORT_DOWNLOADED)


def test_the_rest_of_a_deleted_or_old_export_is_not_there(signed, item):  # noqa: F811
    ExportRequest.objects.filter(pk=item.pk).update(
        expires_at=timezone.now() - dt.timedelta(minutes=1)
    )
    assert _ask(signed, item, Range="bytes=70-")[0].status_code == 404
    requests.delete(item, actor=get_user_model().objects.get(pk=signed.admin.pk))
    item.refresh_from_db()
    assert item.state == ExportState.DELETED
    assert _ask(signed, item, Range="bytes=70-")[0].status_code == 404
