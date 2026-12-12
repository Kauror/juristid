# ruff: noqa: F811
"""`get_department`: Osakond's head-only sections (docs/adr/0250).

Held here: the answer is what the page's own builder made (same rows, same counts), the manager
sections are the head's alone and the builder never runs for anybody else, a window or kind that
cannot be read is refused instead of replaced by the default, and the answer is plain data.
"""

from __future__ import annotations

import json

import pytest

from app.matters import department as page_builder
from app.mcp_server import readers
from app.mcp_server.readers import InvalidArgument, NotFound
from tests.test_department_page import (  # noqa: F401
    NOW,
    clock,
    send_opinion,
    today,
    world,
)

pytestmark = pytest.mark.django_db


def test_the_team_table_is_the_pages_own(department_head, world, today):
    page = page_builder.build_department(department_head, is_head=True, today=today)

    team = readers.department(department_head, section="team")["team"]

    assert [row["name"] for row in team["rows"]] == [row.name for row in page.team]
    for row, source in zip(team["rows"], page.team, strict=True):
        assert list(row["values"].values()) == [cell.value for cell in source.cells]
    assert {row["kind"] for row in team["rows"]} >= {"person", "total"}
    assert "never" in readers.department(department_head)["note"]


def test_done_is_the_pages_digest(department_head, world):
    page = page_builder.build_department(department_head, is_head=True)
    digest = page.digest

    done = readers.department(department_head, section="done")["done"]

    assert done["summary"] == {
        "opinions_sent": digest.sent,
        "matters_closed": digest.closed,
        "work_victories": digest.victories,
        "entries": digest.entries,
    }
    assert done["rows_total"] == digest.total
    assert done["period"]["from"] == digest.period.start.isoformat()


def test_a_section_leaves_the_other_out(department_head, world):
    assert set(readers.department(department_head, section="team")) == {"note", "team"}
    assert set(readers.department(department_head, section="done")) == {"note", "done"}
    assert {"team", "done"} <= set(readers.department(department_head))


def test_the_window_and_the_kind_are_read_as_asked(department_head, world):
    week = readers.department(department_head, section="done", period="7d")["done"]
    year = readers.department(department_head, section="done", period="year")["done"]
    assert year["period"]["from"] <= week["period"]["from"]

    custom = readers.department(
        department_head, section="done", since="2026-01-01", until="2026-03-31"
    )["done"]
    assert (custom["period"]["from"], custom["period"]["to"]) == ("2026-01-01", "2026-03-31")

    opinions = readers.department(department_head, section="done", period="year", kind="opinions")
    narrowed = opinions["done"]
    assert narrowed["summary"] == year["summary"]  # the summary stays the whole window
    assert len({row["kind"] for row in narrowed["rows"]}) <= 1
    assert narrowed["rows_total"] <= year["rows_total"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"section": "everything"},
        {"period": "2w"},
        {"kind": "gossip"},
        {"since": "2026-01-01"},
        {"until": "2026-01-01"},
        {"since": "2026-02-01", "until": "2026-01-01"},
        {"since": "01.01.2026", "until": "02.01.2026"},
    ],
)
def test_what_cannot_be_read_is_refused_not_replaced(department_head, kwargs):
    with pytest.raises(InvalidArgument):
        readers.department(department_head, **kwargs)


def test_only_the_head_reads_it_and_the_builder_never_runs_for_anybody_else(
    department_head, specialist, reader, administrator, world, monkeypatch
):
    def built(*args, **kwargs):
        raise AssertionError("the page was built for a caller who may not see it")

    monkeypatch.setattr(page_builder, "build_department", built)
    for stranger in (None, administrator, reader, specialist):
        with pytest.raises(NotFound):
            readers.department(stranger)
        with pytest.raises(NotFound):
            readers.department(stranger, section="team")


def test_the_answer_is_plain_data(department_head, world):
    json.dumps(readers.department(department_head))
