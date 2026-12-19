"""The MCP call log (docs/adr/0252): what is kept, who may write it, who may read it, how long.

The gateway appends one row per tool call for the `mcp` process (which holds a read-only role),
the user on the row is the bearer token's, the model's own words are kept clipped and nothing
else, and the Haldus page is for a verified technical administrator only.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.urls import reverse
from django.utils import timezone

from app.mcp_writes import call_log, db_role
from app.mcp_writes.models import McpToolCall
from tests import factories
from tests import test_mcp_write_gateway as gw
from tests import test_mcp_write_proposals_support as support
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

transactional = gw.transactional
writes_on = gw.writes_on


@pytest.fixture(autouse=True)
def _gate(settings):
    return apply_admin_gate(settings)


def test_the_gateway_may_only_insert_into_the_call_log():
    assert db_role.GATEWAY_WRITES["mcp_writes_mcptoolcall"] == ("INSERT",)
    assert "mcp_writes_mcptoolcall" in db_role.READABLE
    assert not db_role.is_denied("mcp_writes_mcptoolcall")


def test_the_read_role_does_not_read_the_call_log():
    from app.mcp_server import db_role as read_role

    assert "mcp_writes_mcptoolcall" in read_role.WITHHELD_TABLES


def test_arguments_keep_the_models_words_clipped_and_nothing_nested():
    kept = call_log.sanitise_arguments(
        {
            "query": "  hankeseadus   muudatus " + "x" * 500,
            "limit": 10,
            "kinds": ["CLOSURE", {"deep": {"er": 1}}, "ENTRY"],
            "filters": [{"field": "sent", "op": "in", "value": ["2026", {"x": 1}]}],
            "nested": {"a": 1},
            "flag": True,
        }
    )
    assert kept["query"].startswith("hankeseadus muudatus x") and len(kept["query"]) == 300
    assert kept["limit"] == 10 and kept["flag"] is True
    # A flat object in a list is kept (a query_data filter, audit A-5); deeper is dropped.
    assert kept["kinds"] == ["CLOSURE", {}, "ENTRY"]
    assert kept["filters"] == [{"field": "sent", "op": "in", "value": ["2026"]}]
    assert "nested" not in kept
    assert call_log.sanitise_arguments("not a dict") == {}
    huge = {f"k{n}": "y" * 300 for n in range(30)}
    assert call_log.sanitise_arguments(huge) == {"_truncated": True}


@pytest.mark.parametrize(
    "payload",
    [
        {"tool": "Search", "outcome": "ok"},
        {"tool": "search_everything", "outcome": "weird"},
        {"tool": "search_everything", "outcome": "ok", "result_count": -1},
        {"tool": "search_everything", "outcome": "ok", "duration_ms": "fast"},
        {"tool": "search_everything", "outcome": "ok", "user_id": "someone-else"},
    ],
)
def test_a_record_that_is_not_one_is_refused(payload):
    with pytest.raises(call_log.InvalidRecord):
        call_log.parse(payload)


@pytest.fixture
def chain(monkeypatch):
    support.install_access(monkeypatch)
    user = factories.UserFactory()
    grant = support.active_grant(user)
    return {"user": user, "token": support.token_for(user, grant, scopes="juristid.read")}


@transactional
def test_the_gateway_records_a_call_as_the_tokens_user_even_with_the_read_scope(chain):
    body = {
        "tool": "search_everything",
        "outcome": "ok",
        "result_count": 0,
        "duration_ms": 42,
        "arguments": {"query": "hankeseadus"},
    }
    response = gw.call("POST", "/v1/record-call", body=body, token=chain["token"])

    assert response.status_code == 200 and response.json()["status"] == "recorded"
    row = McpToolCall.objects.get()
    assert row.user_id == chain["user"].pk
    assert (row.tool, row.outcome, row.result_count, row.duration_ms) == (
        "search_everything",
        "ok",
        0,
        42,
    )
    assert row.arguments == {"query": "hankeseadus"}


@transactional
def test_a_body_cannot_name_another_user_and_a_bad_token_records_nothing(chain):
    other = factories.UserFactory()
    gw.refused(
        gw.call(
            "POST",
            "/v1/record-call",
            body={"tool": "get_matter", "outcome": "ok", "user_id": str(other.pk)},
            token=chain["token"],
        ),
        400,
        "invalid_argument",
    )
    gw.refused(
        gw.call(
            "POST",
            "/v1/record-call",
            body={"tool": "get_matter", "outcome": "ok"},
            token="y" * 43,
        ),
        401,
        "unauthorized",
    )
    assert McpToolCall.objects.count() == 0


@transactional
def test_the_record_needs_the_gateway_key(chain):
    gw.refused(
        gw.call(
            "POST",
            "/v1/record-call",
            body={"tool": "get_matter", "outcome": "ok"},
            token=chain["token"],
            key=None,
        ),
        401,
        "unauthorized",
    )


@pytest.mark.django_db
def test_the_retention_deletes_only_what_is_older_than_ninety_days():
    new = McpToolCall.objects.create(tool="get_matter", outcome="ok")
    old = McpToolCall.objects.create(tool="get_matter", outcome="ok")
    McpToolCall.objects.filter(pk=old.pk).update(
        created_at=timezone.now() - dt.timedelta(days=call_log.RETENTION_DAYS + 1)
    )

    assert call_log.purge_expired() == 1
    assert list(McpToolCall.objects.values_list("pk", flat=True)) == [new.pk]


@pytest.mark.django_db
def test_the_page_lists_the_calls_and_what_found_nothing(client):
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    user = factories.UserFactory(display_name="Marko Näidis")
    McpToolCall.objects.create(
        tool="search_everything",
        user=user,
        outcome="ok",
        result_count=0,
        arguments={"query": "kliimaseadus"},
    )
    McpToolCall.objects.create(
        tool="get_department", user=user, outcome="ok", result_count=3, arguments={}
    )
    McpToolCall.objects.create(tool="get_matter", user=user, outcome="not_found", arguments={})

    page = client.get(reverse("haldus:mcp_calls"))

    assert page.status_code == 200
    html = page.content.decode()
    assert "kliimaseadus" in html and "Marko Näidis" in html
    assert "Mida ei leitud" in html and "get_department" in html
    only_empty = client.get(reverse("haldus:mcp_calls") + "?naita=tuhjad")
    assert "get_department" not in only_empty.content.decode().split("Saabunud kutsed")[1]


@pytest.mark.django_db
def test_the_page_is_not_for_an_ordinary_visitor(client):
    assert client.get(reverse("haldus:mcp_calls")).status_code in (302, 404)


@pytest.mark.django_db
def test_purge_command_deletes_only_the_expired(capsys):
    from django.core.management import call_command

    old = McpToolCall.objects.create(tool="a", outcome="ok", arguments={})
    McpToolCall.objects.filter(pk=old.pk).update(
        created_at=timezone.now() - dt.timedelta(days=call_log.RETENTION_DAYS + 1)
    )
    McpToolCall.objects.create(tool="b", outcome="ok", arguments={})
    call_command("purge_mcp_calls", "--dry-run")
    assert McpToolCall.objects.count() == 2
    call_command("purge_mcp_calls")
    assert list(McpToolCall.objects.values_list("tool", flat=True)) == ["b"]


@pytest.mark.django_db
def test_the_page_is_closed_to_the_shared_gate_persona_and_to_a_non_technical_admin(client):
    from tests.admin_session import choose, pass_gate

    persona = factories.UserFactory()
    pass_gate(client)
    choose(client, persona)
    assert client.get(reverse("haldus:mcp_calls")).status_code in (302, 403, 404)
    other = full_admin()[0]
    choose(client, other)
    assert client.get(reverse("haldus:mcp_calls")).status_code in (302, 403, 404)


@transactional
def test_an_anonymous_record_needs_the_key_and_names_no_user(chain):
    body = {"tool": "search", "outcome": "ok", "result_count": 3, "anonymous": True}
    response = gw.call("POST", "/v1/record-call", body=body, token=None)
    assert response.status_code == 200 and response.json()["status"] == "recorded"
    row = McpToolCall.objects.get()
    assert row.anonymous is True and row.user_id is None
    # a bearer on an anonymous record is ignored: the row still names nobody
    gw.call("POST", "/v1/record-call", body=body, token=chain["token"])
    assert McpToolCall.objects.filter(user__isnull=False).count() == 0
    gw.refused(
        gw.call("POST", "/v1/record-call", body=body, token=None, key=None), 401, "unauthorized"
    )
    gw.refused(
        gw.call("POST", "/v1/record-call", body={**body, "anonymous": "yes"}, token=None),
        400,
        "invalid_argument",
    )
    assert McpToolCall.objects.count() == 2


@pytest.mark.django_db
def test_the_page_names_anonymous_calls(client):
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    McpToolCall.objects.create(tool="search", anonymous=True, outcome="ok", arguments={})
    html = client.get(reverse("haldus:mcp_calls")).content.decode()
    assert "Anonüümne" in html


@pytest.mark.django_db
def test_an_empty_period_is_one_empty_state_not_six_panels(client):
    """Audit A-31: with no calls the page drew six panels, each with its own «… pole» line."""
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    html = client.get(reverse("haldus:mcp_calls")).content.decode()
    assert html.count('class="panel"') == 2  # the filters, and one empty state
    assert "Kutseid pole" in html
    for heading in ("Kokku", "Enim otsitu", "Tööriistade kaupa", "Saabunud kutsed"):
        assert f">{heading}</h2>" not in html
    filtered = client.get(reverse("haldus:mcp_calls") + "?naita=vead").content.decode()
    assert "ja filtritega ei tulnud" in filtered


@pytest.mark.django_db
def test_the_filters_sit_in_the_wrapping_filter_row(client):
    """Audit A-31: the three selects and the button in a non-wrapping row ran 88 px past
    a 390 px screen. They use the filter row AI kasutus uses, which wraps."""
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    McpToolCall.objects.create(tool="get_upcoming_commencements", outcome="ok", arguments={})
    html = client.get(reverse("haldus:mcp_calls")).content.decode()
    form = html.split('name="periood"')[0].rsplit("<form", 1)[1]
    assert 'class="filterbar"' in form
    assert ">Kokku</h2>" in html and "Kutseid pole" not in html


@pytest.mark.django_db
def test_callers_are_grouped_by_account_not_by_the_name_shown(client):
    """Audit A-23: two people with one display name, a renamed person, an anonymous call and a
    call whose account was deleted each stay their own row; the totals add up."""
    from app.haldus.mcp_calls_views import ANONYMOUS_CALLER, UNKNOWN_CALLER, _by_user

    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    first = factories.UserFactory(display_name="Mari Maasikas", upn="mari.1@example.test")
    second = factories.UserFactory(display_name="Mari Maasikas", upn="mari.2@example.test")
    renamed = factories.UserFactory(display_name="Jüri Vana", upn="juri@example.test")
    gone = factories.UserFactory(display_name="Lahkunu", upn="lahkunu@example.test")

    def calls(user, n, **extra):
        for _ in range(n):
            McpToolCall.objects.create(tool="search", user=user, outcome="ok", **extra)

    calls(first, 3)
    calls(second, 2)
    calls(renamed, 1)
    renamed.display_name = "Jüri Uus"
    renamed.save(update_fields=["display_name"])
    calls(renamed, 1)
    calls(gone, 1)
    gone.delete()
    calls(None, 1)  # a row recorded with no account
    calls(None, 4, anonymous=True)

    rows = dict(_by_user(McpToolCall.objects.all()))

    assert rows == {
        "Mari Maasikas (mari.1@example.test)": 3,
        "Mari Maasikas (mari.2@example.test)": 2,
        "Jüri Uus": 2,
        UNKNOWN_CALLER: 2,
        ANONYMOUS_CALLER: 4,
    }
    html = client.get(reverse("haldus:mcp_calls") + "?periood=all").content.decode()
    users = html.split('id="mcpcalls-users"')[1].split("</section>")[0]
    assert "mari.1@example.test" in users and "mari.2@example.test" in users
    assert users.count(UNKNOWN_CALLER) == 1 and users.count(ANONYMOUS_CALLER) == 1
