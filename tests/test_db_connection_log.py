"""Haldus → Andmebaasi ühendused: PostgreSQL's connection log, read-only (docs/adr/0257, H-03).

The reader keeps connections, disconnections and refused sign-ins and nothing else; a line's
statement or detail never reaches the page; it reads a bounded tail of each file; the page is for a
verified technical administrator only.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from django.urls import reverse

from app.haldus import db_connections
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

NOW = dt.datetime(2026, 12, 13, 12, 0, tzinfo=dt.UTC)


def _line(at: str, message: str, severity: str = "LOG", **extra: str) -> str:
    row = {
        "timestamp": f"{at} UTC",
        "user": "juristid",
        "dbname": "juristid",
        "remote_host": "172.18.0.5",
        "application_name": "",
        "error_severity": severity,
        "message": message,
        **extra,
    }
    return json.dumps(row)


def _write(directory: Path, name: str, lines: list[str]) -> None:
    (directory / name).write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def log(tmp_path, settings):
    settings.JURISTID_DB_LOG_DIR = str(tmp_path)
    _write(
        tmp_path,
        "postgresql-Sun.json",
        [
            _line(
                "2026-12-13 11:00:00.100", "connection authorized: user=juristid database=juristid"
            ),
            _line(
                "2026-12-13 11:05:00.000",
                "disconnection: session time: 0:05:00.120 user=juristid database=juristid",
            ),
            _line(
                "2026-12-13 11:30:00.000",
                'password authentication failed for user "juristid_mcp"',
                "FATAL",
                user="juristid_mcp",
                detail="Connection matched file line 128",
            ),
            _line(
                "2026-12-13 11:40:00.000",
                'duplicate key value violates unique constraint "x"',
                "ERROR",
                statement="INSERT INTO matters VALUES ('Salajane teema')",
            ),
            "not json at all",
        ],
    )
    _write(
        tmp_path,
        "postgresql-Mon.json",
        [
            _line(
                "2026-12-01 09:00:00.000",
                'no pg_hba.conf entry for host "10.0.0.9", user "x", database "y"',
                "FATAL",
                user="x",
            ),
        ],
    )
    return tmp_path


def test_only_connections_disconnections_and_refusals_are_kept(log):
    events = db_connections.read_events(log)
    assert [e.kind for e in events] == ["refused", "disconnected", "connected", "refused"]
    refused = events[0]
    assert refused.user == "juristid_mcp" and "password authentication failed" in refused.reason
    assert events[1].duration == "5 min 0 s"


def test_a_statement_never_reaches_the_result(log):
    text = repr(db_connections.read_events(log))
    assert "Salajane" not in text and "INSERT" not in text and "matched file line" not in text


def test_the_overview_counts_refusals_by_day_week_and_login(log):
    found = db_connections.overview(now=NOW)
    assert found.enabled and not found.problem
    assert (found.refused_day, found.refused_week) == (1, 1)
    assert found.refused_by_login == [("juristid_mcp", 1)]
    assert found.connected_day == 1


def test_only_the_tail_of_a_large_file_is_read(tmp_path, monkeypatch):
    old = _line("2026-12-13 01:00:00.000", "connection authorized: user=old", user="old")
    new = _line("2026-12-13 02:00:00.000", "connection authorized: user=new", user="new")
    monkeypatch.setattr(db_connections, "TAIL_BYTES", len(new) + 10)
    _write(tmp_path, "postgresql-Sun.json", [old] * 50 + [new])
    assert [e.user for e in db_connections.read_events(tmp_path)] == ["new"]


def test_without_a_directory_the_log_is_off(settings):
    settings.JURISTID_DB_LOG_DIR = ""
    found = db_connections.overview()
    assert not found.enabled and found.events == []


def test_a_missing_directory_is_said(settings, tmp_path):
    settings.JURISTID_DB_LOG_DIR = str(tmp_path / "puudub")
    assert db_connections.overview().problem == "Andmebaasi logi kausta ei leitud."


def test_timestamps_outside_utc_are_not_guessed():
    assert db_connections._timestamp("2026-12-13 04:09:19.322 UTC") == dt.datetime(
        2026, 12, 13, 4, 9, 19, 322000, tzinfo=dt.UTC
    )
    assert db_connections._timestamp("2026-12-13 04:09:19 EET") is None
    assert db_connections._timestamp("") is None


@pytest.mark.django_db
def test_current_sessions_include_this_one_and_no_query():
    sessions = db_connections.current_sessions()
    assert sessions and all(not hasattr(s, "query") for s in sessions)


@pytest.fixture
def _gate(settings):
    return apply_admin_gate(settings)


@pytest.mark.django_db
def test_the_page_is_for_a_verified_technical_administrator_only(client, _gate, log):
    url = reverse("haldus:db_connections")
    assert client.get(url).status_code in (302, 404)
    admin, secret = full_admin()
    verified(client, admin, secret)
    assert client.get(url).status_code in (302, 403, 404)


@pytest.mark.django_db
def test_the_page_shows_the_refusal_and_the_open_sessions(client, _gate, log):
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    page = client.get(reverse("haldus:db_connections"))
    assert page.status_code == 200
    html = page.content.decode()
    assert "Andmebaasi ühendused" in html and "Praegu avatud" in html
    assert "juristid_mcp" in html and "password authentication failed" in html
    assert "Salajane" not in html
    assert client.post(reverse("haldus:db_connections")).status_code == 405
