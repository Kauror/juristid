"""Moving the report to another period says how many typed explanations would go."""

from __future__ import annotations

from datetime import date

import pytest

from app.reporting.report_builder.draft import DraftBlock, ReportDraft, review_refresh
from tests import factories

pytestmark = pytest.mark.django_db


def test_a_topics_own_explanation_is_counted_when_its_topic_leaves(department_head):
    leaving, chosen, silent = (factories.MatterFactory() for _ in range(3))
    draft = ReportDraft(
        start=date(2026, 10, 1),
        end=date(2026, 10, 31),
        start_input="1.1.2020",
        end_input="31.1.2020",
        blocks=[
            DraftBlock(matter_id=leaving.pk, text="Minu selgitus."),
            DraftBlock(matter_id=chosen.pk, text="Jääb alles.", manual=True),
            DraftBlock(matter_id=silent.pk),
        ],
    )
    review = review_refresh(draft, department_head)
    assert review is not None
    assert len(review.removed) == 2
    assert review.dropped_texts == 1
