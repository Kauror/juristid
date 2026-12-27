"""One answer and one more file read in the singular."""

from __future__ import annotations

import pytest
from django.utils import timezone

from app.matters.enums import EngagementKind
from app.matters.models import EngagementSurveyStat, MatterEngagement
from app.matters.timeline import engagement_milestone
from tests import factories
from tests import test_teema_kaik_accordion as accordion
from tests.test_kaik_file_rows import _filed, _row_with
from tests.test_teema_kaik_accordion import _teema

kaik_file = accordion.kaik_file

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("completed", "words"),
    [
        (0, "Küsimustikus 0 vastust, seisuga "),
        (1, "Küsimustikus 1 vastus, seisuga "),
        (2, "Küsimustikus 2 vastust, seisuga "),
    ],
)
def test_the_questionnaire_count_agrees_with_its_number(settings, completed, words):
    settings.LIMESURVEY_HOSTS = ("koda.limesurvey.net",)
    engagement = MatterEngagement.objects.create(
        matter=factories.MatterFactory(),
        kind=EngagementKind.OTHER,
        title="Küsitlus",
        alchemer_url="https://koda.limesurvey.net/111111",
    )
    EngagementSurveyStat.objects.create(
        engagement=engagement, survey_id=111111, completed=completed, read_at=timezone.now()
    )
    assert words in engagement_milestone(engagement).sub


@pytest.mark.parametrize(("extra", "words"), [(1, "+ 1 muu"), (2, "+ 2 muud")])
def test_the_files_beyond_the_first_agree_with_their_number(
    signed_in, kaik_file, capture_evidence, extra, words
):
    _filed(kaik_file, capture_evidence, "kaaskiri.pdf", *(f"lisa-{n}.pdf" for n in range(extra)))
    row = _row_with(signed_in.get(_teema(kaik_file)).content.decode(), "kaaskiri.pdf")
    _first, more = row.find("uxtl__filegist")
    assert more.text() == words
