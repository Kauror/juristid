"""The nightly watch adds `Menetluse link`s on an exact tähis match (docs/adr/0244).

What this file holds the feature to: exact matches only, add-only, a lawyer's
removal respected, the cap, restricted and closed Teemad untouched, the label
and history saying it was automatic, a dry run that writes nothing, and the
switch being off by default. The sync keeps these rows as it keeps any other:
`test_lovable_operational_import.py` holds that.
"""

from __future__ import annotations

import io

import pytest
from django.core.management import call_command

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.enums import Visibility
from app.matters.closure_services import close_matter
from app.matters.enums import ProceduralLinkKind
from app.matters.models import MatterProceduralLink
from app.register_watch import auto_links, watch
from app.register_watch.models import (
    FindingStatus,
    Relevance,
    TargetOrigin,
    WatchFinding,
    WatchSource,
    WatchTarget,
)
from app.workflow.enums import Disposition
from tests import factories

pytestmark = pytest.mark.django_db

PAGE = "https://www.riigikogu.ee/tegevus/eelnoud/00000000-0000-0000-0000-000000000837/"
DOC = "https://adr.rik.ee/mkm/dok/837-se"


def _teema(**extra):
    return factories.MatterFactory(title="Hankeseaduse muutmise seaduse eelnõu 837 SE", **extra)


def _riigikogu(matter, url=PAGE):
    return WatchTarget.objects.create(
        matter=matter,
        source=WatchSource.RIIGIKOGU,
        identifier="00000000-0000-0000-0000-000000000837",
        label="837 SE",
        origin=TargetOrigin.TITLE,
        url=url,
    )


def _finding(matter, title="Eelnõu 837 SE kooskõlastamine", url=DOC, **extra):
    target, _ = WatchTarget.objects.get_or_create(
        matter=matter,
        source=WatchSource.ADR_RAM,
        identifier="837 SE",
        defaults={"origin": extra.pop("origin", TargetOrigin.TITLE), "label": "837 SE"},
    )
    return WatchFinding.objects.create(
        target=target, matter=matter, external_id=url[-20:], title=title, url=url, **extra
    )


def _urls(matter):
    return set(MatterProceduralLink.objects.filter(matter=matter).values_list("url", flat=True))


def test_the_riigikogu_page_and_an_exact_register_document_are_added():
    matter = _teema()
    _riigikogu(matter)
    _finding(matter)

    written = auto_links.apply(auto_links.proposals_for(matter))

    assert written == 2
    assert _urls(matter) == {PAGE, DOC}
    link = MatterProceduralLink.objects.get(matter=matter, url=PAGE)
    assert link.kind == ProceduralLinkKind.RIIGIKOGU
    assert link.label.endswith("· lisatud automaatselt")
    assert link.created_by is None
    event = ChangeEvent.objects.get(
        matter=matter, event_type=ChangeEventType.PROCEDURAL_LINK_RECORDED, payload__url=PAGE
    )
    assert event.payload["automatic"] is True


def test_a_second_run_adds_nothing():
    matter = _teema()
    _riigikogu(matter)
    auto_links.apply(auto_links.proposals_for(matter))
    assert auto_links.proposals_for(matter) == []


@pytest.mark.parametrize(
    "title",
    ["Hankeseaduse muutmise eelnõu", "Eelnõu 838 SE kooskõlastamine", "Eelnõu 837 OE"],
)
def test_a_document_that_does_not_carry_the_exact_tahis_is_not_added(title):
    matter = _teema()
    _finding(matter, title=title)
    assert auto_links.proposals_for(matter) == []


def test_a_phrase_match_or_a_persons_search_never_qualifies():
    matter = _teema()
    _finding(matter, origin=TargetOrigin.PHRASE)
    assert auto_links.proposals_for(matter) == []


def test_a_teema_whose_title_names_no_bill_gets_nothing():
    matter = factories.MatterFactory(title="Jäätmeseaduse muutmine")
    _finding(matter)
    assert auto_links.proposals_for(matter) == []


def test_dismissed_and_unrelated_findings_are_not_added():
    matter = _teema()
    _finding(matter, status=FindingStatus.DISMISSED)
    _finding(matter, url=DOC + "-2", relevance=Relevance.UNRELATED)
    assert auto_links.proposals_for(matter) == []


def test_an_address_outside_the_registers_is_not_added():
    matter = _teema()
    _finding(matter, url="https://example.com/837-se")
    _finding(matter, url="http://adr.rik.ee/837-se")
    assert auto_links.proposals_for(matter) == []


def test_an_existing_link_is_left_alone_and_a_removed_one_is_not_brought_back():
    matter = _teema()
    _riigikogu(matter)
    _finding(matter)
    mine = MatterProceduralLink.objects.create(
        matter=matter, kind=ProceduralLinkKind.OTHER, url=PAGE, label="minu oma"
    )
    gone = MatterProceduralLink.objects.create(
        matter=matter, kind=ProceduralLinkKind.OTHER, url=DOC, label="eemaldatud"
    )
    gone.removed_at = mine.created_at
    gone.save(update_fields=["removed_at"])

    assert auto_links.proposals_for(matter) == []
    mine.refresh_from_db()
    gone.refresh_from_db()
    assert mine.label == "minu oma"
    assert gone.removed_at is not None


def test_no_more_than_five_live_links_a_teema():
    matter = _teema()
    for i in range(4):
        MatterProceduralLink.objects.create(
            matter=matter, kind=ProceduralLinkKind.OTHER, url=f"https://valitsus.ee/{i}"
        )
    _riigikogu(matter)
    _finding(matter)
    assert len(auto_links.proposals_for(matter)) == 1


def test_restricted_test_and_closed_teemad_are_left_out():
    restricted = _teema(visibility=Visibility.RESTRICTED)
    closed = _teema()
    close_matter(matter=closed, disposition=Disposition.OTHER, actor=factories.UserFactory())
    for matter in (restricted, closed):
        _riigikogu(matter)
    assert auto_links.proposals() == []
    assert not any(m in watch.watched_matters() for m in (restricted, closed))


def test_the_command_is_a_dry_run_unless_told_otherwise():
    matter = _teema()
    _riigikogu(matter)
    out = io.StringIO()

    call_command("auto_link_registers", stdout=out)
    assert "Kuivjooks: 1 linki" in out.getvalue()
    assert _urls(matter) == set()

    call_command("auto_link_registers", "--apply", stdout=out)
    assert _urls(matter) == {PAGE}


def test_the_nightly_run_adds_links_only_when_switched_on(settings):
    matter = _teema()
    _riigikogu(matter)
    record = type("R", (), {"errors": []})()

    settings.REGISTER_AUTO_LINKS = False
    watch._add_links(record, matter)
    assert _urls(matter) == set()

    settings.REGISTER_AUTO_LINKS = True
    watch._add_links(record, matter)
    assert _urls(matter) == {PAGE}
    assert record.errors == []


def test_only_the_bills_own_page_is_offered_never_a_search_or_listing_address():
    matter = _teema()
    _riigikogu(matter, url="https://www.riigikogu.ee/tegevus/eelnoud/?q=837+SE")
    assert auto_links.proposals_for(matter) == []
