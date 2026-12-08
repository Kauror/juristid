"""`MCP_OPEN_READ` (docs/adr/0251): department-level reads for every connected reader, nothing else.

Off (the default) the page's own rules hold: the head's Osakond sections and department-wide
activity, the Monitooring candidates once the head opened them. On, every reader of business
content gets those reads. A caller who reads no business content gets nothing either way, and the
write tools never look at the switch.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.matters.services import add_entry
from app.mcp_server import access, readers
from app.mcp_server.readers import InvalidArgument, NotFound
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def public_origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


def _matter(owner, **extra):
    extra.setdefault("received_date", None)
    return factories.MatterFactory(owner=owner, **extra)


def test_the_switch_is_off_by_default(settings):
    assert settings.MCP_OPEN_READ is False
    assert access.open_read() is False


@pytest.mark.parametrize("who", ["specialist", "reader"])
def test_off_a_colleague_gets_none_of_the_head_reads(request, who, settings):
    settings.MCP_OPEN_READ = False
    user = request.getfixturevalue(who)

    with pytest.raises(NotFound):
        readers.department(user)
    with pytest.raises(InvalidArgument, match="head of department only"):
        readers.recent_activity(user, scope="department")
    with pytest.raises(NotFound):
        readers.draft_candidates(user)
    with pytest.raises(NotFound):
        readers.query_data(user, entity="draft_candidates")


@pytest.mark.parametrize("who", ["specialist", "reader"])
def test_on_a_colleague_reads_the_department_the_activity_and_the_candidates(
    request, who, settings, other_specialist
):
    settings.MCP_OPEN_READ = True
    user = request.getfixturevalue(who)
    add_entry(
        matter=_matter(other_specialist, title="Kolleegi"), body="<p>x</p>", author=other_specialist
    )

    department = readers.department(user)
    assert {"team", "done"} <= set(department)
    answer = readers.recent_activity(user, scope="department")
    assert [r["matter"]["title"] for r in answer["activities"]] == ["Kolleegi"]
    assert isinstance(readers.draft_candidates(user)["candidates"], list)
    assert readers.query_data(user, entity="draft_candidates")["matching_records"] == 0


def test_on_a_caller_who_reads_no_business_content_still_gets_nothing(administrator, settings):
    settings.MCP_OPEN_READ = True

    with pytest.raises(NotFound):
        readers.department(administrator)
    with pytest.raises(NotFound):
        readers.draft_candidates(administrator)
    assert access.may_read_candidates(administrator) is False


def test_the_actor_filter_names_one_colleague_and_ignores_case_and_accents(
    settings, department_head, specialist, other_specialist
):
    add_entry(matter=_matter(specialist, title="A"), body="<p>a</p>", author=specialist)
    add_entry(matter=_matter(other_specialist, title="B"), body="<p>b</p>", author=other_specialist)
    name = specialist.display_name

    answer = readers.recent_activity(department_head, scope="department", actor=name.upper())

    assert [r["matter"]["title"] for r in answer["activities"]] == ["A"]
    assert answer["filters"]["actor"] == name.upper()
    other = readers.recent_activity(department_head, scope="department", actor="zzzz-nobody")
    assert other["activities"] == [] and other["total"] == 0


@pytest.mark.parametrize("bad", ["", " ", "a", 7])
def test_a_bad_actor_is_refused(department_head, bad):
    with pytest.raises(InvalidArgument):
        readers.recent_activity(department_head, scope="department", actor=bad)


def test_the_write_tools_never_read_the_switch():
    root = Path(__file__).resolve().parent.parent / "app"
    for module in ("mcp_server/write_tools.py", "mcp_server/write_client.py"):
        assert "open_read" not in (root / module).read_text(encoding="utf-8")
    for path in (root / "mcp_writes").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "MCP_OPEN_READ" not in text and "access.open_read" not in text


def test_the_switch_changes_no_scope_and_grants_no_write_tool(settings):
    from app.mcp_server.auth import scopes_supported
    from app.mcp_server.server import tool_specs

    settings.MCP_WRITES_ENABLED = False
    settings.MCP_OPEN_READ = False
    off = (scopes_supported(), [spec.name for spec in tool_specs()])
    settings.MCP_OPEN_READ = True
    on = (scopes_supported(), [spec.name for spec in tool_specs()])

    assert on == off
    assert not any(name.startswith(("prepare_", "commit_")) for name in on[1])
