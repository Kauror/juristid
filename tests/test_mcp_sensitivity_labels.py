"""Restricted content reaches the Koda ChatGPT workspace labelled (audit A-27, owner 10.12.2026).

The owner decided that `Piiratud` content stays readable through the connector. What changes is
that the connector says so: every record an answer names carries its *effective* sensitivity,
and the label survives the tool's final projection (the bare ``{id, title, url}`` of `search`,
the ``metadata`` of `fetch`).

Held here:

* a NORMAL Teema holding a restricted note says ``holds_restricted_records``; the note itself is
  RESTRICTED and its title is marked; a restricted Teema is RESTRICTED all the way down;
* labels reach the wire through the server's projection for `search`, `fetch`, `get_matter`,
  `list_matters` and `search_records`;
* labelling adds fields and a title mark only: the same records, in the same order, before and
  after;
* labelling reads one statement per record family, not one per row;
* a reader without a labeller (the transport's test fakes) is answered unlabelled.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.core.enums import Visibility
from app.matters.services import add_entry
from app.mcp_server import readers, sensitivity, server
from tests import factories

pytestmark = pytest.mark.django_db

WORD = "kvantlaevandus"


@pytest.fixture(autouse=True)
def public_origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


@pytest.fixture
def world(specialist):
    normal = factories.MatterFactory(
        owner=specialist, title=f"Tavaline {WORD} teema", received_date=None
    )
    plain = add_entry(matter=normal, body=f"<p>Avalik {WORD} märge</p>", author=specialist)
    secret = add_entry(
        matter=normal,
        body=f"<p>Tundlik {WORD} märge</p>",
        author=specialist,
        visibility_override=Visibility.RESTRICTED,
    )
    restricted = factories.MatterFactory(
        owner=specialist,
        title=f"Piiratud {WORD} teema",
        received_date=None,
        visibility=Visibility.RESTRICTED,
    )
    inside = add_entry(matter=restricted, body=f"<p>Sees {WORD} märge</p>", author=specialist)
    untouched = factories.MatterFactory(owner=specialist, title="Muu teema", received_date=None)
    return {
        "user": specialist,
        "normal": normal,
        "plain": plain,
        "secret": secret,
        "restricted": restricted,
        "inside": inside,
        "untouched": untouched,
    }


def _wire(name: str, user: Any, arguments: dict[str, Any], *, labelled: bool = True) -> Any:
    """What the tool puts on the wire: the reader, the labeller, then the tool's projection."""
    spec = next(spec for spec in server.tool_specs() if spec.name == name)
    answer = (
        server.read_labelled(spec, readers, user, arguments)
        if labelled
        else spec.read(readers, user, arguments)
    )
    return spec.project(server._jsonable(dict(answer)))


def _sid(prefix: str, record: Any) -> str:
    from app.mcp_server import ids

    return ids.format_source_id(prefix, record.pk)


def test_each_record_is_labelled_by_its_own_effective_sensitivity(world):
    values = sensitivity.of_sources(
        [
            _sid("matter", world["normal"]),
            _sid("entry", world["plain"]),
            _sid("entry", world["secret"]),
            _sid("matter", world["restricted"]),
            _sid("entry", world["inside"]),
        ]
    )

    assert values == {
        _sid("matter", world["normal"]): "NORMAL",
        _sid("entry", world["plain"]): "NORMAL",
        _sid("entry", world["secret"]): "RESTRICTED",
        _sid("matter", world["restricted"]): "RESTRICTED",
        _sid("entry", world["inside"]): "RESTRICTED",
    }
    holding = sensitivity.matters_holding_restricted([world["normal"].pk, world["untouched"].pk])
    assert holding == {world["normal"].pk}


