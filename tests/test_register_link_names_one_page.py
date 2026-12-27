"""Which OneNote page a register link names (`onenote_capture.register_page_guids`).

A link names a page only where it names one. On the register's Doc.aspx links the
first braced GUID is `sourcedoc`, the notebook; on OneNote.aspx links `id` is a
notebook path. Neither is a page (docs/adr/0204, D5).
"""

from __future__ import annotations

import pytest

from app.legacy_import.onenote_capture import register_page_guids

NOTEBOOK = "11111111-2222-3333-4444-555555555555"
SECTION = "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE"


def _doc_link(page: str, title: str = "Näide") -> str:
    target = f"target(Osakond.one%7C{SECTION}%2F{title}%7C{page}%2F)"
    return f"https://tenant.example/sites/x/_layouts/Doc.aspx?sourcedoc={{{NOTEBOOK}}}&wd={target}"


@pytest.mark.parametrize(
    "link",
    [
        _doc_link("99999999-0000-0000-0000-000000000001"),
        _doc_link("99999999-0000-0000-0000-000000000002", "Teine"),
        f"https://tenant.example/sites/x/_layouts/Doc.aspx?sourcedoc={{{NOTEBOOK}}}",
        "https://tenant.example/sites/x/_layouts/15/OneNote.aspx"
        "?id=%2Fsites%2Fx%2FSiteAssets%2FOsakond%20Notebook&wd=target%28Osakond.one%7C"
        f"{SECTION}%2FN%C3%A4ide%7C99999999-0000-0000-0000-000000000003%2F%29",
        # A section-only target names no page, and its section GUID is not one.
        f"https://tenant.example/sites/x/_layouts/Doc.aspx?sourcedoc={{{NOTEBOOK}}}"
        f"&wd=target(Osakond.one%7C{SECTION}%2F)&wdsectionfileid={{{NOTEBOOK}}}",
    ],
)
def test_a_notebook_id_is_never_taken_for_a_page_id(link: str) -> None:
    pages = register_page_guids(link)
    assert NOTEBOOK.upper() not in pages and SECTION.upper() not in pages
    assert "Osakond Notebook" not in " ".join(pages)
    assert len(pages) <= 1


def test_links_sharing_one_notebook_keep_distinct_page_ids() -> None:
    pages = {f"99999999-0000-0000-0000-00000000000{n}" for n in range(1, 6)}
    found = {next(iter(register_page_guids(_doc_link(p)))) for p in pages}
    assert found == {p.upper() for p in pages}


def test_a_page_title_with_separators_and_a_client_half_name_one_page() -> None:
    page = "99999999-0000-0000-0000-00000000000A"
    web = _doc_link(page.lower(), "A%7CB%2FC")  # a title holding | and /
    client = (
        "onenote:https://tenant.example/sites/x/Osakond/Osakond.one"
        f"#A&section-id={{{SECTION}}}&page-id={{{page}}}&end"
    )
    assert register_page_guids(f"{web} {client}") == {page}
    other = client.replace(page, "99999999-0000-0000-0000-00000000000B")
    assert len(register_page_guids(f"{web} {other}")) == 2  # disagreeing halves: refused
    # Text after the target's closing parenthesis does not hide the page.
    trailing = _doc_link(page).replace("%2F)", "%2F)%20Osakond%20Notebook")
    assert register_page_guids(trailing) == {page}
