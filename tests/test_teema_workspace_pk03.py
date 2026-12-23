"""The Teema workspace's search, dates and register paging (r103 PK-03).

Six audit findings of 29.11 (C:/CC/JURISTID-AUDIT-R99-2026-11-29), each pinned
by the business outcome a reader sees:

* **FUNB-08** — the Dokumendid tab finds «Märkused» when somebody types
  «markused», as global search, Arvamused and Ajaloolised kirjad already do.
* **FUNA-10** — a date box and a URL filter accept and refuse the same strings:
  one reader (`app.core.dates.read_flexible_date`) behind both.
* **FUNB-11** — an impossible date in a register filter is named as not a date,
  rather than reading as «no Teemad match».
* **INV-08** — every Monitooring tab, Riigikogu included, is a header-search
  destination, gated as its tab is.
* **PERF-05** — «kõik» says when it shows the first 2000 of N and points at the
  download that holds them all.
* **PERF-08** — «Muuda teemat» does not walk the deletion plan to draw its
  danger zone; the department head's GET stays at a page-like statement count.
"""

from __future__ import annotations

import datetime as dt
import unicodedata

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from app.core.dates import read_flexible_date
from app.core.widgets import EstonianDateField
from app.matters import matter_edit_views, register_views
from app.matters.entry_services import add_entry
from tests import factories

# ---------------------------------------------------------------------------
# FUNB-08 — the Dokumendid tab folds Estonian letters
# ---------------------------------------------------------------------------

TITLE = "Märkused õiguskantslerile"
FILENAME = "Märkused_Õiguskantsler.pdf"


@pytest.mark.django_db
@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("typed", ["markused", "oiguskantsler", "Märkused", "ÕIGUSKANTSLER"])
def test_the_documents_tab_finds_a_file_typed_without_estonian_letters(
    client, specialist, normal_matter, evidence_root, form, typed
):
    from tests.test_file_intake_robustness import _store_verbatim

    document = _store_verbatim(normal_matter, unicodedata.normalize(form, FILENAME), specialist)
    _store_verbatim(normal_matter, "Muu fail.pdf", specialist)
    client.force_login(specialist)

    page = client.get(
        reverse("matters:matter_documents", kwargs={"pk": normal_matter.pk}), {"otsi": typed}
    )

    assert page.status_code == 200
    assert [row.pk for row in page.context["evidence_documents"]] == [document.pk]


@pytest.mark.django_db
def test_a_folded_term_still_finds_nothing_that_does_not_contain_it(
    client, specialist, normal_matter, evidence_root
):
    from tests.test_file_intake_robustness import _store_verbatim

    _store_verbatim(normal_matter, FILENAME, specialist)
    client.force_login(specialist)

    page = client.get(
        reverse("matters:matter_documents", kwargs={"pk": normal_matter.pk}), {"otsi": "eelnou"}
    )

    assert list(page.context["evidence_documents"]) == []


# ---------------------------------------------------------------------------
# FUNA-10 — one date reader for forms and URLs
# ---------------------------------------------------------------------------

#: Every way a date may be typed or linked, and what both readers make of it.
#: ``None`` is a refusal.
DATE_TABLE = [
    ("7.9.2026", dt.date(2026, 9, 7)),
    ("07.09.2026", dt.date(2026, 9, 7)),
    ("  7.9.2026 ", dt.date(2026, 9, 7)),
    ("7.9.26", dt.date(2026, 9, 7)),
    ("1.1.99", dt.date(2099, 1, 1)),
    ("2026-12-24", dt.date(2026, 12, 24)),
    ("2026-9-7", dt.date(2026, 9, 7)),
    ("31.02.2026", None),
    ("2026-02-30", None),
    ("9/7/2026", None),
    ("7.9.926", None),
    ("20260907", None),
    ("2026-W36-1", None),
    ("7.9.2026x", None),
]


@pytest.mark.parametrize(("typed", "expected"), DATE_TABLE)
def test_a_date_box_and_a_url_filter_read_every_string_alike(typed, expected) -> None:
    reading = read_flexible_date(typed)
    assert reading.value == expected
    assert reading.invalid is (expected is None)

    field = EstonianDateField()
    if expected is None:
        with pytest.raises(ValidationError) as refused:
            field.to_python(typed)
        assert refused.value.code == "invalid"
    else:
        assert field.to_python(typed) == expected


def test_an_empty_date_box_is_no_date_for_both_readers() -> None:
    assert read_flexible_date("  ").empty
    assert EstonianDateField(required=False).clean("") is None


