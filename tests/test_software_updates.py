"""Haldus → Tarkvara versioonid (docs/adr/0256): the update watch as the host hands it over, what
this process runs, and the overview's reminder line. Nothing here fetches or updates anything."""

from __future__ import annotations

import datetime as dt
import io
import json

import pytest
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from app.software_updates import reading
from app.software_updates.models import WatchReading
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

TITLE = "Update watch: 0 security, 2 updates (2026-12-12)"
DATA = {
    "advisories": [],
    "packages": [
        {"package": "django", "current": "5.2.19", "newest": "5.2.20", "kind": "patch"},
        {"package": "pypdf", "current": "7.2.0", "newest": "7.3.1", "kind": "minor"},
    ],
    "images": [],
    "vendored": [],
    "held": [{"package": "django", "current": "5.2.19", "newest": "6.1.4", "reason": "LTS"}],
    "inventory": [
        {
            "kind": "python",
            "name": "django",
            "current": "5.2.19",
            "newest": "5.2.20",
            "status": "update",
        },
        {"kind": "python", "name": "nh3", "current": "0.3.8", "newest": "", "status": "current"},
        {
            "kind": "image",
            "name": "postgres:18",
            "current": "18",
            "newest": "",
            "status": "current",
        },
    ],
    "errors": [],
}


def _issue(title: str = TITLE, data: dict | None = DATA, extra: str = "") -> bytes:
    body = "# report\n<!-- update-watch-fingerprint: ab12 -->\n" + extra
    if data is not None:
        body += f"<!-- update-watch-data: {json.dumps(data).replace('>', chr(92) + 'u003e')} -->\n"
    return json.dumps([{"number": 7, "title": title, "body": body}]).encode()


NOW = dt.datetime(2026, 12, 12, 6, 0, tzinfo=dt.UTC)


# -- reading the hand-over ----------------------------------------------------------------


def test_a_good_issue_is_read() -> None:
    parsed = reading.parse(_issue())
    assert parsed.readable and parsed.problem == ""
    assert (parsed.watch_date, parsed.security, parsed.updates) == (dt.date(2026, 12, 12), 0, 2)
    assert parsed.fingerprint == "ab12"
    assert parsed.data["packages"][0]["newest"] == "5.2.20"


@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        (b"", "GitHub ei vastanud"),
        (b"not json", "ei ole loetav JSON"),
        (b"[]", "avatud «update-watch» teemat ei leitud"),
        (json.dumps([{"title": "Something else"}]).encode(), "pealkiri"),
    ],
)
def test_an_unreadable_hand_over_says_why(raw: bytes, problem: str) -> None:
    parsed = reading.parse(raw)
    assert not parsed.readable and problem in parsed.problem


def test_an_issue_without_data_still_gives_its_counts() -> None:
    parsed = reading.parse(_issue(data=None))
    assert parsed.readable and parsed.updates == 2 and parsed.data == {}
    assert "andmeplokki" in parsed.problem


def test_the_data_is_trimmed_to_names_and_versions() -> None:
    hostile = dict(DATA)
    hostile["packages"] = [
        {"package": "<script>x</script>", "current": "1", "newest": "2", "kind": "minor", "x": 1}
    ]
    hostile["unexpected"] = {"anything": "at all"}
    cleaned = reading.parse(_issue(data=hostile)).data
    assert cleaned["packages"] == [{"package": "", "current": "1", "newest": "2", "kind": "minor"}]
    assert "unexpected" not in cleaned


@pytest.mark.django_db
def test_the_command_stores_the_reading_and_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    stdin = io.TextIOWrapper(io.BytesIO(_issue()))
    monkeypatch.setattr("sys.stdin", stdin)
    out = io.StringIO()
    call_command("record_update_watch", "--unraid", "7.2.2", "--docker", "28.5.1", stdout=out)
    assert "recorded: watch 2026-12-12, 0 security, 2 updates" in out.getvalue()
    stored = WatchReading.objects.get()
    assert stored.host == {"unraid": "7.2.2", "docker": "28.5.1"}