def test_search_keeps_the_mark_in_its_bare_title(world):
    plain = _wire("search", world["user"], {"query": WORD}, labelled=False)
    marked = _wire("search", world["user"], {"query": WORD})

    assert [row["id"] for row in marked["results"]] == [row["id"] for row in plain["results"]]
    assert all(set(row) == {"id", "title", "url"} for row in marked["results"])
    titles = {row["id"]: row["title"] for row in marked["results"]}
    assert titles[_sid("entry", world["secret"])].startswith("[Piiratud] ")
    assert titles[_sid("entry", world["inside"])].startswith("[Piiratud] ")
    assert not titles[_sid("entry", world["plain"])].startswith("[Piiratud]")


def test_fetch_carries_the_label_in_its_metadata(world):
    secret = _wire("fetch", world["user"], {"id": _sid("entry", world["secret"])})
    assert secret["metadata"]["sensitivity"] == "RESTRICTED"
    assert secret["metadata"]["sensitivity_label"] == "Piiratud"
    assert secret["title"].startswith("[Piiratud] ")

    plain = _wire("fetch", world["user"], {"id": _sid("entry", world["plain"])})
    assert plain["metadata"]["sensitivity"] == "NORMAL"
    assert not plain["title"].startswith("[Piiratud]")

    holder = _wire("fetch", world["user"], {"id": _sid("matter", world["normal"])})
    assert holder["metadata"]["sensitivity"] == "NORMAL"
    assert holder["metadata"]["holds_restricted_records"] is True


def test_get_matter_and_list_matters_say_what_a_teema_holds(world):
    snapshot = _wire("get_matter", world["user"], {"matter": str(world["normal"].pk)})
    assert snapshot["sensitivity"] == "NORMAL"
    assert snapshot["holds_restricted_records"] is True
    assert "Piiratud" in snapshot["sensitivity_note"]

    listed = _wire("list_matters", world["user"], {})
    rows = {row["id"]: row for row in listed["matters"]}
    assert rows[_sid("matter", world["restricted"])]["sensitivity"] == "RESTRICTED"
    assert rows[_sid("matter", world["restricted"])]["title"].startswith("[Piiratud] ")
    assert rows[_sid("matter", world["normal"])]["holds_restricted_records"] is True
    assert rows[_sid("matter", world["untouched"])]["holds_restricted_records"] is False
    assert rows[_sid("matter", world["untouched"])]["sensitivity"] == "NORMAL"


def test_labels_change_no_record_and_no_order(world):
    for name, arguments, key in (
        ("search_records", {"query": WORD}, "results"),
        ("list_matters", {}, "matters"),
    ):
        plain = _wire(name, world["user"], arguments, labelled=False)
        marked = _wire(name, world["user"], arguments)
        assert [row["id"] for row in marked[key]] == [row["id"] for row in plain[key]]
        assert marked.get("total") == plain.get("total")
        for before, after in zip(plain[key], marked[key], strict=True):
            added = set(after) - set(before)
            assert added <= {"sensitivity", "sensitivity_label", "holds_restricted_records"}
            for field, value in before.items():
                if field not in ("title", "matter"):
                    assert after[field] == value, (name, field)


def test_labelling_reads_per_family_not_per_row(world, django_assert_max_num_queries):
    user, matter = world["user"], world["normal"]
    for n in range(8):
        add_entry(
            matter=matter,
            body=f"<p>Veel {n}</p>",
            author=user,
            visibility_override=Visibility.RESTRICTED if n % 2 else "",
        )
    answer = readers.matter_activity(user, str(matter.pk))

    # One statement for the entries, one for the Matter, one per child family for
    # `holds_restricted_records` (ten), however many rows the answer holds.
    with django_assert_max_num_queries(14):
        sensitivity.label_answer(answer)


def test_a_reader_without_a_labeller_is_answered_as_it_is(world):
    class Bare:
        @staticmethod
        def matter_snapshot(user: Any, matter: str) -> dict[str, Any]:
            return {"id": f"matter:{world['restricted'].pk}", "title": "x"}

    spec = next(spec for spec in server.tool_specs() if spec.name == "get_matter")
    answer = server.read_labelled(spec, Bare, world["user"], {"matter": "x"})

    assert answer == {"id": f"matter:{world['restricted'].pk}", "title": "x"}
