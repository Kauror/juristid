"""A register Teema a person has handed over counts for its owner now, in every split by person."""

from __future__ import annotations

import pytest

from app.legacy_import.opinion_binary import OpinionArchiveMatterLink
from app.matters.assignment_services import assign_matter
from app.matters.models import Matter
from app.reporting import metric_catalogue as keys
from app.reporting.services import compute
from tests.synthetic_statistics import HISTORICAL_NAME, _register_state

pytestmark = pytest.mark.django_db

SPLITS = (keys.MATTERS_BY_RESPONSIBILITY, keys.ACTIVE_FULL_MATTERS_BY_RESPONSIBILITY)
MARTIN = "Martin Testjurist"
SANDRA = "Sandra Testjurist"


def _split(key: str, context) -> dict[str, int]:
    return {segment.label: segment.value for segment in compute(key, context).segments}


def _columns(key: str, context) -> dict[str, int]:
    matrix = compute(key, context).matrix
    assert matrix is not None
    return dict(zip(matrix.columns, matrix.column_totals, strict=True))


def _moved(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    names = before.keys() | after.keys()
    return {
        name: after.get(name, 0) - before.get(name, 0)
        for name in names
        if after.get(name, 0) != before.get(name, 0)
    }


def test_a_handed_over_teema_is_counted_for_its_new_owner(
    world, responsibility_world, reporting_context
):
    context = reporting_context(world.head)
    year = keys.MATTERS_BY_YEAR_AND_RESPONSIBILITY
    before = {key: _split(key, context) for key in SPLITS}, _columns(year, context)

    assign_matter(matter=responsibility_world.promoted_named, owner=world.martin, actor=world.head)

    context = reporting_context(world.head)
    for key in SPLITS:
        assert _moved(before[0][key], _split(key, context)) == {HISTORICAL_NAME: -1, MARTIN: 1}
    assert _moved(before[1], _columns(year, context)) == {HISTORICAL_NAME: -1, MARTIN: 1}

    # Handed on once more, and then to nobody: always the owner now, counted once.
    assign_matter(matter=responsibility_world.promoted_named, owner=world.sandra, actor=world.head)
    after = _split(SPLITS[0], reporting_context(world.head))
    assert _moved(before[0][SPLITS[0]], after) == {HISTORICAL_NAME: -1, SANDRA: 1}
    assign_matter(matter=responsibility_world.promoted_named, owner=None, actor=world.head)
    after = _split(SPLITS[0], reporting_context(world.head))
    assert _moved(before[0][SPLITS[0]], after) == {HISTORICAL_NAME: -1, "Määramata": 1}


@pytest.mark.parametrize(
    "provenance",
    [
        {"operation": "backfill_legacy_owners"},
        {"provenance_source": "LOVABLE_SYNC"},
        {"provenance": {"source": "import"}},
    ],
)
def test_an_owner_a_batch_filled_in_leaves_the_registers_name(
    world, responsibility_world, reporting_context, provenance
):
    before = _split(SPLITS[0], reporting_context(world.head))
    assign_matter(
        matter=responsibility_world.promoted_named,
        owner=world.martin,
        actor=world.head,
        provenance=provenance,
    )
    assert _split(SPLITS[0], reporting_context(world.head)) == before


def test_an_archive_letter_follows_the_hand_over(world, archive_world, reporting_context):
    matter = Matter.objects.get(
        pk=OpinionArchiveMatterLink.objects.filter(matter__owner=world.martin)
        .values_list("matter_id", flat=True)
        .first()
    )
    _register_state(matter, year=2024, owner_cell=HISTORICAL_NAME, currency="CURRENT")
    split = keys.OPINION_ARCHIVE_LINKED_BY_RESPONSIBILITY
    table = keys.OPINION_ARCHIVE_LINKED_BY_MONTH_RESPONSIBILITY
    context = reporting_context(world.head)
    assert (_split(split, context)[HISTORICAL_NAME], MARTIN in _split(split, context)) == (1, False)

    guest = type(world.martin).objects.create_user(
        upn="uus.vastutaja@example.test", display_name="Uus Vastutaja", role=world.martin.role
    )
    assign_matter(matter=matter, owner=guest, actor=world.head)

    context = reporting_context(world.head)
    for counts in (_split(split, context), _columns(table, context)):
        assert counts["Uus Vastutaja"] == 1
        assert HISTORICAL_NAME not in counts


def test_every_number_agrees_with_the_list_it_opens_after_a_hand_over(
    client, world, responsibility_world, reporting_context
):
    """A person's row that opens a list counts the owner now, and so does the list."""

    def listed(url: str) -> int:
        return client.get(url).context["total"]

    client.force_login(world.head)
    matter = responsibility_world.promoted_named
    before = _split(keys.MATTERS_BY_OWNER, reporting_context(world.head))

    assign_matter(matter=matter, owner=world.martin, actor=world.head)

    # The split by the register's name: the whole population opens, no single person's row does.
    context = reporting_context(world.head)
    for key in SPLITS:
        result = compute(key, context)
        assert sum(segment.value for segment in result.segments) == result.value
        assert listed(result.drillthrough_url) == result.value
        assert {segment.url for segment in result.segments} == {""}
    year = compute(keys.MATTERS_BY_YEAR_AND_RESPONSIBILITY, context)
    assert year.matrix is not None
    assert {cell.url for row in year.matrix.rows for cell in row.cells} == {""}

    # The split by owner: every row opens exactly its own Teemad.
    owners = compute(keys.MATTERS_BY_OWNER, context)
    assert sum(_moved(before, _split(keys.MATTERS_BY_OWNER, context)).values()) == 0
    assert _moved(before, _split(keys.MATTERS_BY_OWNER, context))
    for segment in owners.segments:
        assert listed(segment.url) == segment.value, segment.label

    # Statistika narrowed to the new owner: the figure and its list hold the Teema.
    narrowed = compute(SPLITS[1], reporting_context(world.head, owner_id=world.martin.pk))
    assert f"vastutaja={world.martin.pk}" in narrowed.drillthrough_url
    response = client.get(narrowed.drillthrough_url)
    assert response.context["total"] == narrowed.value
    assert matter.title in response.content.decode()


def test_the_versions_moved_with_the_meaning() -> None:
    for key in (
        *SPLITS,
        keys.MATTERS_BY_YEAR_AND_RESPONSIBILITY,
        keys.OPINION_ARCHIVE_LINKED_BY_RESPONSIBILITY,
        keys.OPINION_ARCHIVE_LINKED_BY_MONTH_RESPONSIBILITY,
    ):
        assert keys.definition(key).version == 2
