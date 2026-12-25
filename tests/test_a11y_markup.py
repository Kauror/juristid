"""Accessibility markup the r99 audit found missing, read without a browser (PK-05).

The browser half — reflow, contrast, keys, focus, live regions — is
`e2e/test_a11y_probe.py`. These are the parts a template or a property decides
on its own:

* A11Y-09 — an overdue day says «üle tähtaja» in its accessible name;
* A11Y-10 — Haldus → AI kasutus no longer fills the header search box;
* A11Y-11 — no role-less `<span aria-label>` stands in for text;
* UX-18 — the 404 page offers a way on, the 500 page something to quote.
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.template.loader import render_to_string
from django.test import override_settings
from django.urls import reverse

from app.matters import calendar as cal

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


# ---------------------------------------------------------------------------
# A11Y-09
# ---------------------------------------------------------------------------


def _event(*, overdue: bool, work: bool = True) -> Any:
    return cast(Any, SimpleNamespace(is_work=work, is_estimate=False, is_overdue=overdue))


def test_an_overdue_day_says_so_in_its_name():
    day = cal.Day(
        day=dt.date(2026, 11, 24),
        in_period=True,
        is_today=False,
        events=[_event(overdue=True), _event(overdue=False), _event(overdue=True)],
    )
    assert day.label == "24.11.2026: 3 tähtaega või tegevust, 2 üle tähtaja"


def test_a_day_with_nothing_late_reads_as_before():
    day = cal.Day(
        day=dt.date(2026, 11, 24),
        in_period=True,
        is_today=True,
        events=[_event(overdue=False), _event(overdue=False, work=False)],
    )
    assert day.label == "24.11.2026, täna: 1 tähtaeg või tegevus, 1 jõustumine"
    assert "üle tähtaja" not in day.label


# ---------------------------------------------------------------------------
# A11Y-11
# ---------------------------------------------------------------------------

#: A `<span>` opening tag that names itself with aria-label but has no role:
#: ARIA 1.2 prohibits naming role=generic, and screen readers drop the name.
_NAMED_GENERIC_SPAN = re.compile(r"<span\b(?![^>]*\brole=)[^>]*\baria-label=", re.DOTALL)


def test_no_template_names_a_generic_span_with_aria_label():
    offenders = [
        f"{path.relative_to(TEMPLATES)}:{text[: match.start()].count(chr(10)) + 1}"
        for path in sorted(TEMPLATES.rglob("*.html"))
        for text in [path.read_text(encoding="utf-8")]
        for match in _NAMED_GENERIC_SPAN.finditer(text)
    ]
    assert not offenders, (
        "a <span aria-label> without a role is not read by every screen reader; "
        "give the symbol role=img: " + ", ".join(offenders)
    )


def test_the_restricted_marker_and_the_unmeasured_cell_are_named_images():
    """`role="img"`: a name on a symbol every screen reader reads, and no new
    node — a `.visually-hidden` span inside a scrolling table escapes its clip."""
    row = (TEMPLATES / "matters/partials/work_item_row.html").read_text(encoding="utf-8")
    assert '<span role="img" aria-label="Piiratud teema">🔒</span>' in row
    matrix = (TEMPLATES / "reporting/_matrix_body.html").read_text(encoding="utf-8")
    assert '<span class="muted" role="img" aria-label="mõõtmata">—</span>' in matrix


# ---------------------------------------------------------------------------
# UX-18
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@override_settings(DEBUG=False)
def test_the_not_found_page_offers_search_and_the_main_pages(client, specialist):
    client.force_login(specialist)
    response = client.get("/teemad/olematu-leht/")
    assert response.status_code == 404
    body = response.content.decode()
    assert re.search(r'<form[^>]*action="/otsing/"[^>]*role="search"', body)
    assert 'name="q"' in body
    for href, label in (
        ("/minu-asjad/", "Minu asjad"),
        ("/teemad/", "Teemad"),
        ("/otsing/", "Otsing"),
    ):
        assert f'<a href="{href}">{label}</a>' in body
    # The ordinary top menu, whose emblem leads home (owner, 22.12.2026).
    assert 'class="topnav' in body
    assert 'href="/"' in body


def test_the_server_error_page_gives_a_time_to_quote():
    body = render_to_string("500.html")
    found = re.search(
        r"Vea aeg: <time>(\d{1,2})\.(\d{1,2})\.(\d{4}) \d{2}:\d{2}:\d{2}</time>", body
    )
    assert found, body
    assert "Traceback" not in body


# ---------------------------------------------------------------------------
# A11Y-10
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_ai_usage_filters_stay_out_of_the_header_search(client, settings):
    from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

    apply_admin_gate(settings)
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    page = client.get(
        reverse("haldus:ai_usage"),
        {"periood": "custom", "alates": "2020-01-01", "kuni": "2099-12-31"},
    )
    assert page.status_code == 200
    body = page.content.decode()
    header_search = re.search(r'<input class="searchfield__input"[^>]*>', body, re.DOTALL)
    assert header_search, "no header search on the page"
    assert 'value=""' in header_search.group(0), header_search.group(0)
    # The filters still travel where they belong: the CSV link and the pager.
    assert "?periood=custom&amp;alates=2020-01-01&amp;kuni=2099-12-31" in body
