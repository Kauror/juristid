"""Import and search meeting: the point of doing both in one stage.

Import and search are deliberately not coupled — search is a derived layer built
after the fact, and either can be repaired without the other. These tests check
the seam between them: that an imported matter becomes findable, that an archive
record is not quietly excluded from search, and that importing a matter does not
give it a second, weaker route past authorization.
"""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from app.core.enums import Visibility
from app.matters.enums import RecordMode
from app.matters.matter_create_services import set_matter_visibility
from app.matters.models import Matter
from app.search.indexing import rebuild_all
from app.search.models import SearchDocument
from app.search.services import result_count, search_matters
from tests.search_statements import reads
from tests.synthetic_portfolio import (
    MINISTRY_NAME,
    add_source_reference,
    build_people,
    build_register,
    imported_matter,
)

pytestmark = pytest.mark.django_db

ARCHIVE_TITLE = "Sünteetiline arhiivne jäätmeseaduse eelnõu"
RECENT_TITLE = "Sünteetiline hiljutine käibemaksuseaduse eelnõu"


@pytest.fixture
def imported(db, specialist):
    """Two register rows as the import left them, each with its source row."""
    people = build_people()
    register = build_register(people)
    archive = imported_matter(
        register,
        number=42,
        year=2017,
        title=ARCHIVE_TITLE,
        owner=people.sandra,
        source_era="2011-2017",
        source_organisations=[register.ministry],
    )
    add_source_reference(register, archive, year=2017, owner_cell="Sandra")
    recent = imported_matter(
        register,
        number=7,
        title=RECENT_TITLE,
        owner=people.sandra,
        stage=register.stage,
        addressee_organisation=register.ministry,
    )
    add_source_reference(
        register,
        recent,
        owner_cell="Sandra",
        status_cell="kooskõlastusringil",
        addressee_cell=MINISTRY_NAME,
    )
    rebuild_all()
    return {"archive": archive, "recent": recent}


def _titles(results) -> list[str]:
    return [result.matter.title for result in results]


def test_a_rebuild_finds_every_imported_matter(imported, specialist) -> None:
    assert SearchDocument.objects.count() == Matter.objects.count()


def test_an_imported_matter_is_found_by_its_original_reference(imported, specialist) -> None:
    """The number the department has used for years still opens the file."""
    results = search_matters(query="2017_42", user=specialist)
    assert len(results) == 1
    assert results[0].matter == imported["archive"]


def test_an_imported_matter_is_found_by_its_title(imported, specialist) -> None:
    assert ARCHIVE_TITLE in _titles(search_matters(query="jäätmeseaduse", user=specialist))


def test_an_archive_record_is_searchable_like_any_other(imported, specialist) -> None:
    """Archive is a record mode, not a reason to be invisible."""
    assert imported["archive"].record_mode == RecordMode.ARCHIVE
    assert ARCHIVE_TITLE in _titles(search_matters(query="arhiivne", user=specialist))


def test_an_imported_matter_is_found_through_its_resolved_organisation(
    imported, specialist
) -> None:
    assert RECENT_TITLE in _titles(search_matters(query="Näidisministeerium", user=specialist))


def test_the_raw_workbook_row_does_not_become_searchable_text(imported, specialist) -> None:
    """Provenance is evidence, not an index. It can hold anything."""
    reference = imported["archive"].source_references.get()
    assert reference.source_row_raw, "the row really was preserved"
    for document in SearchDocument.objects.all():
        assert "2011-2017" not in document.alias_text
        assert document.body_text == ""


def test_source_provenance_survives_a_full_reindex(imported) -> None:
    """Search is derived. Rebuilding it must not disturb anything canonical."""
    before = imported["archive"].source_references.get().source_row_raw
    rebuild_all()
    assert imported["archive"].source_references.get().source_row_raw == before


def test_search_can_be_rebuilt_without_re_importing(imported, specialist) -> None:
    SearchDocument.objects.all().delete()
    assert search_matters(query="2017_42", user=specialist) == []

    rebuild_all()
    assert search_matters(query="2017_42", user=specialist)[0].matter == imported["archive"]


# -- Scenario H: a restricted imported Matter ------------------------------


def test_a_restricted_imported_matter_is_visible_to_every_reader_and_no_outsider(
    imported, specialist, reader, administrator, department_head
) -> None:
    """docs/adr/0181: owner, head and READER alike; the administrator nothing."""
    matter = imported["recent"]
    matter.owner = specialist
    matter.save(update_fields=["owner", "updated_at"])
    set_matter_visibility(matter=matter, visibility=Visibility.RESTRICTED)

    assert RECENT_TITLE in _titles(search_matters(query="käibemaksuseaduse", user=specialist))
    assert RECENT_TITLE in _titles(search_matters(query="käibemaksuseaduse", user=department_head))
    assert RECENT_TITLE in _titles(search_matters(query="käibemaksuseaduse", user=reader))
    # Technical administration is not business access.
    assert RECENT_TITLE not in _titles(
        search_matters(query="käibemaksuseaduse", user=administrator)
    )


def test_restricting_an_imported_matter_does_not_change_any_readers_count(
    imported, specialist, reader, administrator
) -> None:
    """docs/adr/0181: RESTRICTED is a label; the outsider's count is zero throughout."""
    matter = imported["recent"]
    matter.owner = specialist
    matter.save(update_fields=["owner", "updated_at"])

    assert result_count(query="Sünteetiline", user=reader) == 2
    assert result_count(query="Sünteetiline", user=administrator) == 0
    set_matter_visibility(matter=matter, visibility=Visibility.RESTRICTED)
    assert result_count(query="Sünteetiline", user=reader) == 2
    assert result_count(query="Sünteetiline", user=specialist) == 2
    assert result_count(query="Sünteetiline", user=administrator) == 0


def test_importing_a_matter_gives_it_no_second_route_past_authorization(
    imported, administrator
) -> None:
    """An imported record is a Matter like any other, including its permissions.

    The persona that may not read is the administrator without a grant since
    docs/adr/0181 (a READER reads RESTRICTED Matters).
    """
    for matter in Matter.objects.all():
        set_matter_visibility(matter=matter, visibility=Visibility.RESTRICTED)

    assert search_matters(query="Sünteetiline", user=administrator) == []
    assert search_matters(query="2017_42", user=administrator) == []
    assert search_matters(query="Näidisministeerium", user=administrator) == []
    assert result_count(query="Sünteetiline", user=administrator) == 0


# -- performance -----------------------------------------------------------


def test_a_search_is_a_bounded_number_of_queries(
    imported, specialist, django_assert_max_num_queries
) -> None:
    """The tiers are one statement, so result count must not grow with them.

    Was 4; measured at 1, and at 1 with the queryset evaluated rather than
    merely built. 2 is the tightest honest ceiling: it still permits one more
    statement, and it fails the moment the tiers stop being one.
    """
    with django_assert_max_num_queries(2):
        search_matters(query="Sünteetiline", user=specialist)


def test_counting_results_is_a_bounded_number_of_queries(imported, specialist) -> None:
    # Was 3, measured at 1. Counting results is one statement and has to stay
    # one; 2 leaves room for a second without leaving room for a per-tier query.
    with CaptureQueriesContext(connection) as captured:
        result_count(query="Sünteetiline", user=specialist)
    assert len(reads(captured)) <= 2
