"""Historical provenance is preserved verbatim, including its anomalies."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from app.core.errors import ImmutableRecordError
from app.legacy_import.enums import OneNoteContentStatus
from app.legacy_import.models import ImportRowLedger, MatterSourceReference
from app.matters.enums import RecordMode
from app.matters.matter_create_services import allocate_matter_reference, create_imported_matter
from tests import factories
from tests.synthetic_portfolio import (
    add_ledger_entry,
    build_people,
    build_register,
    imported_matter,
)

pytestmark = pytest.mark.django_db

# Real workbook anomalies the specification insists must survive import
# (master specification 19.3, 22.7).
ANOMALOUS_ROW = {
    "NR": "2019_14",
    "PEALKIRI": "Näidiseelnõu",
    "KELLELT": "Endine Näidisministeerium",
    "SAABUS": "43831",  # Excel serial left as a string
    "TÄHTAEG": "",  # blank, which is not the same as zero
    "KÜSITUD": "0",
    "VASTAS": "3",  # answered more than asked
    "MENETLUSAEG": "-4",  # negative interval
}


def test_raw_source_values_are_stored_exactly_as_supplied():
    reference = factories.MatterSourceReferenceFactory(
        source_row_raw=ANOMALOUS_ROW,
        source_date_raw="43831",
        source_title="Näidiseelnõu",
    )
    reference.refresh_from_db()

    assert reference.source_row_raw == ANOMALOUS_ROW
    assert reference.source_row_raw["VASTAS"] == "3"
    assert reference.source_row_raw["KÜSITUD"] == "0"
    assert reference.source_row_raw["MENETLUSAEG"] == "-4"
    assert reference.source_row_raw["TÄHTAEG"] == ""
    assert reference.source_date_raw == "43831"


def test_blank_and_zero_source_values_stay_different():
    reference = factories.MatterSourceReferenceFactory(source_row_raw=ANOMALOUS_ROW)
    assert reference.source_row_raw["TÄHTAEG"] != reference.source_row_raw["KÜSITUD"]


def test_imported_raw_values_cannot_be_edited_afterwards():
    reference = factories.MatterSourceReferenceFactory(source_row_raw=ANOMALOUS_ROW)
    reference.source_row_raw = {"NR": "korrastatud"}
    with pytest.raises(ImmutableRecordError):
        reference.save()

    reference.refresh_from_db()
    reference.source_date_raw = "2019-12-31"
    with pytest.raises(ImmutableRecordError):
        reference.save()


def test_interpretation_fields_remain_reviewable():
    reference = factories.MatterSourceReferenceFactory(source_row_raw=ANOMALOUS_ROW)
    reference.reviewed_by = "Osakonnajuht"
    reference.review_note = "Kinnitatud käsitsi."
    reference.save()
    reference.refresh_from_db()
    assert reference.reviewed_by == "Osakonnajuht"


def test_the_direction_column_name_is_preserved_per_era():
    """`KELLELT` (2011–2019) and `KELLELE` (2020+) must never be unified."""
    older = factories.MatterSourceReferenceFactory(
        source_sheet="2019", source_row_raw={"KELLELT": "Näidisministeerium"}
    )
    newer = factories.MatterSourceReferenceFactory(
        source_sheet="2021", source_row_raw={"KELLELE": "Näidisministeerium"}
    )
    assert "KELLELT" in older.source_row_raw
    assert "KELLELE" in newer.source_row_raw
    assert "KELLELT" not in newer.source_row_raw


def test_a_matter_keeps_every_source_reference_it_was_built_from():
    matter = factories.MatterFactory()
    factories.MatterSourceReferenceFactory(matter=matter, source_sheet="2019")
    factories.MatterSourceReferenceFactory(matter=matter, source_sheet="2020")
    assert MatterSourceReference.objects.filter(matter=matter).count() == 2


# -- the same rules in the database, below the model ------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"source_title": "parandatud"},
        {"onenote_url": "https://example.invalid/repaired"},
        {"source_row_raw": {}},
    ],
    ids=["title", "onenote-url", "raw-row"],
)
def test_raw_source_values_cannot_be_changed_by_a_queryset_update(change):
    """The gap the model-layer guard could never cover.

    ``QuerySet.update()`` never calls ``save()``. Without the trigger, the whole
    immutability claim would rest on everyone remembering to use the model.
    """
    reference = factories.MatterSourceReferenceFactory(
        source_row_raw=ANOMALOUS_ROW,
        source_title="Näidiseelnõu",
        onenote_url="onenote:https://example.invalid/Notebook",
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        MatterSourceReference.objects.filter(pk=reference.pk).update(**change)


def test_interpretation_and_operational_columns_remain_editable_in_the_database():
    """Immutability protects the evidence, not the reading of it.

    A better interpretation, or a OneNote page that finally arrives, must be
    recordable — otherwise people delete and recreate the row, which loses the
    evidence the rule was written to protect.
    """
    reference = factories.MatterSourceReferenceFactory(
        onenote_url="onenote:https://example.invalid/Notebook"
    )
    MatterSourceReference.objects.filter(pk=reference.pk).update(
        onenote_content_status=OneNoteContentStatus.UNAVAILABLE,
        review_note="vaadatud üle",
        conflict_state="RESOLVED_BY_REVIEW",
    )
    reference.refresh_from_db()
    assert reference.onenote_content_status == OneNoteContentStatus.UNAVAILABLE


def test_the_same_source_row_cannot_be_recorded_twice_for_one_snapshot():
    """The idempotency guarantee is a constraint, not a code path."""
    original = factories.MatterSourceReferenceFactory(source_snapshot_sha256="a" * 64)
    with pytest.raises(IntegrityError), transaction.atomic():
        factories.MatterSourceReferenceFactory(
            matter=original.matter,
            source_system=original.source_system,
            source_snapshot_sha256=original.source_snapshot_sha256,
            source_sheet=original.source_sheet,
            source_row_number=original.source_row_number,
        )


def test_the_row_ledger_is_append_only_in_the_database():
    register = build_register(build_people())
    matter = imported_matter(register, number=1, title="Sünteetiline registririda")
    entry = add_ledger_entry(register, matter)
    with pytest.raises(IntegrityError), transaction.atomic():
        ImportRowLedger.objects.filter(pk=entry.pk).update(note="rewritten")


# -- what an imported Teema may and may not claim ---------------------------


def test_a_native_matter_cannot_collide_with_an_imported_number():
    """The register's numbers are already written on files."""
    create_imported_matter(
        title="Sünteetiline registririda", reference_year=2026, reference_number=300
    )
    assert allocate_matter_reference(2026) == (2026, 301)


def test_an_imported_closure_is_recorded_without_inventing_a_date():
    """`rohkem pole tegevusi plaanis` says Koda stopped, never when.

    A FULL Matter must carry a closure timestamp; an ARCHIVE one need not.
    """
    matter = create_imported_matter(
        title="Sünteetiline lõpetatud registririda",
        reference_year=2025,
        reference_number=2,
        is_open=False,
        disposition="MONITORING_STOPPED",
    )
    matter.refresh_from_db()
    assert matter.is_open is False
    assert matter.disposition == "MONITORING_STOPPED"
    assert matter.closed_at is None
    assert matter.record_mode == RecordMode.ARCHIVE
