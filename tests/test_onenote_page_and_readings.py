"""An old OneNote page after its files moved on, and the operator's reading of a capture.

Invented captures only.
"""

from __future__ import annotations

import io

import pytest
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from app.documents.models import Document
from app.documents.services import remove_document
from app.legacy_import import historical_views, onenote_diagnostics
from app.legacy_import import onenote_capture as oc
from app.legacy_import import onenote_coverage as cov
from app.legacy_import.onenote_coverage_models import HoldDecisionKind, HoldScope
from app.legacy_import.source_pages import CandidateClass, HistoricalMatchCandidate
from tests import factories
from tests.test_ls2_c_onenote_holds import (  # noqa: F401
    GUID,
    NEW_BYTES,
    T1,
    _decide,
    _item,
    _later,
    _link_of,
    build,
    f,
    people,
    world,
)

pytestmark = pytest.mark.django_db

REMOVED = "Dokument on teema dokumentide hulgast eemaldatud."
NOT_SHOWN = "Fail, mida selles kasutajavaates ei kuvata"


def test_a_file_taken_off_the_teema_reads_as_removed(client, world):  # noqa: F811
    document = Document.objects.get(matter=world["c"])
    link = world["c"].source_pages.get()
    reader = factories.UserFactory()
    client.force_login(reader)
    page = reverse("legacy_import:source_page", kwargs={"pk": link.pk})
    assert "kiri.pdf" in client.get(page).content.decode()

    remove_document(document=document, actor=reader)

    html = client.get(page).content.decode()
    assert REMOVED in html and NOT_SHOWN not in html and "kiri.pdf" not in html


def test_a_shared_page_says_it_in_its_table_of_files_too(client, world, people):  # noqa: F811
    shared = _item("shared:", people["reader"])
    _decide(shared, people, HoldDecisionKind.ASSOCIATE, link_id=_link_of(shared, world["a"]))
    remove_document(document=Document.objects.get(matter=world["a"]), actor=people["reader"])
    client.force_login(people["reader"])
    page = reverse("legacy_import:source_page", kwargs={"pk": world["a"].source_pages.get().pk})

    html = client.get(page).content.decode()

    assert "dossierreview" in html
    assert html.count(REMOVED) == 2 and "jagatud.pdf" not in html


def _reopen_with(world, capture_id, data):  # noqa: F811
    """A later capture's problems, read without importing it."""
    root = build(
        world["tmp"] / capture_id,
        capture_id,
        [
            {
                "tag": "001",
                "guid": GUID,
                "matters": [world["a"], world["b"]],
                "files": [f("{S1}", "jagatud.pdf", T1, data=data)],
            }
        ],
    )
    return oc.verify(oc.load_capture(root))["problems"]


def test_a_reading_a_person_accepted_is_what_juristid_holds(world, people):  # noqa: F811
    shared = _item("shared:", people["reader"])
    _decide(shared, people, HoldDecisionKind.ASSOCIATE, link_id=_link_of(shared, world["a"]))
    _later(world, "cap-2", NEW_BYTES)
    before = _reopen_with(world, "cap-3", NEW_BYTES)
    items, _hidden, _counts = cov.held_items(viewer=people["reader"])
    (on_a,) = [
        item
        for item in items
        if item.scope == HoldScope.HELD_REVISION and item.teemad[0].matter_id == str(world["a"].pk)
    ]
    _decide(cov.held_item(on_a.key, viewer=people["reader"]), people, "ACCEPT_REVISION")

    after = _reopen_with(world, "cap-4", NEW_BYTES)

    # What is left is the other Teema's, which accepted nothing.
    assert len(before) == 3 and len(after) == 1


def test_the_status_counts_open_holds_without_building_the_list(world, monkeypatch):  # noqa: F811
    held = cov.held_counts()

    def built(*args, **kwargs):
        raise AssertionError("every held item was built for a count")

    monkeypatch.setattr(cov, "_collect_items", built)
    shown = onenote_diagnostics.diagnostics()

    assert shown["held_open_by_category"] == held["open_by_category"]
    assert sum(shown["held_open_by_category"].values()) == held["open"] == 2


def test_the_check_says_how_many_other_differences_it_knows(world, monkeypatch):  # noqa: F811
    real = oc.verify

    def verify(*args, **kwargs):
        found = real(*args, **kwargs)
        return {**found, "problems": ["001/{S1}: filename differs"]}

    monkeypatch.setattr(oc, "verify", verify)
    out = io.StringIO()
    call_command("onenote_capture_import", "check", "--capture", str(world["root"]), stdout=out)
    assert "readback problems 1" in out.getvalue()


def test_a_decision_in_the_old_queue_locks_its_entry_and_page(
    client,
    world,  # noqa: F811
    monkeypatch,
):
    # The queue's own gate has its own tests; here an administrator who may read it.
    monkeypatch.setattr(historical_views, "may_read_business_content", lambda user: True)
    page = world["c"].source_pages.get().source_page
    candidate = HistoricalMatchCandidate.objects.create(
        candidate_class=CandidateClass.values[0], source_page=page, score=1
    )
    client.force_login(factories.AdministratorFactory())
    url = reverse("legacy_import:review_decide", kwargs={"pk": candidate.pk})
    with CaptureQueriesContext(connection) as queries:
        assert client.post(url, {"decision": "create"}).status_code == 302

    locked = [query["sql"] for query in queries if "FOR UPDATE" in query["sql"]]
    assert any("historicalmatchcandidate" in sql for sql in locked)
    assert any("legacysourcepage" in sql for sql in locked)
    candidate.refresh_from_db()
    assert candidate.resulting_matter is not None
