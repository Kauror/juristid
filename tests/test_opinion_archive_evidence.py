"""The archive's stored bytes, and reading them only where policy allows.

Two properties, each of which failed silently in an earlier design:

* **an unscanned file is not parsed where real data lives.** ADR 0014 says so
  and this is the test that keeps saying it when somebody reasonably observes
  how much more useful the archive would be with its bodies searchable;
* **the pruner knows the archive exists.** Before Stage 2H.2 "referenced" meant
  "a DocumentVersion points at it", and the archive puts canonical bytes in the
  same store. One forgotten holder is one `prune_orphaned_evidence` away from
  deleting 767 letters.

Every byte here is synthetic (`tests/synthetic_opinions.py`).
"""

from __future__ import annotations

import datetime

import pytest

from app.legacy_import.opinion_binary import (
    OpinionArchiveBinary,
    OpinionArchiveText,
    storage_key_for,
)
from app.legacy_import.opinion_enums import ArchiveTextState
from tests import synthetic_opinions as syn
from tests.opinion_archive_rows import archive_batch, held_letter

pytestmark = pytest.mark.django_db


@pytest.fixture
def held(evidence_root):
    """Two letters, one of them filed at two paths, with their bytes in the store."""
    letters = [
        syn.opinion(date="2024-04-10", recipient="Naidisministeerium", title="Esimene"),
        syn.opinion(date="2024-05-11", recipient="Teine amet", title="Teine"),
    ]
    duplicate = syn.SyntheticOpinion(
        name="Opinions/koopia/2024-04-10 - Naidisministeerium - Esimene.pdf",
        data=letters[0].data,
    )
    batch = archive_batch()
    for letter in [*letters, duplicate]:
        held_letter(letter, batch=batch)
    return letters


def test_a_storage_key_is_derived_from_the_bytes_alone():
    sha = "ab" + "cd" + "0" * 60
    assert storage_key_for(sha) == f"opinion-archive/ab/cd/{sha}"


# ---------------------------------------------------------------------------
# Extraction policy
# ---------------------------------------------------------------------------


def test_real_data_environments_block_extraction_and_say_so(held, settings):
    from app.legacy_import.opinion_text import extract_all

    settings.REAL_DATA_ALLOWED = True

    report = extract_all()
    assert report.blocked == 2
    assert report.extracted == 0
    states = set(OpinionArchiveText.objects.values_list("state", flat=True))
    # BLOCKED, not FAILED and not left PENDING: a policy decision recorded as
    # one, so a coverage report can tell "we chose not to open these" from "we
    # have not tried" and from "the parser broke".
    assert states == {ArchiveTextState.BLOCKED}


def test_turning_the_policy_off_makes_a_blocked_row_stale_rather_than_permanent(held, settings):
    from app.legacy_import.opinion_text import extract_all

    settings.REAL_DATA_ALLOWED = True
    extract_all()

    settings.REAL_DATA_ALLOWED = False
    report = extract_all()
    assert report.skipped_up_to_date == 0, "a BLOCKED row must be reconsidered, not kept"


def test_a_pdf_with_no_text_layer_is_recorded_as_such(held, settings):
    """Not a failure, not an absence: a fact about the corpus worth counting."""
    from app.legacy_import.opinion_text import extract_all

    settings.REAL_DATA_ALLOWED = False

    report = extract_all()
    # The synthetic PDFs carry a signature and no text stream, which is exactly
    # the scanned-letter shape.
    assert report.considered == 2
    assert report.extracted + report.no_text_layer + report.failed == 2


# ---------------------------------------------------------------------------
# The pruner and the restore check
# ---------------------------------------------------------------------------


def test_an_archive_binary_is_not_an_orphan(held, settings):
    from app.documents.references import holder_of, referenced_storage_keys

    letters = held
    binary = OpinionArchiveBinary.objects.get(sha256=letters[0].sha256)

    assert binary.storage_key in referenced_storage_keys()
    assert holder_of(binary.storage_key) == "OpinionArchiveBinary"


def test_the_pruner_does_not_select_the_archive(held, settings):
    """The pruner reports every unreferenced object it would remove.

    Asserted on the report rather than on a deletion, because a deletion pass
    refuses a grace window short enough to reach an object written seconds ago
    — for the good reason that bytes land before the row describing them. The
    report is the decision; the grace window only delays acting on it.
    """
    from io import StringIO

    from django.core.management import call_command

    keys = list(OpinionArchiveBinary.objects.values_list("storage_key", flat=True))
    assert keys

    out = StringIO()
    call_command("prune_orphaned_evidence", stdout=out)
    report = out.getvalue()

    for key in keys:
        assert key not in report, "the pruner offered to delete held archive evidence"
        assert (settings.EVIDENCE_ROOT / key).exists()


def test_the_restore_fingerprint_counts_every_holder_of_evidence(held, settings):
    """A restore check that knew about one holder would pass over a lost archive."""
    from app.documents.references import EVIDENCE_REFERENCES

    labels = {reference.label for reference in EVIDENCE_REFERENCES}
    assert "OpinionArchiveBinary" in labels

    rows = {
        key
        for reference in EVIDENCE_REFERENCES
        if reference.label == "OpinionArchiveBinary"
        for key, _, _ in reference.rows()
    }
    assert rows == set(OpinionArchiveBinary.objects.values_list("storage_key", flat=True))


