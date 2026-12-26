"""Child records are found by an organisation's short and earlier names."""

from __future__ import annotations

import io

import pytest
from django.core.management import CommandError, call_command

from app.matters.models import MatterExternalPosition
from app.organisations.models import OrganisationAlias
from app.search.child_indexing import (
    _entry_values,
    _position_values,
    indexable_entries,
    indexable_positions,
)
from app.search.models import SearchRebuildDebt
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture
def ministry(db):
    organisation = factories.OrganisationFactory(name="Näidisministeerium")
    OrganisationAlias.objects.create(organisation=organisation, alias="NÄMI")
    return organisation


def test_feedback_and_entries_carry_the_organisation_s_short_name(ministry, specialist) -> None:
    matter = factories.MatterFactory()
    entry = factories.EntryFactory(matter=matter, organisation=ministry, author=specialist)
    position = MatterExternalPosition.objects.create(
        matter=matter,
        organisation=ministry,
        provenance="RECEIVED",
        summary="Toetame.",
        created_by=specialist,
    )
    for values in (
        _entry_values(indexable_entries().get(pk=entry.pk), None),
        _position_values(indexable_positions().get(pk=position.pk), None),
    ):
        assert "NÄMI" in values["alias_text"]
        assert "Näidisministeerium" in values["alias_text"]


@pytest.mark.parametrize("update_fields", [None, ["predecessor"], ["predecessor_id"]])
def test_linking_a_predecessor_owes_a_rebuild(ministry, update_fields) -> None:
    earlier = factories.OrganisationFactory(name="Varasem amet")
    SearchRebuildDebt.objects.all().delete()
    ministry.save()
    assert not SearchRebuildDebt.objects.exists()
    ministry.predecessor = earlier
    ministry.save(update_fields=update_fields)
    assert SearchRebuildDebt.objects.exists()


def test_the_refresh_command_takes_both_kinds_of_reference() -> None:
    factories.MatterFactory(native_reference_year=2026, native_reference_number=1)
    out = io.StringIO()
    call_command("refresh_matter_search", "J-2026-001", stdout=out)
    assert "Refreshed 1 matters" in out.getvalue()
    with pytest.raises(CommandError):
        call_command("refresh_matter_search", "midagi", stdout=out)
