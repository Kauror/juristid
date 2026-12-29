"""The version before «Ootab otsust» still saves proposals on the new schema (ADR 0022).

After a way back it inserts rows without these columns, so the database itself fills them.
"""

from __future__ import annotations

import pytest
from django.db import connection

NEW_COLUMNS = {
    ("ai_helpers_kodaproposal", "look_again"),
    ("ai_helpers_kodaproposal", "second_reading"),
    ("ai_helpers_proposaloutcome", "explanation_edited"),
    ("ai_helpers_proposaloutcome", "proposed_explanation"),
    ("reporting_classificationsuggestion", "ai_reason"),
    ("reporting_classificationsuggestion", "other_area_keys"),
}


@pytest.mark.django_db
def test_each_new_column_is_filled_by_the_database() -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND column_default IS NOT NULL "
            "AND table_name IN ('ai_helpers_kodaproposal', 'ai_helpers_proposaloutcome', "
            "'reporting_classificationsuggestion')"
        )
        filled = {tuple(row) for row in cursor.fetchall()}
    assert filled >= NEW_COLUMNS