def test_a_far_future_date_is_pointed_out_as_an_old_one_is() -> None:
    """«1.1.99» is 2099 by the one century rule (QA26-DUP-06); the box says it is far off.

    A warning, never a refusal — the input-time check that already names an
    implausibly old date now names an implausibly distant one, by the same
    rolling 25 years (static/js/app.js `checkDateAge`).
    """
    from django.conf import settings

    source = (settings.BASE_DIR / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert 'var IMPLAUSIBLE_FUTURE_HINT = "Kuupäev on ebatavaliselt kaugel tulevikus.' in source
    assert "ceiling.setFullYear(ceiling.getFullYear() + IMPLAUSIBLE_YEARS_AGO);" in source


# ---------------------------------------------------------------------------
# FUNB-11 — an impossible filter date is named
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    "parameter", ["saabus_alates", "tahtaeg_kuni", "saadetud_alates", "viimane_kuni"]
)
def test_an_impossible_filter_date_is_named_rather_than_read_as_no_matches(
    signed_in, specialist, parameter
):
    factories.MatterFactory(owner=specialist)

    response = signed_in.get(reverse("matters:matter_list"), {parameter: "31.02.2026"})

    body = response.content.decode()
    assert response.status_code == 200
    assert list(response.context["page"].object_list) == []
    assert "„31.02.2026” — Sellist kuupäeva ei ole: veebruaris on 28 päeva." in body
    assert "Selle filtriga teemasid ei leitud" not in body


@pytest.mark.django_db
def test_a_readable_filter_date_carries_no_date_error(signed_in, specialist):
    factories.MatterFactory(owner=specialist)

    response = signed_in.get(reverse("matters:matter_list"), {"saabus_alates": "1.1.2000"})

    assert "ei ole kuupäev" not in response.content.decode()
    assert not response.context["filters"].get("kuupaev_viga")


@pytest.mark.django_db
def test_an_inverted_range_says_so_in_the_results_too(signed_in, specialist):
    factories.MatterFactory(owner=specialist)

    response = signed_in.get(
        reverse("matters:matter_list"),
        {"saabus_alates": "1.2.2026", "saabus_kuni": "1.1.2026"},
    )

    body = response.content.decode()
    assert "Selle filtriga teemasid ei leitud" not in body
    assert body.count("Vahemiku algus on hilisem kui lõpp.") == 2


# ---------------------------------------------------------------------------
# INV-08 — the Riigikogu tab is a search destination
# ---------------------------------------------------------------------------


def test_every_monitooring_tab_is_a_search_destination_with_the_tabs_gate() -> None:
    from app.register_watch.candidate_views import SECTIONS
    from app.search import destinations

    by_url = {entry.url_name: entry for entry in destinations.DESTINATIONS}
    for _key, label, url_name in SECTIONS:
        assert url_name in by_url, f"Monitooring tab «{label}» is not a search destination"
        entry = by_url[url_name]
        assert entry.title == label
        assert entry.visible is destinations._monitooring
        assert entry.context == "Monitooring"


@pytest.mark.django_db
def test_searching_riigikogu_offers_the_tab_to_who_may_see_monitooring(department_head, reader):
    from app.register_watch import candidate_notices
    from app.search import destinations

    url = reverse("register_watch:riigikogu")
    for user in (department_head, reader):
        request = RequestFactory().get("/")
        request.user = user
        offered = [row["url"] for row in destinations.find(request, "riigikogu")]
        assert (url in offered) is bool(candidate_notices.may_see(user)), user


# ---------------------------------------------------------------------------
# PERF-05 — «kõik» says when it is not all
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_koik_states_the_bound_and_points_at_the_download(signed_in, specialist, monkeypatch):
    monkeypatch.setattr(register_views, "PAGE_SIZE_ALL_BOUND", 3)
    for number in range(5):
        factories.MatterFactory(owner=specialist, title=f"Teema {number}")

    response = signed_in.get(reverse("matters:matter_list"), {"olek": "koik", "kaupa": "koik"})

    body = response.content.decode()
    assert len(response.context["page"].object_list) == 3
    assert "Näidatakse esimesed 3 / 5." in body
    assert reverse("matters:export_table") in body.split("Näidatakse esimesed 3 / 5.")[1][:400]


@pytest.mark.django_db
def test_koik_under_the_bound_says_nothing_extra(signed_in, specialist, monkeypatch):
    monkeypatch.setattr(register_views, "PAGE_SIZE_ALL_BOUND", 3)
    for number in range(3):
        factories.MatterFactory(owner=specialist, title=f"Teema {number}")

    body = signed_in.get(
        reverse("matters:matter_list"), {"olek": "koik", "kaupa": "koik"}
    ).content.decode()

    assert "Näidatakse esimesed" not in body