@pytest.mark.django_db
def test_only_the_newest_readings_are_kept() -> None:
    for _ in range(WatchReading.KEEP + 5):
        reading.record(b"", {})
    assert WatchReading.objects.count() == WatchReading.KEEP


# -- the page and the reminder --------------------------------------------------------------


@pytest.mark.django_db
def test_nothing_handed_over_is_said_not_shown_as_current() -> None:
    state, text = reading.signal_text(NOW)
    assert state == "unknown" and "pole uuenduste jälgija tulemust veel üle andnud" in text
    assert reading.overview(NOW).stale


@pytest.mark.django_db
def test_waiting_updates_are_a_reminder() -> None:
    stored = reading.record(_issue(), {"unraid": "7.2.2"})
    WatchReading.objects.filter(pk=stored.pk).update(read_at=NOW - dt.timedelta(hours=2))
    state, text = reading.signal_text(NOW)
    assert state == "problem"
    assert text == "Uuendusi saadaval 2 (django, pypdf); turvateateid pole."


@pytest.mark.django_db
def test_an_advisory_is_named_first() -> None:
    reading.record(_issue("Update watch: 1 security, 2 updates (2026-12-12)"), {})
    state, text = reading.signal_text(NOW)
    assert state == "problem" and text.startswith("Turvateateid 1;")


@pytest.mark.django_db
def test_an_old_hand_over_or_a_stopped_watch_is_unknown() -> None:
    stored = reading.record(_issue(), {})
    WatchReading.objects.filter(pk=stored.pk).update(read_at=NOW - dt.timedelta(hours=40))
    assert reading.signal_text(NOW)[0] == "unknown"
    stored = reading.record(_issue("Update watch: 0 security, 2 updates (2026-12-01)"), {})
    WatchReading.objects.filter(pk=stored.pk).update(read_at=NOW)
    state, text = reading.signal_text(NOW)
    assert state == "unknown" and "seisma jäänud" in text


@pytest.mark.django_db
def test_the_overview_lists_every_component_attention_first() -> None:
    stored = reading.record(_issue(), {"unraid": "7.2.2", "docker": "28.5.1"})
    WatchReading.objects.filter(pk=stored.pk).update(read_at=NOW)
    found = reading.overview(NOW)
    names = [(r.kind, r.name) for r in found.rows]
    assert names[0] == ("python", "django")  # the waiting update leads
    assert {("runtime", "Python"), ("runtime", "PostgreSQL"), ("host", "Unraid")} <= set(names)
    django = found.rows[0]
    assert django.running  # the installed package, read here
    assert django.newest == "5.2.20" and django.status_label == "Uuendus saadaval"
    host = {r.name: r.running for r in found.rows if r.kind == "host"}
    assert host == {"Unraid": "7.2.2", "Docker Engine": "28.5.1"}
    assert found.held[0]["newest"] == "6.1.4"


@pytest.fixture
def _gate(settings):
    return apply_admin_gate(settings)


@pytest.mark.django_db
def test_the_page_is_for_a_verified_technical_administrator_only(client, _gate):
    url = reverse("haldus:software")
    assert client.get(url).status_code in (302, 404)
    admin, secret = full_admin()
    verified(client, admin, secret)
    assert client.get(url).status_code in (302, 403, 404)


@pytest.mark.django_db
def test_the_page_shows_versions_and_the_overview_reminds(client, _gate):
    today = timezone.now().date()
    title = f"Update watch: 0 security, 2 updates ({today:%Y-%m-%d})"
    stored = reading.record(_issue(title), {"unraid": "7.2.2", "docker": "28.5.1"})
    WatchReading.objects.filter(pk=stored.pk).update(read_at=timezone.now())
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    page = client.get(reverse("haldus:software"))
    assert page.status_code == 200
    html = page.content.decode()
    assert "Saadaval uuendused" in html and "5.2.20" in html
    assert "Hoitud otsusega" in html and "6.1.4" in html
    assert "PostgreSQL" in html and "7.2.2" in html
    overview = client.get(reverse("haldus:index")).content.decode()
    assert "Tarkvara versioonid" in overview
    assert "Uuendusi saadaval 2 (django, pypdf)" in overview
