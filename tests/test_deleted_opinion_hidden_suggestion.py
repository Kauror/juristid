"""An opinion that was hidden from the suggestions and then deleted is gone from there too."""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.core.errors import DomainError
from app.related_materials import engine, services
from app.submissions.enums import SubmissionStatus
from app.submissions.models import Submission
from tests import factories

pytestmark = pytest.mark.django_db


def test_it_is_neither_listed_counted_nor_added(specialist) -> None:
    current = factories.MatterFactory()
    opinion = factories.SubmissionFactory(matter=factories.MatterFactory())
    services.dismiss_related_suggestion(
        matter=current, actor=specialist, candidate_submission=opinion
    )
    profile = engine.build_profile(current, specialist)
    assert engine.hidden_count(profile, specialist) == 1

    Submission.objects.filter(pk=opinion.pk).update(status=SubmissionStatus.REGISTERED_IN_ERROR)

    assert engine.hidden_candidates(profile, specialist) == ([], [])
    assert engine.hidden_count(profile, specialist) == 0
    with pytest.raises(DomainError, match=services.BACKGROUND_SOURCE_GONE):
        services.add_background_submission(matter=current, submission=opinion, actor=specialist)


def test_its_address_no_longer_answers(specialist, client) -> None:
    current = factories.MatterFactory()
    kept = factories.SubmissionFactory(matter=factories.MatterFactory())
    deleted = factories.SubmissionFactory(
        matter=factories.MatterFactory(), status=SubmissionStatus.REGISTERED_IN_ERROR
    )
    client.force_login(specialist)
    address = reverse("related_materials:add_background", args=[current.pk])
    codes = [
        client.post(address, {"liik": "arvamus", "kandidaat": str(opinion.pk)}).status_code
        for opinion in (kept, deleted)
    ]
    assert codes[0] in (200, 302)
    assert codes[1] == 404
