"""A `Kaasamine` the register import filed: who sees it, and that there is one of it.

The import that wrote these rows is gone and the rows stay. Each is an ordinary
`MatterEngagement` filed as history, with a `RegisterEngagementImport` beside it
naming the mailing or the public page it came from.

Everything here is invented.
"""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from app.core.enums import Visibility
from app.legacy_import.models import OutreachChannel, RegisterEngagementImport
from app.matters.engagement_services import add_engagement
from app.matters.enums import EngagementKind
from app.matters.models import MatterEngagement
from app.search.models import SearchDocument
from tests import factories

pytestmark = pytest.mark.django_db

SOURCES = [
    pytest.param(
        OutreachChannel.EMAIL_CAMPAIGN,
        EngagementKind.EMAIL_CAMPAIGN,
        "https://example.invalid/templates/aaaa-1111/html/",
        id="mailing",
    ),
    pytest.param(
        OutreachChannel.PUBLIC_PAGE,
        EngagementKind.WEB_CALL,
        "https://example.invalid/et/synteetiline-konsultatsioon/",
        id="public-page",
    ),
]


def imported_engagement(matter, channel, kind, source_key) -> MatterEngagement:
    """One imported round and its identity, as the import left them."""
    engagement = add_engagement(
        matter=matter,
        kind=kind,
        title="Mida arvad sünteetilise pakendiseaduse muudatustest?",
        url=source_key,
        lifecycle_tracked=False,
    )
    RegisterEngagementImport.objects.create(
        engagement=engagement,
        matter=matter,
        channel=channel,
        source_key=source_key,
        mapping_sha256="0" * 64,
        created_engagement=True,
    )
    return engagement


@pytest.mark.parametrize(("channel", "kind", "source_key"), SOURCES)
def test_an_imported_engagement_obeys_matter_visibility(channel, kind, source_key, reader):
    """Inherited through the Matter, exactly like a hand-made one.

    The Matter is restricted, which is the only state where the two answers
    could differ. A public page is public; the *pointer* on a restricted file is
    not. Since docs/adr/0181 every internal reader reads it; the perimeter is an
    outsider (ADMINISTRATOR without a grant) and anonymous.
    """
    matter = factories.MatterFactory(visibility=Visibility.RESTRICTED)
    engagement = imported_engagement(matter, channel, kind, source_key)

    assert engagement.visibility_override == ""
    assert engagement.effective_visibility == matter.visibility == Visibility.RESTRICTED
    assert MatterEngagement.objects.visible_to(reader).filter(pk=engagement.pk).exists()
    outsider = factories.AdministratorFactory()
    assert not MatterEngagement.objects.visible_to(outsider).filter(pk=engagement.pk).exists()
    assert not MatterEngagement.objects.visible_to(None).filter(pk=engagement.pk).exists()


@pytest.mark.parametrize(("channel", "kind", "source_key"), SOURCES)
def test_one_source_is_one_engagement_whatever_its_title_became(channel, kind, source_key):
    """Identity is the source's own address, and the database holds it."""
    matter = factories.MatterFactory()
    engagement = imported_engagement(matter, channel, kind, source_key)
    engagement.title = "Inimese parandatud pealkiri"
    engagement.save(update_fields=["title"])

    with pytest.raises(IntegrityError), transaction.atomic():
        imported_engagement(matter, channel, kind, source_key)

    assert MatterEngagement.objects.filter(matter=matter).count() == 1


def test_a_mailing_and_a_public_page_are_two_records():
    """Members were e-mailed *and* anybody could respond through the page."""
    matter = factories.MatterFactory()
    for source in SOURCES:
        imported_engagement(matter, *source.values)

    assert MatterEngagement.objects.filter(matter=matter).count() == 2
    assert RegisterEngagementImport.objects.filter(matter=matter).count() == 2


def test_an_imported_engagement_is_in_the_search_projection():
    matter = factories.MatterFactory()
    engagement = imported_engagement(matter, *SOURCES[0].values)

    assert SearchDocument.objects.filter(matter=matter, engagement=engagement).exists()
