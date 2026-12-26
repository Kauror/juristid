"""A Teema the register left behind: what its record says, and what it refuses to claim.

The cutover that retired the pre-2026 rows in bulk ran in 2026 and its code is
gone; the rows it wrote are read every day, and `mark_historical_archive_inactive`
is what gave each of them its shape. The delicate part is what that shape
declines to assert. A 2014 register row genuinely has no closure
date and no closure reason anywhere in the sources, so the tests that matter
most here are the negative ones — no disposition, no timestamp, no closing
person, no `MATTER_CLOSED` event — because every one of those would be a
plausible-looking fabrication that nobody could later distinguish from a fact.

All data is synthetic. No real register row, title or name appears.
"""

from __future__ import annotations

import pytest

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.legacy_import.parser import SOURCE_SYSTEM
from app.matters.closure_services import close_matter
from app.matters.enums import MatterOrigin, RecordMode
from app.matters.models import Matter
from app.matters.register_services import (
    mark_historical_archive_inactive,
    reactivate_historical_matter,
)
from app.matters.timeline import TIMELINE_EVENT_TYPES
from app.search.models import SearchDocument
from app.workflow.enums import Disposition
from tests import factories
from tests.refusals import refused

pytestmark = pytest.mark.django_db


def register_matter(year: int, **extra):
    """An imported register Matter as the conservative import leaves it."""
    extra.setdefault("record_mode", RecordMode.ARCHIVE)
    extra.setdefault("origin", MatterOrigin.LEGACY_IMPORT)
    extra.setdefault("owner", None)
    extra.setdefault("reporting_year", year)
    matter = factories.MatterFactory(reference_year=year, **extra)
    factories.MatterSourceReferenceFactory(
        matter=matter,
        source_system=SOURCE_SYSTEM,
        source_sheet=str(year),
        source_era=str(year) if year >= 2025 else "2011-2017",
        source_row_raw={},
    )
    return matter


def retire(matter: Matter) -> None:
    """What the bulk cutover did to one row, with the provenance it recorded."""
    mark_historical_archive_inactive(
        matter=matter,
        provenance={"operation": "historical_cutover_state", "source_year": matter.reference_year},
    )
    matter.refresh_from_db()


# =========================================================================
# The historical default, and everything it must not invent
# =========================================================================


def test_an_old_open_register_row_becomes_historical() -> None:
    matter = register_matter(2014)
    retire(matter)

    assert matter.is_open is False


def test_no_disposition_is_invented() -> None:
    """The register never recorded why a 2014 file stopped. Neither do we."""
    matter = register_matter(2014)
    retire(matter)

    assert matter.disposition == ""
    assert matter.disposition_reason == ""


def test_no_closure_timestamp_is_invented() -> None:
    """`closed_at` would read as "this closed on cutover day", which is false."""
    matter = register_matter(2014)
    retire(matter)

    assert matter.closed_at is None


def test_no_closing_person_is_invented() -> None:
    matter = register_matter(2014)
    retire(matter)

    assert matter.closed_by is None


def test_the_record_stays_an_archive_row() -> None:
    """Historical does not mean promoted, demoted or re-originated."""
    matter = register_matter(2014)
    retire(matter)

    assert matter.record_mode == RecordMode.ARCHIVE
    assert matter.origin == MatterOrigin.LEGACY_IMPORT


def test_the_owner_and_stage_survive(specialist, stage) -> None:
    """The backfill restored these. Retiring the row must not undo it."""
    matter = register_matter(2014, owner=specialist, stage=stage)
    retire(matter)

    assert matter.owner == specialist
    assert matter.stage == stage


def test_the_reporting_year_survives() -> None:
    """Annual reporting identity is not a function of current-ness."""
    matter = register_matter(2014)
    retire(matter)

    assert matter.reporting_year == 2014
    assert matter.reference_year == 2014


def test_the_source_provenance_is_untouched() -> None:
    matter = register_matter(2014)
    before = list(matter.source_references.values_list("pk", "source_sheet", "source_row_raw"))

    retire(matter)

    after = list(matter.source_references.values_list("pk", "source_sheet", "source_row_raw"))
    assert before == after


def test_documents_and_entries_are_untouched() -> None:
    matter = register_matter(2014)
    document = factories.DocumentFactory(matter=matter)

    retire(matter)

    assert matter.documents.count() == 1
    assert matter.documents.first().pk == document.pk


# =========================================================================
# Audit
# =========================================================================


def test_the_operation_writes_its_own_event() -> None:
    matter = register_matter(2014)
    retire(matter)

    event = ChangeEvent.objects.filter(
        matter=matter, event_type=ChangeEventType.MATTER_HISTORICAL_CUTOVER_CLOSED
    ).latest("created_at")
    assert event.payload["operation"] == "historical_cutover_state"
    assert event.payload["source_year"] == 2014
    assert event.payload["from_is_open"] is True
    assert event.payload["to_is_open"] is False


def test_it_never_writes_a_matter_closed_event() -> None:
    """`MATTER_CLOSED` means a person closed live work, with a real date."""
    matter = register_matter(2014)
    retire(matter)

    assert not ChangeEvent.objects.filter(
        matter=matter, event_type=ChangeEventType.MATTER_CLOSED
    ).exists()