@pytest.mark.django_db
def test_a_numbered_page_size_never_carries_the_bound_sentence(signed_in, specialist, monkeypatch):
    monkeypatch.setattr(register_views, "PAGE_SIZE_ALL_BOUND", 3)
    for number in range(5):
        factories.MatterFactory(owner=specialist, title=f"Teema {number}")

    body = signed_in.get(
        reverse("matters:matter_list"), {"olek": "koik", "kaupa": "12"}
    ).content.decode()

    assert "Näidatakse esimesed" not in body


# ---------------------------------------------------------------------------
# PERF-08 — «Muuda teemat» does not walk the deletion plan
# ---------------------------------------------------------------------------

#: The department head's edit GET, measured at 122–133 statements in the audit
#: (most of it the deletion plan); the acceptance criterion is ≤ 60.
EDIT_GET_BUDGET = 60


@pytest.fixture
def head_client(client, department_head):
    client.force_login(department_head)
    return client


@pytest.fixture
def busy_matter(specialist):
    matter = factories.MatterFactory(owner=specialist)
    for number in range(4):
        add_entry(matter=matter, body=f"<p>Märge {number}</p>", author=specialist)
    return matter


def _counting_plans(monkeypatch) -> list:
    calls: list = []
    real = matter_edit_views.plan_matter_deletion

    def counting(matter, **kwargs):
        calls.append(matter.pk)
        return real(matter, **kwargs)

    monkeypatch.setattr("app.matters.matter_edit_views.plan_matter_deletion", counting)
    # The page's own views and its contexts must not name the plan at all;
    # `raising=False` because today they do not.
    for module in ("app.matters.views", "app.matters.matter_page_support"):
        monkeypatch.setattr(f"{module}.plan_matter_deletion", counting, raising=False)
    return calls


@pytest.mark.django_db
def test_the_heads_edit_page_never_walks_the_deletion_plan(head_client, busy_matter, monkeypatch):
    calls = _counting_plans(monkeypatch)

    with CaptureQueriesContext(connection) as captured:
        response = head_client.get(reverse("matters:matter_edit", kwargs={"pk": busy_matter.pk}))

    assert response.status_code == 200
    assert calls == [], "the edit GET walked the deletion plan"
    assert len(captured.captured_queries) <= EDIT_GET_BUDGET, len(captured.captured_queries)
    # A deletable Teema still offers the route, which walks the plan itself.
    assert reverse("matters:matter_delete", kwargs={"pk": busy_matter.pk}) in (
        response.content.decode()
    )


@pytest.mark.django_db
def test_a_blocked_teemas_reasons_load_when_kustutamine_is_opened(
    head_client, specialist, monkeypatch
):
    from app.documents.models import Document

    matter = factories.MatterFactory(owner=specialist)
    held = factories.DocumentFactory(matter=matter)
    Document.objects.filter(pk=held.pk).update(legal_hold=True)
    calls = _counting_plans(monkeypatch)

    edit = head_client.get(reverse("matters:matter_edit", kwargs={"pk": matter.pk}))
    reasons_url = reverse("matters:matter_deletion_reasons", kwargs={"pk": matter.pk})

    page = edit.content.decode()
    assert calls == []
    assert reasons_url in page
    assert reverse("matters:matter_delete", kwargs={"pk": matter.pk}) not in page

    reasons = head_client.get(reasons_url, headers={"HX-Request": "true"})
    assert reasons.status_code == 200
    assert calls == [matter.pk]
    assert "säilitamiskohustus" in reasons.content.decode()


@pytest.mark.django_db
def test_the_reasons_are_the_holders_only(client, specialist, normal_matter):
    client.force_login(specialist)

    response = client.get(
        reverse("matters:matter_deletion_reasons", kwargs={"pk": normal_matter.pk})
    )

    assert response.status_code == 403


# ---------------------------------------------------------------------------
# UX-12 (Saabunud remainder) — the figure and the list count one population
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_saabunud_figure_and_its_list_count_the_same_unowned_teemad(signed_in):
    from app.matters.enums import RecordMode

    full = factories.MatterFactory(owner=None, title="Uus vastutajata teema")
    factories.MatterFactory(owner=None, record_mode=RecordMode.ARCHIVE, title="Arhiivirida")

    response = signed_in.get(reverse("matters:inbox"))

    figure = next(f for f in response.context["seis"] if f.key == "unassigned")
    assert figure.value == 1
    assert response.context["unassigned_total"] == figure.value
    assert [matter.pk for matter in response.context["unassigned"]] == [full.pk]
