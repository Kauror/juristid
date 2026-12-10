"""Audit A-28: the nine exact duplicate indexes are gone, and nothing they guarded is.

Read from the migrated test database's own catalogue (`pg_index`), the way the
duplicates were found: two indexes on one table with the same access method, key
columns in order, operator classes, collations, sort options, expressions,
predicate and INCLUDE columns are the same index twice. After this round there is
no such pair anywhere in the schema, and every unique constraint that overlapped
one still refuses a duplicate row.
"""

from __future__ import annotations

import pytest
from django.db import IntegrityError, connection, transaction

pytestmark = pytest.mark.django_db

DUPLICATE_PAIRS = """
WITH ix AS (
  SELECT i.indexrelid, i.indrelid, c.relname AS name, am.amname, i.indkey::text AS keys,
         i.indclass::text AS opclasses, i.indcollation::text AS colls, i.indoption::text AS opts,
         COALESCE(pg_get_expr(i.indexprs, i.indrelid), '') AS exprs,
         COALESCE(pg_get_expr(i.indpred, i.indrelid), '') AS pred,
         i.indnkeyatts AS nkey, i.indnatts AS natts
  FROM pg_index i
  JOIN pg_class c ON c.oid = i.indexrelid
  JOIN pg_class t ON t.oid = i.indrelid
  JOIN pg_namespace n ON n.oid = t.relnamespace
  JOIN pg_am am ON am.oid = c.relam
  WHERE n.nspname = current_schema()
)
SELECT a.name, b.name FROM ix a JOIN ix b
  ON a.indrelid = b.indrelid AND a.indexrelid < b.indexrelid
 AND a.amname = b.amname AND a.keys = b.keys AND a.opclasses = b.opclasses
 AND a.colls = b.colls AND a.opts = b.opts AND a.exprs = b.exprs AND a.pred = b.pred
 AND a.nkey = b.nkey AND a.natts = b.natts
"""

DROPPED = {
    "documents_fragment_order",
    "legacy_page_role",
    "legacy_source_matter",
    "opinion_item_sha",
    "opinion_link_matter",
    "related_relation_by_second",
    "search_by_version",
    "legacy_import_excelpilotimport_matter_id_796159e2",
    "legacy_import_lovablesyncretirement_matter_id_551ed9a1",
}

#: What each dropped index duplicated, and must still exist.
KEPT = {
    "documents_unique_fragment_ordinal",
    "legacy_import_legacysourcepage_page_role_bc0ea8a9",
    "legacy_import_legacysourcepage_page_role_bc0ea8a9_like",
    "legacy_import_mattersourcereference_matter_id_a27cbd94",
    "legacy_import_opinionarchiveitem_sha256_7a8c5c80",
    "legacy_import_opinionarchiveitem_sha256_7a8c5c80_like",
    "legacy_import_opinionarchivematterlink_matter_id_65012892",
    "related_materials_matterrelation_matter_b_id_0e6e38d3",
    "search_searchdocument_document_version_id_cb5b926f",
    "legacy_import_pilot_one_per_matter",
    "lovable_sync_retired_once",
}


def _indexes() -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
        return {name for (name,) in cursor.fetchall()}


def test_no_index_is_another_index_twice() -> None:
    with connection.cursor() as cursor:
        cursor.execute(DUPLICATE_PAIRS)
        assert cursor.fetchall() == []


def test_the_nine_are_dropped_and_what_they_duplicated_stays() -> None:
    present = _indexes()
    assert not DROPPED & present
    assert present >= KEPT


def test_the_unique_constraints_that_overlapped_still_refuse_a_duplicate() -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT conname, contype FROM pg_constraint WHERE conname = ANY(%s)",
            [
                [
                    "documents_unique_fragment_ordinal",
                    "legacy_import_pilot_one_per_matter",
                    "lovable_sync_retired_once",
                ]
            ],
        )
        assert sorted(cursor.fetchall()) == [
            ("documents_unique_fragment_ordinal", "u"),
            ("legacy_import_pilot_one_per_matter", "u"),
            ("lovable_sync_retired_once", "u"),
        ]


def test_a_second_fragment_with_the_same_ordinal_is_still_refused(normal_matter, capture_evidence):
    """`documents_fragment_order` is gone; the UNIQUE constraint on the same two columns,
    which is what keeps a derivative's fragments in one order, is not."""
    from app.documents.derivatives import DocumentDerivative, DocumentTextFragment
    from app.documents.enums import DerivativeStatus

    version = capture_evidence(normal_matter, b"%PDF-1.4 a", "a.pdf", "application/pdf", title="A")
    derivative = DocumentDerivative.objects.create(
        version=version,
        kind="EXTRACTED_TEXT",
        generator="test",
        generator_version="1",
        status=DerivativeStatus.ACTIVE,
    )
    DocumentTextFragment.objects.create(derivative=derivative, ordinal=1, text="Üks.")
    with pytest.raises(IntegrityError), transaction.atomic():
        DocumentTextFragment.objects.create(derivative=derivative, ordinal=1, text="Teine.")
    assert list(derivative.fragments.values_list("ordinal", flat=True)) == [1]
