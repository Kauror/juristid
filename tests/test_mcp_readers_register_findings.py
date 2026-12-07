"""Pending register findings inside `get_matter` (docs/adr/0243 §3).

«Is there anything new in the registers for 2026_225?» The answer is the Teema page's
«Registritest» tab (`watch.pending_for`), labelled as not-yet-fact, with the model's judgement
labelled as the model's, and nothing about a source's errors.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.utils import timezone

from app.mcp_server import readers
from app.register_watch.models import (
    FindingStatus,
    Relevance,
    WatchFinding,
    WatchSource,
    WatchTarget,
)
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def public_origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


@pytest.fixture
def marko():
    return factories.UserFactory(display_name="Marko Mets", upn="marko.mets@example.invalid")


def _target(matter, **kwargs):
    defaults = {"origin": "PHRASE", "label": "pakend"}
    defaults.update(kwargs)
    return WatchTarget.objects.get_or_create(
        matter=matter,
        source=defaults.pop("source", WatchSource.ADR_MKM),
        identifier=defaults.pop("identifier", "x"),
        defaults=defaults,
    )[0]


def _finding(matter, external_id, title="Kiri ministeeriumilt", **kwargs):
    return WatchFinding.objects.create(
        target=_target(matter), matter=matter, external_id=external_id, title=title, **kwargs
    )


def test_a_pending_finding_is_listed_as_not_yet_a_fact(marko):
    matter = factories.MatterFactory(owner=marko)
    _finding(
        matter,
        "adr:1",
        title="Pakendiseaduse eelnõu kooskõlastus",
        occurred_on=timezone.localdate(),
        url="https://adr.example.test/doc/1",
        detail="1-2/26-100, Majandusministeerium",
        relevance=Relevance.RELEVANT,
        ai_note="Eelnõu kooskõlastuse kiri.",
    )

    block = readers.matter_snapshot(marko, matter.display_reference)["register_findings"]

    assert block["pending_total"] == 1 and block["judged_unrelated_total"] == 0
    assert "NOT yet facts" in block["note"]
    [item] = block["items"]
    assert item["is_fact"] is False
    assert item["title"] == "Pakendiseaduse eelnõu kooskõlastus"
    assert item["register_url"] == "https://adr.example.test/doc/1"
    assert item["source"] == "Majandus- ja Kommunikatsiooniministeeriumi dokumendiregister"
    assert item["model_assessment"] == {
        "is_model_opinion": True,
        "relevance": "Puutub teemasse",
        "note": "Eelnõu kooskõlastuse kiri.",
    }
    assert item["date"]["date"] == timezone.localdate().isoformat()


def test_an_unjudged_finding_says_unjudged(marko):
    matter = factories.MatterFactory(owner=marko)
    _finding(matter, "adr:1")

    [item] = readers.matter_snapshot(marko, matter.display_reference)["register_findings"]["items"]

    assert item["model_assessment"]["relevance"] == "Hindamata"


def test_only_pending_findings_count(marko):
    matter = factories.MatterFactory(owner=marko)
    _finding(matter, "adr:1", status=FindingStatus.PENDING)
    for number, status in enumerate(
        (FindingStatus.ADDED, FindingStatus.LINKED, FindingStatus.DISMISSED, FindingStatus.BASELINE)
    ):
        _finding(matter, f"adr:x{number}", status=status)

    block = readers.matter_snapshot(marko, matter.display_reference)["register_findings"]

    assert block["pending_total"] == 1


def test_findings_the_model_judged_unrelated_are_counted_apart(marko):
    matter = factories.MatterFactory(owner=marko)
    _finding(matter, "adr:1", relevance=Relevance.UNRELATED, title="Seotud ainult sõnaga")
    _finding(matter, "adr:2", relevance=Relevance.UNSURE, title="Ebaselge")

    block = readers.matter_snapshot(marko, matter.display_reference)["register_findings"]

    assert block["pending_total"] == 1 and block["judged_unrelated_total"] == 1
    assert [item["title"] for item in block["items"]] == ["Ebaselge"]


def test_a_closed_matter_is_not_watched_and_lists_nothing(marko):
    from app.matters.closure_work import live_work_at_closure
    from app.matters.services import close_matter
    from app.workflow.enums import Disposition

    matter = factories.MatterFactory(owner=marko)
    _finding(matter, "adr:1")
    close_matter(
        matter=matter,
        disposition=Disposition.COMPLETED,
        actor=marko,
        follow_ups_confirmed=live_work_at_closure(matter).digest,
    )

    block = readers.matter_snapshot(marko, matter.display_reference)["register_findings"]

    assert block["watched"] is False and block["pending_total"] == 0 and block["items"] == []
    assert block["closed_note"] == "Closed matters are not watched."


def test_a_page_of_findings_is_cut_and_says_so(marko):
    matter = factories.MatterFactory(owner=marko)
    for number in range(readers.FINDINGS_SHOWN + 2):
        _finding(matter, f"adr:{number}", title=f"Kiri {number}")

    block = readers.matter_snapshot(marko, matter.display_reference)["register_findings"]

    assert block["pending_total"] == readers.FINDINGS_SHOWN + 2
    assert len(block["items"]) == readers.FINDINGS_SHOWN and block["truncated"] is True


def test_the_answer_names_when_each_source_was_read_and_never_its_error(marko):
    matter = factories.MatterFactory(owner=marko)
    read_at = timezone.now() - timedelta(hours=3)
    _target(matter, checked_at=read_at, last_error="HTTPSConnectionPool(host='intra.example.test')")

    answer = readers.matter_snapshot(marko, matter.display_reference)

    [watched] = answer["register_findings"]["watched_sources"]
    assert watched["last_read"] == timezone.localtime(read_at).date().isoformat()
    assert "intra.example.test" not in json.dumps(answer)
    assert "last_error" not in json.dumps(answer)


def test_a_matter_with_no_findings_says_so(marko):
    matter = factories.MatterFactory(owner=marko)

    block = readers.matter_snapshot(marko, matter.display_reference)["register_findings"]

    assert block["pending_total"] == 0 and block["items"] == [] and block["watched_sources"] == []


def test_findings_of_another_matter_are_not_shown(marko):
    mine = factories.MatterFactory(owner=marko)
    other = factories.MatterFactory(owner=marko)
    _finding(other, "adr:1", title="Teise teema kiri")

    assert (
        readers.matter_snapshot(marko, mine.display_reference)["register_findings"]["items"] == []
    )


def test_a_matter_the_reader_may_not_open_is_not_found(administrator):
    matter = factories.MatterFactory()
    _finding(matter, "adr:1")

    with pytest.raises(readers.NotFound):
        readers.matter_snapshot(administrator, matter.display_reference)


def test_fetch_of_the_matter_names_the_findings_as_not_facts(marko):
    matter = factories.MatterFactory(owner=marko)
    _finding(matter, "adr:1", title="Uus kiri registris")

    text = readers.fetch_source(marko, f"matter:{matter.pk}")["text"]

    assert "New in the registers, not yet added to the matter (NOT facts" in text
    assert "Uus kiri registris" in text


def test_a_restricted_matter_the_caller_does_not_take_part_in_shows_no_findings(
    marko, administrator
):
    """A break-glass operator reads NORMAL content only: a RESTRICTED Teema they are no part of
    is not found, and its findings are in no other answer either (docs/adr/0181, 0243 §3)."""
    from app.core.enums import Visibility
    from tests.break_glass import grant_to

    matter = factories.MatterFactory(owner=marko, visibility=Visibility.RESTRICTED)
    _finding(matter, "adr:1", title="Salajane leid")
    operator = grant_to(administrator)

    with pytest.raises(readers.NotFound):
        readers.matter_snapshot(operator, matter.display_reference)

    # The participant still sees it, so the refusal is the visibility rule and not the data.
    own = readers.matter_snapshot(marko, matter.display_reference)
    assert own["register_findings"]["pending_total"] == 1
