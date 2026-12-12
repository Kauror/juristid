"""The AI helpers' switches (docs/adr/0255 §1–§2, §4, §6).

Off by default, changed only by a verified technical administrator on Haldus →
AI abilised, every change logged with its actor, scoped by Teema, vastutaja and
(for the bill helper) at most five bills, and a helper that is off never runs.
"""

from __future__ import annotations

import json

import pytest
from django.core.management import call_command
from django.urls import reverse

from app.ai_helpers import runner, switches
from app.ai_helpers.enums import Helper
from app.ai_helpers.models import HelperSwitch, HelperSwitchChange
from app.matters.models import Matter
from app.riigikogu.models import Bill
from tests import factories
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified
from tests.refusals import refused


@pytest.fixture(autouse=True)
def _gate(settings):
    return apply_admin_gate(settings)


def _bill(mark: int, code: str = "SE") -> Bill:
    import uuid

    return Bill.objects.create(uuid=uuid.uuid4(), mark=mark, type_code=code, membership=15)


@pytest.mark.django_db
def test_every_helper_starts_off():
    assert set(HelperSwitch.objects.values_list("helper", flat=True)) == set(Helper.values)
    assert not HelperSwitch.objects.filter(enabled=True).exists()
    assert not any(switches.is_on(h) for h in Helper.values)


@pytest.mark.django_db
def test_a_helper_that_is_off_runs_nothing(monkeypatch):
    called = []
    monkeypatch.setitem(runner.RUNNERS, Helper.VALDKOND, lambda *a: called.append(a))
    result = runner.run_one(Helper.VALDKOND)
    assert result.state == runner.OFF and called == []


@pytest.mark.django_db
def test_a_helper_that_is_on_runs_within_its_batch(monkeypatch):
    seen = []

    def fake(switch, limit, dry_run, model):
        seen.append(limit)
        return runner.Result(switch.helper, considered=limit)

    monkeypatch.setitem(runner.RUNNERS, Helper.VALDKOND, fake)
    admin = factories.UserFactory()
    switches.update(Helper.VALDKOND, enabled=True, matters=[], owners=[], batch_size=7, actor=admin)
    assert runner.run_one(Helper.VALDKOND).considered == 7
    assert runner.run_one(Helper.VALDKOND, limit=3).considered == 3
    assert seen == [7, 3]


@pytest.mark.django_db
def test_one_helpers_failure_is_not_the_others(monkeypatch):
    def broken(*args):
        raise RuntimeError("boom")

    monkeypatch.setitem(runner.RUNNERS, Helper.VALDKOND, broken)
    admin = factories.UserFactory()
    switches.update(Helper.VALDKOND, enabled=True, matters=[], owners=[], batch_size=5, actor=admin)
    results = {r.helper: r.state for r in runner.run()}
    assert results[Helper.VALDKOND] == runner.FAILED
    assert results[Helper.KODA_SAID] == runner.OFF


@pytest.mark.django_db
def test_every_change_is_logged_with_its_actor_and_an_unchanged_save_is_not():
    admin = factories.UserFactory()
    matter = factories.MatterFactory()
    switches.update(
        Helper.VALDKOND, enabled=True, matters=[matter], owners=[], batch_size=20, actor=admin
    )
    switches.update(
        Helper.VALDKOND, enabled=True, matters=[matter], owners=[], batch_size=20, actor=admin
    )
    change = HelperSwitchChange.objects.get()
    assert change.actor == admin
    assert change.before["enabled"] is False and change.after["enabled"] is True
    assert change.after["matters"] == [matter.display_reference]


@pytest.mark.django_db
def test_the_scope_narrows_to_listed_teemad_and_vastutajad():
    admin = factories.UserFactory()
    owner = factories.UserFactory()
    mine = factories.MatterFactory(owner=owner)
    other = factories.MatterFactory()
    switch = switches.update(
        Helper.VALDKOND, enabled=True, matters=[], owners=[owner], batch_size=20, actor=admin
    )
    assert list(switches.scoped_matters(switch, Matter.objects.all())) == [mine]
    switch = switches.update(
        Helper.VALDKOND, enabled=True, matters=[other], owners=[], batch_size=20, actor=admin
    )
    assert list(switches.scoped_matters(switch, Matter.objects.all())) == [other]


@pytest.mark.django_db
def test_an_unknown_teema_or_bill_is_refused_by_name():
    with refused("Neid teemasid ei leitud: 1999_999."):
        switches.resolve_matters("1999_999")
    with refused(
        "Neid eelnõusid ei leitud: 9 SE. Eelnõu peab olema Juristides juba loetud "
        "(seotud mõne teemaga)."
    ):
        switches.resolve_bills("9 SE")