def test_the_event_stays_out_of_the_professional_timeline() -> None:
    """Its timestamp is when the normalisation ran, not when work stopped.

    A line in the chronology reading "closed" on the cutover day would assert
    exactly the fact this operation refuses to claim.
    """
    assert ChangeEventType.MATTER_HISTORICAL_CUTOVER_CLOSED not in TIMELINE_EVENT_TYPES


def test_the_audit_payload_carries_no_source_content() -> None:
    matter = register_matter(2014, title="Sunteetiline registrikirje")
    retire(matter)

    event = ChangeEvent.objects.filter(
        matter=matter, event_type=ChangeEventType.MATTER_HISTORICAL_CUTOVER_CLOSED
    ).latest("created_at")
    assert "Sunteetiline" not in str(event.payload)


# =========================================================================
# The domain service on its own
# =========================================================================


def test_the_service_refuses_a_full_matter(specialist) -> None:
    """A FULL Matter is work somebody activated. Not the default's business."""
    matter = factories.MatterFactory(record_mode=RecordMode.FULL, owner=specialist)
    with refused("Ainult arhiivikirje saab muutuda ajalooliseks."):
        mark_historical_archive_inactive(matter=matter)


def test_the_service_refuses_an_already_closed_matter() -> None:
    matter = register_matter(2014)
    mark_historical_archive_inactive(matter=matter)
    matter.refresh_from_db()

    with refused("Teema on juba suletud."):
        mark_historical_archive_inactive(matter=matter)


# =========================================================================
# The manual carry-over exception
# =========================================================================


def test_a_historical_matter_can_be_reactivated_by_a_person(specialist) -> None:
    matter = register_matter(2019, owner=specialist)
    retire(matter)

    reactivate_historical_matter(
        matter=matter, actor=specialist, attestation="Menetlus kaib endiselt."
    )

    matter.refresh_from_db()
    assert matter.is_open is True
    assert matter.record_mode == RecordMode.FULL
    assert matter.origin == MatterOrigin.PROMOTED_LEGACY


def test_reactivation_keeps_the_original_reporting_year(specialist) -> None:
    """It reports under 2019 forever. Reactivation is not a re-filing."""
    matter = register_matter(2019, owner=specialist)
    retire(matter)

    reactivate_historical_matter(matter=matter, actor=specialist, attestation="Endiselt kaib.")

    matter.refresh_from_db()
    assert matter.reporting_year == 2019
    assert matter.reference_year == 2019


def test_reactivation_invents_no_next_action(specialist) -> None:
    matter = register_matter(2019, owner=specialist)
    retire(matter)

    reactivate_historical_matter(matter=matter, actor=specialist, attestation="Endiselt kaib.")

    assert matter.next_actions.count() == 0


def test_reactivation_requires_an_attestation(specialist) -> None:
    matter = register_matter(2019, owner=specialist)
    retire(matter)

    with refused("Ajaloolise teema taasavamine vajab põhjendust."):
        reactivate_historical_matter(matter=matter, actor=specialist, attestation="   ")


def test_a_real_closure_cannot_use_the_carry_over_shortcut(specialist) -> None:
    """Reversing somebody's recorded professional decision is their call."""
    matter = register_matter(2019, record_mode=RecordMode.FULL, owner=specialist)
    close_matter(
        matter=matter, disposition=Disposition.COMPLETED, actor=specialist, reason="Tehtud"
    )
    matter.refresh_from_db()

    with refused("Sellel teemal on tegelik salvestatud sulgemine; kasuta tavalist taasavamist."):
        reactivate_historical_matter(
            matter=matter, actor=specialist, attestation="Tahaks tagasi avada."
        )

    matter.refresh_from_db()
    assert matter.is_open is False


# =========================================================================
# Seams with what is already live
# =========================================================================


def test_a_historical_matter_stays_in_the_search_projection(specialist) -> None:
    """Retiring a row is not deleting it. History stays findable."""
    matter = register_matter(2014, owner=specialist)
    from app.search.indexing import indexable_matters, refresh_matters

    refresh_matters(indexable_matters().filter(pk=matter.pk))
    before = SearchDocument.objects.filter(matter=matter, source_kind="MATTER").count()

    retire(matter)

    after = SearchDocument.objects.filter(matter=matter, source_kind="MATTER").count()
    assert before == 1
    assert after == 1


def test_a_historical_matter_is_still_reachable_in_teemad(client, specialist) -> None:
    matter = register_matter(2014, owner=specialist)
    retire(matter)

    client.force_login(specialist)
    response = client.get(f"/teemad/{matter.pk}/")
    assert response.status_code == 200


def test_minu_too_stays_full_only(specialist) -> None:
    """The Stage 2F invariant. A retired archive row was never in it anyway."""
    from app.matters.work_items import open_matters

    matter = register_matter(2014, owner=specialist)
    assert open_matters(specialist).filter(owner=specialist).count() == 0

    retire(matter)
    assert open_matters(specialist).filter(owner=specialist).count() == 0


def test_visibility_is_untouched(specialist) -> None:
    from app.core.enums import Visibility

    matter = register_matter(2014, owner=specialist, visibility=Visibility.RESTRICTED)
    retire(matter)

    assert matter.visibility == Visibility.RESTRICTED


def test_no_operational_snapshot_is_manufactured() -> None:
    from app.reporting.models import OperationalMatterSnapshot

    matter = register_matter(2014)
    before = OperationalMatterSnapshot.objects.count()

    retire(matter)

    assert OperationalMatterSnapshot.objects.count() == before