def test_the_archive_projection_is_declared_rebuildable(db):
    """A restore may leave it empty; comparing it would fail every good restore."""
    from app.core.deployment import canonical_model_labels, rebuildable_model_labels

    assert "legacy_import.OpinionArchiveSearchDocument" in rebuildable_model_labels()
    assert "legacy_import.OpinionArchiveSearchDocument" not in canonical_model_labels()
    # The bytes and the occurrence rows are not: nothing rebuilds those.
    assert "legacy_import.OpinionArchiveBinary" in canonical_model_labels()


def test_text_is_rebuildable_and_the_binary_is_not(db):
    from app.core.deployment import rebuildable_model_labels

    assert "legacy_import.OpinionArchiveText" in rebuildable_model_labels()
    assert "legacy_import.OpinionArchiveBinary" not in rebuildable_model_labels()


def test_a_text_row_records_the_parser_that_produced_it(held, settings):
    from app.legacy_import.opinion_text import PARSER_NAME, PARSER_VERSION, extract_all

    settings.REAL_DATA_ALLOWED = False
    extract_all()

    text = OpinionArchiveText.objects.first()
    assert text is not None
    assert text.parser == PARSER_NAME
    assert text.parser_version == PARSER_VERSION
    assert text.extracted_at is not None
    assert text.extracted_at.date() >= datetime.date(2020, 1, 1)


# ---------------------------------------------------------------------------
# The archive projection
# ---------------------------------------------------------------------------


def test_a_held_letter_is_findable_without_a_rebuild(held):
    from app.legacy_import.opinion_search import archive_index_findings, rebuild_archive_index
    from app.legacy_import.opinion_search_models import OpinionArchiveSearchDocument

    # One row per binary; the second filing is on the row.
    counts = sorted(OpinionArchiveSearchDocument.objects.values_list("occurrence_count", flat=True))
    assert counts == [1, 2]
    assert archive_index_findings() == []
    assert rebuild_archive_index().written == 0


def test_extraction_leaves_the_projection_fresh_without_a_rebuild(held, settings):
    """The whole walk, end to end, over stored bytes and the real parser.

    `extract_all` records an outcome for every materialised binary through
    `_record`, and until this round each of those committed while the search
    projection went on describing the letter as it had been. The runbook's
    answer was `rebuild`, run by a person, prompted by a `verify` run by a
    person — which is the shape ADR 0041 exists to remove.

    The synthetic PDFs carry no text stream, so what this proves is the
    *removing* direction, which is the one an operator meets most: a scanned
    letter recorded as `NO_TEXT_LAYER` must leave the row saying it has no
    searchable body, and `verify` must agree.
    """
    from app.legacy_import.opinion_search import (
        archive_index_findings,
        rebuild_archive_index,
        refresh_archive_binaries,
    )
    from app.legacy_import.opinion_search_models import OpinionArchiveSearchDocument
    from app.legacy_import.opinion_text import extract_all

    settings.REAL_DATA_ALLOWED = False
    assert archive_index_findings() == []

    report = extract_all()
    assert report.considered == 2
    assert report.extracted == 0

    # No rebuild_archive_index() here, deliberately.
    assert set(OpinionArchiveSearchDocument.objects.values_list("has_body_text", flat=True)) == {
        False
    }
    assert archive_index_findings() == []
    assert rebuild_archive_index().written == 0
    assert refresh_archive_binaries(OpinionArchiveBinary.objects.values_list("pk", flat=True)) == 0


def test_the_policy_withdrawing_permission_takes_the_searchable_body_with_it(held, settings):
    """`BLOCKED` is a re-extraction too, and it removes from the corpus.

    `extract-text --force` in an environment where `REAL_DATA_ALLOWED` is on
    re-records every row as `BLOCKED` (ADR 0014). A projection that went on
    serving those bodies would keep the archive searchable by content the
    policy had just forbidden opening — the same defect as a stale body, with a
    policy consequence on top.

    `--force` rather than a plain re-run, and not to make the test pass:
    `_is_current` calls a row written by this parser at this version current
    whatever the policy now says, so a plain re-run skips it. That is the
    existing extraction contract and this round does not touch it; what is
    asserted is that the outcome, once recorded, reaches the projection.

    The body is recorded directly, because the synthetic PDFs have no text
    layer and the state being left behind is what the test is about.
    """
    from app.legacy_import.opinion_search import archive_index_findings, rebuild_archive_index
    from app.legacy_import.opinion_search_models import OpinionArchiveSearchDocument
    from app.legacy_import.opinion_text import _record, extract_all

    letters = held
    settings.REAL_DATA_ALLOWED = False
    binary = OpinionArchiveBinary.objects.get(sha256=letters[0].sha256)
    _record(binary, state=ArchiveTextState.DONE, body="Sünteetiline eraldatud keha.")
    row = OpinionArchiveSearchDocument.objects.get(binary=binary)
    assert row.has_body_text is True
    assert archive_index_findings() == []

    settings.REAL_DATA_ALLOWED = True
    report = extract_all(force=True)
    assert report.blocked == 2

    row.refresh_from_db()
    assert row.has_body_text is False
    assert row.body_text == ""
    assert archive_index_findings() == []
    assert rebuild_archive_index().written == 0