@pytest.mark.django_db
def test_the_bill_helper_takes_at_most_five_bills_and_the_others_take_none():
    for mark in range(1, 7):
        _bill(mark)
    assert len(switches.resolve_bills("1 SE, 2 SE 3SE")) == 3
    with refused("Korraga võib valida kuni 5 eelnõu."):
        switches.resolve_bills("1 SE 2 SE 3 SE 4 SE 5 SE 6 SE")
    with refused("Eelnõusid saab valida ainult abilisele «Mis eelnõus muutus»."):
        switches.update(
            Helper.VALDKOND,
            enabled=False,
            matters=[],
            owners=[],
            bills=switches.resolve_bills("1 SE"),
            batch_size=5,
            actor=None,
        )


@pytest.mark.django_db
def test_the_batch_is_bounded():
    with refused("Partii peab olema 1 kuni 200."):
        switches.update(
            Helper.KODA_SAID, enabled=True, matters=[], owners=[], batch_size=0, actor=None
        )
    with refused("Partii peab olema 1 kuni 200."):
        switches.update(
            Helper.KODA_SAID, enabled=True, matters=[], owners=[], batch_size=201, actor=None
        )


@pytest.mark.django_db
def test_the_page_is_for_a_verified_technical_administrator_only(client):
    url = reverse("haldus:ai_helpers")
    assert client.get(url).status_code in (302, 404)
    admin, secret = full_admin()
    verified(client, admin, secret)
    assert client.get(url).status_code in (302, 403, 404)


@pytest.mark.django_db
def test_the_administrator_switches_a_helper_on_with_a_scope(client):
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    matter = factories.MatterFactory()
    page = client.get(reverse("haldus:ai_helpers"))
    assert page.status_code == 200
    html = page.content.decode()
    assert "Valdkonna ja menetlusliigi ettepanekud · väljas" in html
    assert "Mis eelnõus muutus · väljas" in html

    response = client.post(
        reverse("haldus:ai_helpers_save", kwargs={"helper": Helper.VALDKOND}),
        {"sees": "1", "teemad": matter.display_reference, "partii": "10"},
    )
    assert response.status_code == 302
    switch = HelperSwitch.objects.get(helper=Helper.VALDKOND)
    assert switch.enabled and switch.batch_size == 10
    assert list(switch.matters.all()) == [matter]
    assert HelperSwitchChange.objects.get().actor == tech


@pytest.mark.django_db
def test_a_refused_scope_changes_nothing(client):
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    client.post(
        reverse("haldus:ai_helpers_save", kwargs={"helper": Helper.KODA_SAID}),
        {"sees": "1", "teemad": "1999_999", "partii": "10"},
    )
    assert not HelperSwitch.objects.get(helper=Helper.KODA_SAID).enabled
    assert not HelperSwitchChange.objects.exists()


@pytest.mark.django_db
def test_the_command_reports_each_helper_and_sends_nothing_while_off(capsys):
    call_command("run_ai_helpers", "--outcome-json")
    out = capsys.readouterr().out
    line = next(x for x in out.splitlines() if x.startswith("OUTCOME-JSON "))
    payload = json.loads(line.removeprefix("OUTCOME-JSON "))
    states = {h["helper"]: h["state"] for h in payload["helpers"]}
    assert states == dict.fromkeys(Helper.values, runner.OFF)
    assert payload["failed"] == []


def _migrate_switches_to(target: tuple[str, str]) -> None:
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate([target])


@pytest.mark.django_db
def test_the_switch_migration_reverses_and_reapplies_over_a_switched_on_helper():
    """`ai_helpers/0002` over rows: a switch somebody turned on stays on, and scoped.

    Reversed, it leaves the rows (they go with the table); applied again over them,
    it adds only the switches that are missing and never turns one off.
    """
    matter = factories.MatterFactory()
    on = switches.update(
        Helper.VALDKOND, enabled=True, matters=[matter], owners=[], batch_size=7, actor=None
    )
    HelperSwitch.objects.filter(helper=Helper.KODA_SAID).delete()
    try:
        _migrate_switches_to(("ai_helpers", "0001_initial"))
        _migrate_switches_to(("ai_helpers", "0002_the_three_switches"))
    finally:
        _migrate_switches_to(("ai_helpers", "0002_the_three_switches"))
    on.refresh_from_db()
    assert on.enabled is True and on.batch_size == 7 and list(on.matters.all()) == [matter]
    assert HelperSwitch.objects.get(helper=Helper.KODA_SAID).enabled is False
