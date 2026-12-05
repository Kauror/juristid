"""TQ-C-02: the Haldus overview counts open OneNote holds without building every item.

`open_counts()` must say exactly what `held_items(...)[2]` says — per category, open
items only, a shared file reopened for a Teema linked after its decision counted
again — and its statement count must not grow with the held corpus.
"""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from app.legacy_import import onenote_coverage as cov
from app.legacy_import.onenote_coverage_models import HoldDecisionKind
from tests import factories
from tests.test_ls2_c_review_holds import REASON, _world
from tests.test_onenote_capture_changes import GUID, T1, build, f, run
from tests.test_onenote_capture_import import register_teema

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _verified_backup_set(onenote_backup_set):
    return onenote_backup_set


def _listed(viewer) -> dict[str, int]:
    return cov.held_items(viewer=viewer)[2]


def _decide(key_prefix: str, decision, admin, viewer) -> None:
    items, _hidden, _counts = cov.held_items(viewer=viewer)
    item = cov.held_item(next(i.key for i in items if i.key.startswith(key_prefix)), viewer=viewer)
    cov.decide_hold(
        item.key,
        actor=admin,
        viewer=viewer,
        decision=decision,
        reason=REASON,
        token=cov.item_token(item),
    )


def test_the_overview_count_is_the_list_count_through_decisions_and_a_reopened_file(
    tmp_path, settings
):
    from tests.admin_session import technical_admin

    world = _world(tmp_path, settings, shared_files=3, restricted_b=True)
    reader, admin = factories.UserFactory(), technical_admin()[0]
    outsider = factories.AdministratorFactory()  # sees no Teema; the count is not per viewer
    assert cov.open_counts() == _listed(reader) == _listed(outsider)
    assert sum(cov.open_counts().values()) == 4  # three shared files + the empty file

    _decide("shared:", HoldDecisionKind.REJECT, admin, reader)
    _decide("import:", HoldDecisionKind.REJECT, admin, reader)
    assert cov.open_counts() == _listed(reader)
    assert sum(cov.open_counts().values()) == 2

    # A Teema linked to the shared page after the decision reopens that file.
    d = register_teema("2026_75")
    settings.REAL_DATA_ALLOWED = True
    files = [
        f("{S" + str(n) + "}", f"jagatud{n}.pdf", T1, data=f"jagatud {n}".encode())
        for n in range(1, 4)
    ]
    run(
        build(
            tmp_path / "c2",
            "cap-2",
            [{"tag": "001", "guid": GUID, "matters": [world["a"], world["b"], d], "files": files}],
        )
    )
    settings.REAL_DATA_ALLOWED = False
    assert cov.open_counts() == _listed(reader)
    assert sum(cov.open_counts().values()) == 3


@pytest.mark.parametrize("shared_files", [1, 6])
def test_the_count_reads_a_fixed_number_of_statements(tmp_path, settings, shared_files):
    _world(tmp_path, settings, shared_files=shared_files)
    with CaptureQueriesContext(connection) as ctx:
        counts = cov.open_counts()
    assert sum(counts.values()) == shared_files + 1
    # Rows, final shared decisions, revisions, final item decisions: no per-item read.
    assert len(ctx.captured_queries) <= 4, [q["sql"][:80] for q in ctx.captured_queries]
