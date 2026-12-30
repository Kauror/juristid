"""A table copied from a read's result, and how its cells are shown (docs/adr/0260 §3).

Shared by «Küsi» and the statistics board, so these stay when «Küsi» is removed. What the
chat does with them is `tests/test_stats_chat*.py`.
"""

from __future__ import annotations

from app.reporting import read_table, table_present

TABLE = {
    "keys": ["year", "count"],
    "rows": [[2024, 12], [2025, 30], [2026, 7]],
    "headers": ["Aasta", "Teemasid"],
    "chart": "bar",
    "chart_x": "year",
    "chart_y": ["count"],
}
STEP = {
    "tool": "query_data",
    "outcome": "ok",
    "result": {"rows": [{"year": 2025, "n": {"sent": 30}}, {"year": 2026, "n": {"sent": 7}}]},
}
SPEC = {
    "call": 1,
    "path": "rows",
    "title": "Arvamused",
    "columns": [{"key": "year", "label": "Aasta"}, {"key": "n.sent", "label": "Saadetud"}],
    "chart": "bar",
    "chart_x": "year",
    "chart_y": ["n.sent"],
}


def test_the_rows_are_copied_from_where_the_pointer_says():
    table, why = read_table.build_table(SPEC, [STEP])
    assert why == "" and table is not None
    assert table.tool == "query_data" and table.headers == ["Aasta", "Saadetud"]
    assert table.rows == [[2025, 30], [2026, 7]]
    assert (table.chart, table.chart_x, table.chart_y) == ("bar", "year", ["n.sent"])


def test_a_pointer_that_does_not_resolve_gives_no_table():
    unknown_column = {**SPEC, "columns": [{"key": "missing", "label": "X"}]}
    failed = {**STEP, "outcome": "error"}
    for spec, step in (
        ({**SPEC, "call": 2}, STEP),
        ({**SPEC, "path": "elsewhere"}, STEP),
        ({**SPEC, "columns": []}, STEP),
        (unknown_column, STEP),
        (SPEC, failed),
    ):
        table, why = read_table.build_table(spec, [step])
        assert table is None and why


def test_cells_read_as_a_person_reads_them():
    table = {
        "keys": ["received_date:year", "share", "partial", "area", "sent"],
        "headers": ["Aasta", "Osakaal, %", "Aasta pooleli", "Valdkond", "Saadetud"],
        "rows": [
            ["2025-01-01", 54.27135678391960, False, "Maksud ja toll", "2025-03-05"],
            ["2026-01-01", 65.19823788546256, True, None, "2026-11-30"],
        ],
    }
    view = table_present.table_view(table, 1)
    assert [[c["text"] for c in row] for row in view["rows"]] == [
        ["2025", "54,3", "Ei", "Maksud ja toll", "5.3.2025"],
        ["2026", "65,2", "Jah", "Määramata", "30.11.2026"],
    ]
    assert [h["numeric"] for h in view["headers"]] == [False, True, False, False, False]
    assert table_present.number_text(12345) == "12\u00a0345"
    assert table_present.cell_text(None, table_present.NUMBER) == "—"
    assert table_present.cell_text("2026-03-01", table_present.MONTH) == "03.2026"


def test_dates_that_all_fall_on_the_first_of_a_month_keep_their_day():
    """Acts enter into force on 1 January: a list of such days read «2027»."""
    table = {
        "keys": ["effective_date", "next_date", "d:month", "items.0.d:year"],
        "headers": ["Jõustub", "Järgmine", "Kuu", "Aasta"],
        "rows": [
            ["2027-01-01", "2026-12-01", "2027-01-01", "2027-01-01"],
            ["2027-01-01", "2027-01-01", "2026-12-01", "2026-01-01"],
        ],
    }
    assert [[c["text"] for c in row] for row in table_present.table_view(table, 1)["rows"]] == [
        ["1.1.2027", "1.12.2026", "01.2027", "2027"],
        ["1.1.2027", "1.1.2027", "12.2026", "2026"],
    ]


def test_bars_are_drawn_only_from_numbers():
    kinds = table_present.kinds(TABLE)
    drawn = table_present.bars(TABLE, kinds)
    assert drawn is not None and drawn["time"] is False  # integer years read as numbers
    assert [i["share_css"] for i in drawn["items"]] == ["40.0", "100.0", "23.3"]
    assert table_present.bars({**TABLE, "chart": "none"}, kinds) is None
    assert table_present.bars({**TABLE, "rows": [[2024, "palju"], [2025, 3]]}, kinds) is None
    assert table_present.bars({**TABLE, "chart_y": ["missing"]}, kinds) is None
    many = [[year, 1] for year in range(1900, 1900 + table_present.MAX_BARS + 1)]
    assert table_present.bars({**TABLE, "rows": many}, kinds) is None
    years = {**TABLE, "keys": ["received_date:year", "count"], "chart_x": "received_date:year"}
    years = {**years, "rows": [["2024-01-01", 12], [None, 3]]}
    timed = table_present.bars(years, table_present.kinds(years))
    assert timed["time"] is True and timed["items"][1]["label"] == "Määramata"
    assert timed["items"][1]["unset"] is True


ORIGIN = "https://juristid.example.invalid"
TEEMA = f"{ORIGIN}/teemad/01a1a2d6-2370-778a-aee8-149bc728a2da/"
DOCS = f"{ORIGIN}/teemad/01a1a2d6-2370-778a-aee8-149bc728a2da/dokumendid/?roll=arvamus"
LETTER = f"{ORIGIN}/haldus/arvamuste-arhiiv/01a1ecce-52ff-7e39-853c-b8a28c85db4f/"


def test_an_address_of_this_application_becomes_a_named_local_link(settings):
    settings.JURISTID_PUBLIC_ORIGIN = ORIGIN
    assert table_present.link(TEEMA) == ("/teemad/01a1a2d6-2370-778a-aee8-149bc728a2da/", "teema")
    assert table_present.link(DOCS) == (
        "/teemad/01a1a2d6-2370-778a-aee8-149bc728a2da/dokumendid/?roll=arvamus",
        "dokumendid",
    )
    row = f"{ORIGIN}/teemad/01a1a2d6-2370-778a-aee8-149bc728a2da/dokumendid/?dokument=1#dokument-1"
    assert table_present.link(row) == (row.removeprefix(ORIGIN), "dokument")
    assert table_present.link(LETTER)[1] == "arhiivikiri"
    # Another site's address stays text; so does a path a browser reads as another host.
    assert table_present.link("https://www.riigiteataja.ee/akt/1") is None
    assert table_present.link(f"{ORIGIN}//evil.example/x") is None
    assert table_present.link(f"{ORIGIN}/\\evil.example/x") is None
    assert table_present.link("javascript:alert(1)") is None
    assert table_present.link("Teema 2026_169") is None
