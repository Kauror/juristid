"""The integrity check notices a row missing any of its four word lists."""

from __future__ import annotations

import pytest

from app.search.management.commands.check_search_integrity import build_report
from app.search.models import SearchDocument
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "column", ["search_estonian", "search_simple", "search_title", "search_folded"]
)
def test_each_word_list_is_checked(column) -> None:
    from app.search.indexing import refresh_matter

    refresh_matter(factories.MatterFactory(title="Näidis"))
    assert not _missing()
    SearchDocument.objects.update(**{column: None})
    assert _missing()


def _missing() -> bool:
    return any(finding.label == "Otsinguvektorid" for finding in build_report().findings)
