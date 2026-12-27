"""Attaching an archive letter's addressee once the reference data knows it.

`resolve_archive_recipients` reads the raw recipient an archive letter was filed with and
adds the addressee to the opinion that already exists. It never creates an Organisation or a
Submission, and it writes only a reviewed pass (docs/adr/0184).
"""

from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from app.legacy_import.opinion_archive import OpinionSubmissionImport
from app.legacy_import.opinion_enums import RecipientBasis
from app.matters.models import Matter
from app.submissions.models import Submission, SubmissionRecipient
from tests import factories
from tests import synthetic_opinions as syn
from tests.opinion_archive_rows import filed_letter

pytestmark = pytest.mark.django_db


@pytest.fixture
def filed(evidence_root):
    def file():
        return filed_letter(
            syn.opinion(date="2024-04-10", recipient="Näidisministeerium", title="Arvamus"),
            matter=factories.ArchiveMatterFactory(),
            recipient_raw="Näidisministeerium",
        )

    return file


def test_resolution_is_retryable_once_the_reference_data_improves(filed):
    from app.legacy_import.opinion_recipients import resolve_recipients

    filed()

    dry = resolve_recipients()
    assert dry.examined == 1
    assert dry.resolved == 0
    assert dry.unresolved_values == {"Näidisministeerium": 1}
    assert SubmissionRecipient.objects.count() == 0

    factories.OrganisationFactory(name="Näidisministeerium")

    report = resolve_recipients(apply=True)
    assert report.resolved == 1
    assert SubmissionRecipient.objects.count() == 1

    imported = OpinionSubmissionImport.objects.get()
    # Neither moves. `recipient_basis` says where the *string* came from, and
    # resolving it later does not change that; whether it resolved is answered
    # by the SubmissionRecipient now existing beside it.
    assert imported.recipient_raw == "Näidisministeerium"
    assert imported.recipient_basis == RecipientBasis.EXCEL_ADDRESSEE


def test_a_second_resolution_pass_is_a_no_op(filed):
    from app.legacy_import.opinion_recipients import resolve_recipients

    filed()
    factories.OrganisationFactory(name="Näidisministeerium")
    resolve_recipients(apply=True)

    again = resolve_recipients(apply=True)

    assert again.resolved == 0
    assert again.already_attached == 1
    assert SubmissionRecipient.objects.count() == 1


def test_resolution_never_creates_an_organisation(filed):
    from app.legacy_import.opinion_recipients import resolve_recipients
    from app.organisations.models import Organisation

    filed()

    before = Organisation.objects.count()
    resolve_recipients(apply=True)

    assert Organisation.objects.count() == before
    assert SubmissionRecipient.objects.count() == 0


def test_resolution_never_creates_a_submission(filed):
    from app.legacy_import.opinion_recipients import resolve_recipients

    filed()
    factories.OrganisationFactory(name="Näidisministeerium")

    before = Submission.objects.count()
    resolve_recipients(apply=True)

    assert Submission.objects.count() == before


def test_the_backfill_command_writes_nothing_without_apply(filed):
    filed()
    factories.OrganisationFactory(name="Näidisministeerium")

    out = StringIO()
    call_command("resolve_archive_recipients", stdout=out)

    assert SubmissionRecipient.objects.count() == 0
    assert "andmebaasi ei kirjutatud" in out.getvalue()


def test_the_backfill_command_lists_the_blocking_values(filed):
    """The report is the operator's work list, not a count of failures."""
    filed()

    out = StringIO()
    call_command("resolve_archive_recipients", stdout=out)

    assert "Näidisministeerium" in out.getvalue()


# -- the backfill command writes only a reviewed pass (docs/adr/0184) ---------


def _recipients(*extra: str) -> str:
    out = StringIO()
    call_command("resolve_archive_recipients", *extra, stdout=out)
    return out.getvalue()


def _recipient_digest(*extra: str) -> str:
    line = next(line for line in _recipients(*extra).splitlines() if "plan sha256" in line)
    return line.split()[-1]


def test_the_backfill_apply_needs_the_reviewed_plan_digest(filed):
    filed()
    factories.OrganisationFactory(name="Näidisministeerium")

    with pytest.raises(CommandError, match="needs --expect-plan-sha256"):
        _recipients("--apply")
    assert SubmissionRecipient.objects.count() == 0

    digest = _recipient_digest()
    out = _recipients("--apply", "--expect-plan-sha256", digest)
    assert f"plan-sha256 {digest}" in out
    assert SubmissionRecipient.objects.count() == 1


def test_a_backfill_pass_that_changed_since_review_is_refused(filed):
    """Reviewed with nothing to attach; an Organisation appears; the old approval is void."""
    filed()
    reviewed = _recipient_digest()
    factories.OrganisationFactory(name="Näidisministeerium")

    with pytest.raises(CommandError, match="changed since it was approved"):
        _recipients("--apply", "--expect-plan-sha256", reviewed)
    assert SubmissionRecipient.objects.count() == 0


def test_an_alias_file_edited_after_review_is_refused(filed, tmp_path):
    filed()
    factories.OrganisationFactory(name="Näidisamet")
    mapping = tmp_path / "aliases.toml"
    mapping.write_text('[organisations]\n"Näidisministeerium" = "Näidisamet"\n', "utf-8")
    reviewed = _recipient_digest("--mappings", str(mapping))

    mapping.write_text('[organisations]\n"Näidisministeerium" = "Näidisamet"\n# x\n', "utf-8")
    with pytest.raises(CommandError, match="changed since it was approved"):
        _recipients("--mappings", str(mapping), "--apply", "--expect-plan-sha256", reviewed)
    assert SubmissionRecipient.objects.count() == 0


def test_no_matter_field_is_touched_by_a_recipient_backfill(filed):
    from app.legacy_import.opinion_recipients import resolve_recipients

    matter = filed().submission.matter
    factories.OrganisationFactory(name="Näidisministeerium")
    before = Matter.objects.get(pk=matter.pk).updated_at

    resolve_recipients(apply=True)

    assert Matter.objects.get(pk=matter.pk).updated_at == before
