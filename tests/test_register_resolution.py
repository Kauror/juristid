"""Turning a register cell into a person, an institution or a stage — or into nothing.

`app/legacy_import/resolution.py` is a pure decision about one string and what
the database already holds: an exact, unambiguous match, or no answer. The
imports that still run ask it, and so does everything that reads an owner or an
addressee out of a stored register row.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.accounts.models import User
from app.legacy_import.resolution import (
    METHOD_EXACT,
    METHOD_GIVEN_NAME,
    METHOD_MAPPING,
    KnownPeople,
    MappingFileError,
    MappingTables,
    resolve_organisation,
    resolve_owner,
    resolve_status,
)
from app.organisations.models import Organisation, OrganisationType
from app.workflow.models import StageVocabulary
from tests import factories

pytestmark = pytest.mark.django_db


def people(*users) -> KnownPeople:
    return KnownPeople.of(list(users))


def resolve(value: str, *users, mappings: MappingTables | None = None):
    return resolve_owner(value, mappings or MappingTables.empty(), people(*users))


# =========================================================================
# The resolution hierarchy
# =========================================================================


def test_the_whole_display_name_resolves() -> None:
    alex = factories.UserFactory(display_name="Alex Example")
    resolution = resolve("Alex Example", alex)
    assert resolution.value == alex
    assert resolution.method == METHOD_EXACT


def test_the_whole_display_name_resolves_through_casing_and_spacing() -> None:
    """Normalisation may change spelling. It may not change identity."""
    alex = factories.UserFactory(display_name="Alex Example")
    assert resolve("  alex   EXAMPLE ", alex).value == alex


def test_a_lone_given_name_resolves_when_only_one_person_carries_it() -> None:
    """The bug this stage exists to fix.

    The register writes a first name; an account holds a full one. Comparing
    the two for equality meant the commonest shape in the column matched
    nothing at all.
    """
    alex = factories.UserFactory(display_name="Alex Example")
    maria = factories.UserFactory(display_name="Maria Example")
    resolution = resolve("Alex", alex, maria)
    assert resolution.value == alex
    assert resolution.method == METHOD_GIVEN_NAME


def test_two_people_whose_names_begin_alike_are_ambiguous() -> None:
    first = factories.UserFactory(display_name="Alex Example")
    second = factories.UserFactory(display_name="Alex Sample")
    resolution = resolve("Alex", first, second)
    assert resolution.value is None
    assert resolution.needs_mapping


def test_a_departed_colleague_still_resolves_in_history() -> None:
    """Historical ownership may legitimately name somebody who has left."""
    former = factories.UserFactory(display_name="Kadri Endine", is_active=False)
    resolution = resolve("Kadri", former)
    assert resolution.value == former
    assert resolution.method == METHOD_GIVEN_NAME


def test_a_departed_duplicate_makes_a_present_colleague_ambiguous() -> None:
    """Ambiguity is judged against everyone, not only the active half.

    Looking at active users alone would turn an unsafe match into a confident
    one, and quietly hand a departed colleague's decade of files to whoever
    happens to share their first name.
    """
    current = factories.UserFactory(display_name="Kadri Praegune")
    former = factories.UserFactory(display_name="Kadri Endine", is_active=False)
    assert resolve("Kadri", current, former).value is None


@pytest.mark.parametrize(
    "cell", ["Alex, Maria", "Alex / Maria", "Alex; Maria", "Alex ja Maria", "Alex & Maria"]
)
def test_a_cell_naming_two_people_is_never_resolved_to_one(cell: str) -> None:
    alex = factories.UserFactory(display_name="Alex Example")
    maria = factories.UserFactory(display_name="Maria Example")
    resolution = resolve(cell, alex, maria)
    assert resolution.value is None, "shared responsibility is not one person's work"
    assert resolution.needs_mapping


def test_an_unknown_name_resolves_to_nothing_and_creates_nobody() -> None:
    alex = factories.UserFactory(display_name="Alex Example")
    before = User.objects.count()
    assert resolve("Keegi Tundmatu", alex).value is None
    assert User.objects.count() == before


def test_a_reviewed_mapping_outranks_everything_including_a_shared_cell() -> None:
    alex = factories.UserFactory(display_name="Alex Example", upn="alex@example.invalid")
    maria = factories.UserFactory(display_name="Maria Example")
    tables = MappingTables(owners={"alex, maria": "alex@example.invalid"})
    resolution = resolve("Alex, Maria", alex, maria, mappings=tables)
    assert resolution.value == alex
    assert resolution.method == METHOD_MAPPING


def test_a_mapping_at_a_user_who_does_not_exist_fails_loudly() -> None:
    """A typo must fail, or it looks like the mapping simply had no effect."""
    alex = factories.UserFactory(display_name="Alex Example")
    tables = MappingTables(owners={"alex": "nobody@example.invalid"})
    with pytest.raises(MappingFileError):
        resolve("Alex", alex, mappings=tables)


def test_a_full_name_that_matches_nobody_is_not_decomposed_into_a_given_name() -> None:
    """``Sandra Teistmoodi`` is a different person, not a longer way of writing Sandra.

    The sharp case, and the reason this is worth its own test: the *first
    token* names somebody real. A resolver that fell back to given-name
    matching whenever the whole name missed would hand this row to Sandra
    Näidis, and the audit would record a confident `given_name` match with
    nothing to say it had guessed. A name with a space in it is a full name.
    """
    sandra = factories.UserFactory(display_name="Sandra Näidis")
    resolution = resolve("Sandra Teistmoodi", sandra)
    assert resolution.value is None
    assert resolution.needs_mapping


def test_an_inactive_person_is_not_offered_as_a_current_owner() -> None:
    """The other half of the departed-colleague rule.

    Resolvable in history, absent from the choices. Stage 2F is what makes
    this load-bearing: until the resolver started naming inactive users, no
    departed colleague could become an owner at all, so nothing tested that
    they stay out of the controls for handing out *new* work.

    Asserted against ``assignable_business_users()`` — the one selector every
    owner control is built from — rather than against one form, because the
    rule belongs to this stage and which widget renders it belongs to another.

    That selector used to be ``app.matters.forms.active_users``, which offered
    every active account. It is now the department-worker rule the persona list
    also reads, which is a strictly narrower population: an inactive colleague
    was excluded before and is excluded now, and this case goes on saying so
    (app/accounts/selectors.py, docs/adr/0036).
    """
    from app.accounts.selectors import assignable_business_users

    former = factories.UserFactory(display_name="Kadri Endine", is_active=False)
    current = factories.UserFactory(display_name="Ireen Näidis")

    offered = set(assignable_business_users())
    assert current in offered
    assert former not in offered
    # And still resolvable as a historical owner, which is the whole point.
    assert resolve("Kadri", former).value == former


# =========================================================================
# Institutions
# =========================================================================


def test_no_organisation_is_ever_created_from_a_spelling_variant() -> None:
    before = Organisation.objects.count()
    resolution = resolve_organisation("Täiesti Tundmatu Asutus", MappingTables.empty())
    assert resolution.value is None
    assert Organisation.objects.count() == before


def test_a_reviewed_alias_resolves_where_similarity_must_not() -> None:
    """An alias is a person's recorded decision, which is the evidence
    similarity matching lacks."""
    ministry = Organisation.objects.create(
        name="Majandus- ja Kommunikatsiooniministeerium",
        organisation_type=OrganisationType.MINISTRY,
    )
    ministry.aliases.create(alias="MKM", alias_type="ABBREVIATION")

    assert resolve_organisation("MKM", MappingTables.empty()).value == ministry


def test_a_mapping_file_supplies_answers_the_code_refuses_to_guess(tmp_path: Path) -> None:
    kadri = factories.UserFactory(display_name="Kadri", upn="kadri@example.invalid")
    ministry = Organisation.objects.create(
        name="Näidisministeerium", organisation_type=OrganisationType.MINISTRY
    )
    path = tmp_path / "mapping.toml"
    path.write_text(
        "[owners]\n"
        '"Keegi Tundmatu" = "kadri@example.invalid"\n'
        "\n[organisations]\n"
        '"Tundmatu Näidisasutus" = "Näidisministeerium"\n',
        encoding="utf-8",
    )
    mappings = MappingTables.load(path)

    assert resolve("Keegi Tundmatu", kadri, mappings=mappings).value == kadri
    assert resolve_organisation("Tundmatu Näidisasutus", mappings).value == ministry


def test_a_mapping_at_an_organisation_that_does_not_exist_fails_loudly() -> None:
    mappings = MappingTables(organisations={"mkm": "Puuduv asutus"})
    with pytest.raises(MappingFileError):
        resolve_organisation("MKM", mappings)


# =========================================================================
# `Hetkeseis`
# =========================================================================


def test_an_unknown_status_picks_no_stage_and_grows_no_vocabulary() -> None:
    before = set(StageVocabulary.objects.values_list("key", flat=True))
    resolution = resolve_status("Riigikogus 2. lugemisel", "2024")
    assert not resolution.resolved
    assert resolution.stage is None and resolution.disposition == ""
    assert resolution.raw_label == "Riigikogus 2. lugemisel"
    assert set(StageVocabulary.objects.values_list("key", flat=True)) == before


def test_a_closure_label_is_a_disposition_and_not_a_stage() -> None:
    resolution = resolve_status("rohkem pole tegevusi plaanis", "2025")
    assert resolution.disposition == "MONITORING_STOPPED"


def test_in_force_is_a_stage_and_ends_nothing() -> None:
    """An act entering force does not finish Koda's file."""
    resolution = resolve_status("jõustunud", "2025")
    assert resolution.stage is not None and resolution.stage.key == "in_force"
    assert resolution.disposition == ""
