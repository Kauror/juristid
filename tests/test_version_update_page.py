"""Haldus → Versiooni uuendamine, and the warning on every open page (docs/adr/0275)."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from django.urls import reverse
from django.utils import timezone

from app.accounts import admin_session, middleware
from app.audit.enums import SecurityEventType
from app.audit.models import SecurityAuditEvent
from app.haldus import overview
from app.version_update import reports, requests
from app.version_update.models import State, UpdateRequest, UpdaterReport
from tests.admin_session import apply_admin_gate, choose, full_admin, pass_gate, verified
from tests.factories import UserFactory
from tests.test_version_update import FINGERPRINT, offered, report

pytestmark = pytest.mark.django_db

PAGE = "/haldus/versioon/"
CLOSING = "/uuendamine/sulgemine/"
PRESS = {"sequence": "7", "fingerprint": FINGERPRINT, "when": "NOW"}


@pytest.fixture
def signed(client, settings):
    apply_admin_gate(settings)
    client.admin, client.secret = full_admin()
    reports.receive(report(offered()))
    return verified(client, client.admin, client.secret)


def shown(client: Any) -> str:
    response = client.get(PAGE)
    assert response.status_code == 200
    return response.content.decode()


def went(*steps: str, **result: Any) -> UpdateRequest:
    """The open request, taken by the updater and moved on."""
    item = UpdateRequest.objects.get(state=State.PENDING)
    for step in steps:
        if step == State.STARTED:
            assert requests.start(item.pk)
        else:
            requests.result(item.pk, step, **result)
    item.refresh_from_db()
    return item


# -- the page ------------------------------------------------------------------------------


def test_a_new_version_is_shown_with_its_changes_and_the_night_preselected(signed):
    body = shown(signed)
    assert "Uus versioon r201" in body and "Otsing leiab ka lühendi järgi." in body
    assert "Täna öösel kell 2.30–5.00" in body
    assert 'value="NIGHT" checked' in body and 'value="NOW" checked' not in body
    assert ">Uuenda</button>" in body and "Kiire" not in body
    assert "Varasemad uuendused" not in body


def test_from_the_press_to_the_result(signed):
    assert signed.post(PAGE, PRESS).status_code == 302
    item = UpdateRequest.objects.get()
    assert (item.requested_by, item.sequence, item.when) == (signed.admin, 7, "NOW")
    body = shown(signed)
    assert "Algab" in body and "Sulgub" in body and ">Tühista</button>" in body
    assert ">Uuenda</button>" not in body

    went(State.STARTED)
    assert ">Tühista</button>" not in shown(signed)
    went_on = UpdateRequest.objects.get()
    requests.result(went_on.pk, State.WATCHING, at=went_on.started_at + dt.timedelta(minutes=18))
    body = shown(signed)
    assert "Jälgimisel" in body and "Jälgimise lõpp" in body

    requests.result(went_on.pk, State.INSTALLED)
    reports.receive(report())
    body = shown(signed)
    assert "Uuendusi ei ole" in body and "<td>18 min</td>" in body
    kinds = SecurityAuditEvent.objects.values_list("event_type", flat=True)
    assert SecurityEventType.VERSION_UPDATE_REQUESTED in kinds


def test_tonight_can_be_called_off(signed):
    signed.post(PAGE, {**PRESS, "when": "NIGHT"})
    body = shown(signed)
    assert "Ootab" in body and "Algus" in body
    item = UpdateRequest.objects.get()
    assert signed.post(f"{PAGE}{item.pk}/tuhista/").status_code == 302
    item.refresh_from_db()
    assert item.state == State.CANCELLED
    body = shown(signed)
    assert "Tühistatud" in body and ">Uuenda</button>" in body


def test_an_urgent_version_has_now_preselected(signed):
    reports.receive(report(offered(urgent=True)))
    body = shown(signed)
    assert "Kiire" in body and 'value="NOW" checked' in body


def test_a_version_that_changes_data_has_no_night(signed):
    reports.receive(report(offered(night_allowed=False)))
    body = shown(signed)
    assert "Täna öösel" not in body and "sulgub 10 minuti pärast." in body
    signed.post(PAGE, {**PRESS, "when": "NIGHT"})
    assert not UpdateRequest.objects.exists()


def test_no_visible_changes_and_a_return(signed):
    reports.receive(report(offered(changes=[])))
    assert "Nähtavaid muudatusi ei ole" in shown(signed)
    reports.receive(report(offered(changes=[], is_return=True)))
    body = shown(signed)
    assert "Taastatakse eelmine versioon." in body
    assert "Mis muutub" not in body and "Nähtavaid" not in body and ">Uuenda</button>" in body


def test_new_host_files_first(signed):
    reports.receive(report(offered(needs_host_files=True)))
    body = shown(signed)
    assert "Ootab IT-d" in body and "Enne tuleb uuendada serveri faile" in body
    assert ">Uuenda</button>" not in body
    signed.post(PAGE, PRESS)
    assert not UpdateRequest.objects.exists()


@pytest.mark.parametrize("steps", [(State.STARTED, State.WENT_BACK), (State.STARTED, State.FAILED)])
def test_a_failed_version_has_no_button_until_another_comes(signed, steps):
    signed.post(PAGE, PRESS)
    went(*steps)
    for offer in (offered(), None):
        reports.receive(report(offer))
        body = shown(signed)
        assert "Ebaõnnestus" in body and "Töötab" in body and ">Uuenda</button>" not in body
    reports.receive(report(offered(sequence=8, fingerprint="b" * 64, version="r202")))
    assert "Uus versioon r202" in shown(signed) and ">Uuenda</button>" in shown(signed)


def test_a_failure_a_person_repaired_is_history(signed):
    """The version that failed is the one that runs now."""
    signed.post(PAGE, PRESS)
    went(State.STARTED, State.FAILED)
    reports.receive(report())
    assert overview._version_update(None).attention  # type: ignore[arg-type]
    reports.receive(report(running={"version": "r201", "installed_at": None}))
    body = shown(signed)
    assert "Uuendusi ei ole" in body and "Töötab" not in body
    assert body.count("Ebaõnnestus") == 1  # in «Varasemad uuendused»
    found = overview._version_update(None)  # type: ignore[arg-type]
    assert (found.text, found.attention) == ("Uuendusi ei ole", False)


def test_one_that_did_not_start_says_why_and_can_be_asked_for_again(signed):
    signed.post(PAGE, PRESS)
    went(State.STARTED)
    item = UpdateRequest.objects.get()
    requests.result(item.pk, State.NOT_STARTED, reason="SPACE")
    body = shown(signed)
    assert "Ei alanud" in body and "Serveris ei ole piisavalt vaba ruumi" in body
    signed.post(PAGE, PRESS)
    assert requests.open_request()


def test_a_silent_server_gets_no_button(signed):
    UpdaterReport.objects.update(received_at=timezone.now() - dt.timedelta(days=2))
    body = shown(signed)
    assert "Server ei vasta" in body and ">Uuenda</button>" not in body


# -- who, and how fresh --------------------------------------------------------------------


def test_nobody_else_finds_it(client, settings):
    apply_admin_gate(settings)
    reports.receive(report(offered()))
    admin, _ = full_admin()
    item = requests.ask(actor=admin, sequence=7, fingerprint=FINGERPRINT, when="NOW")
    assert item
    pass_gate(client)
    choose(client, UserFactory())
    assert client.get(PAGE).status_code == 404
    assert client.post(PAGE, PRESS).status_code == 404
    assert client.post(f"{PAGE}{item.pk}/tuhista/").status_code == 404
    item.refresh_from_db()
    assert item.state == State.PENDING


def test_there_is_no_page_where_no_updater_reports(signed):
    UpdaterReport.objects.all().delete()
    assert signed.get(PAGE).status_code == 404


def test_an_old_proof_starts_nothing_and_the_choice_is_kept(signed, monkeypatch):
    with monkeypatch.context() as stale:
        stale.setattr(admin_session, "needs_fresh_proof", lambda request: True)
        response = signed.post(PAGE, PRESS)
        assert response["Location"].startswith(reverse("haldus:reauthenticate"))
    assert not UpdateRequest.objects.exists()
    assert 'value="NOW" checked' in shown(signed)


@pytest.mark.parametrize(
    "change",
    [{"sequence": "8"}, {"sequence": "x"}, {"fingerprint": "b" * 64}, {"when": "LATER"}],
)
def test_only_what_the_page_showed_can_be_asked_for(signed, change):
    assert signed.post(PAGE, {**PRESS, **change}).status_code == 302
    assert not UpdateRequest.objects.exists()


# -- Haldus → Ülevaade ---------------------------------------------------------------------


def test_the_overview_says_when_a_version_waits_and_when_one_failed(signed):
    def line() -> tuple[str, bool]:
        found = overview._version_update(None)  # type: ignore[arg-type]
        return found.text, found.attention

    assert line() == ("Uus versioon r201 ootab", True)
    assert "Uus versioon r201 ootab" in signed.get("/haldus/").content.decode()
    signed.post(PAGE, PRESS)
    assert line() == ("Ootab", False)
    went(State.STARTED, State.WENT_BACK)
    assert line() == ("Uuendamine ebaõnnestus", True)


# -- every open page -----------------------------------------------------------------------


def test_every_open_page_hears_ten_minutes_ahead(signed, client):
    assert signed.get(CLOSING).json() == {"line": ""}
    item = requests.ask(actor=signed.admin, sequence=7, fingerprint=FINGERPRINT, when="NOW")
    assert item
    at = timezone.localtime(item.not_before)
    line = f"Eelnõude töölaud sulgub uuendamiseks kell {at.hour}.{at.minute:02d}. Salvesta oma töö."
    assert signed.get(CLOSING).json() == {"line": line}
    early = item.not_before - requests.WARNING - dt.timedelta(seconds=1)
    assert requests.closes_at(early) is None
    requests.start(item.pk)
    assert signed.get(CLOSING).json() == {"line": line}
    requests.result(item.pk, State.WATCHING)
    assert signed.get(CLOSING).json() == {"line": ""}


def test_the_page_asks_and_that_keeps_nobody_signed_in(signed, client, rf):
    assert f'data-closing-notice="{CLOSING}"' in shown(signed)
    assert reverse("version_update:closing") == CLOSING
    assert middleware._speaks_by_itself(rf.get(CLOSING))
    assert not middleware._speaks_by_itself(rf.get(PAGE))


def test_a_visitor_outside_the_gate_hears_nothing(client, settings):
    apply_admin_gate(settings)
    assert client.get(CLOSING).status_code == 302
