"""The register's default order with Juristid's own «J-YYYY-NNN» references (r103, ADR 0241/0071).

ADR 0071 keeps the register's default order «newest reference first — the
department's own filing order». r102 (docs/adr/0241) put a native Teema's
reference into its own columns, so the default sort — ``-reference_year,
-reference_number``, PostgreSQL's NULLS FIRST when descending — read a native
Teema as one **without** a reference: every J-Teema landed at the top among the
records that have no reference at all (OneNote-only archive Teemad and other
reference-less rows), ordered only by the creation tie-break, and a
reference-less record sat above the newest numbered work.

The intended order, by ADR 0071's two rules («newest reference first»; «a missing
key is last in both directions»):

1. the reference year, newest first, whichever namespace carries it;
2. inside a year, Juristid's own J-numbers first (they are the filings made here
   while Lovable numbers the register), newest first; then Lovable's ``YYYY_N``,
   newest first;
3. records with no reference in either namespace last.

The owner may prefer J-numbers after ``YYYY_N`` inside a year; that alternative
is recorded in ``_worklogs/overnight-2026-11-29-30/decisions/r103-native.md``.
"""

from __future__ import annotations

from html import unescape
from typing import Any

import pytest
from django.test import Client
from django.urls import reverse

from app.matters.models import Matter
from app.matters.register_selection import DEFAULT_SORT, ordered
from tests import factories

pytestmark = pytest.mark.django_db


def _world(owner: Any) -> list[str]:
    """Titles in the order the register must show them (default sort)."""
    rows = [
        # (title, reference_year, reference_number, native_year, native_number)
        ("Viiteta arhiiviteema", None, None, None, None),
        ("Lovable 2026_241", 2026, 241, None, None),
        ("Natiivne J-2026-001", None, None, 2026, 1),
        ("Lovable 2026_242", 2026, 242, None, None),
        ("Natiivne J-2026-002", None, None, 2026, 2),
        ("Lovable 2025_300", 2025, 300, None, None),
        ("Natiivne J-2025-007", None, None, 2025, 7),
    ]
    for title, year, number, native_year, native_number in rows:
        factories.MatterFactory(
            title=title,
            owner=owner,
            reference_year=year,
            reference_number=number,
            native_reference_year=native_year,
            native_reference_number=native_number,
        )
    return [
        "Natiivne J-2026-002",
        "Natiivne J-2026-001",
        "Lovable 2026_242",
        "Lovable 2026_241",
        "Natiivne J-2025-007",
        "Lovable 2025_300",
        "Viiteta arhiiviteema",
    ]


def test_the_default_order_reads_both_namespaces_and_puts_the_reference_less_last():
    owner = factories.UserFactory()
    expected = _world(owner)
    rows = ordered(Matter.objects.visible_to(owner), DEFAULT_SORT, owner)
    assert list(rows.values_list("title", flat=True)) == expected


def test_the_register_page_opens_in_that_order():
    owner = factories.UserFactory()
    expected = _world(owner)
    client = Client()
    client.force_login(owner)
    page = unescape(client.get(reverse("matters:matter_list"), {"olek": "koik"}).content.decode())
    positions = [page.find(title) for title in expected]
    assert -1 not in positions, "every row is on the first page"
    assert positions == sorted(positions)


def test_a_bookmarked_reference_sort_means_the_same_order():
    owner = factories.UserFactory()
    expected = _world(owner)
    rows = ordered(Matter.objects.visible_to(owner), "reference", owner)
    assert list(rows.values_list("title", flat=True)) == expected


def test_the_full_workbook_year_sheet_lists_natives_in_their_number_order():
    """«Laadi Excel kõikide andmetega»: inside a year, ``YYYY_N`` ascending, then J-numbers."""
    from app.matters.register_export import _year_groups

    owner = factories.UserFactory()
    made = {}
    for title, number, native in [
        ("B natiivne J-2026-002", None, 2),
        ("A natiivne J-2026-010", None, 10),
        ("Lovable 2026_5", 5, None),
        ("C natiivne J-2026-001", None, 1),
    ]:
        made[title] = factories.MatterFactory(
            title=title,
            owner=owner,
            reference_year=2026 if number else None,
            reference_number=number,
            native_reference_year=2026 if native else None,
            native_reference_number=native,
            reporting_year=2026,
        ).pk
    years, _unknown = _year_groups(owner)
    by_pk = {pk: title for title, pk in made.items()}
    assert [by_pk[pk] for pk in years[2026]] == [
        "Lovable 2026_5",
        "C natiivne J-2026-001",
        "B natiivne J-2026-002",
        "A natiivne J-2026-010",
    ]
