"""Import applies lock Matters the way interactive writers do (AUD-043).

The canonical discipline (`app.matters.locks`, docs/adr/0109–0111): Matter
first, `FOR NO KEY UPDATE`, several Matters in ascending id, and only the
Matters the operation names. The import applies once took `FOR UPDATE`, in sheet
order, one at a time as the loop reached them. Asserted here on the statements
themselves, over the applies that remain:

* every Matter lock an apply takes is `FOR NO KEY UPDATE`;
* a batch's Matters are locked ascending — the register cutover's before
  anything is written;
* the policy-area apply locks the Matters its plan names and no other.

The behaviour that matters to a lawyer — a child row inserted on a Matter the
apply holds does not wait for the apply — is in
`tests/test_import_lock_concurrency.py`, which needs real transactions.
"""

from __future__ import annotations

import re
import uuid

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from app.legacy_import.final_cutover import apply_cutover_plan, build_cutover_plan
from app.legacy_import.onenote_policy_areas import apply_policy_area_plan, build_policy_area_plan
from tests import factories
from tests.synthetic_cutover import FINAL_SNAPSHOT, approve_snapshot, build_world
from tests.test_onenote_policy_area_enrichment import TAX_SECTION, _area, _link, _page

pytestmark = pytest.mark.django_db

_UUID = re.compile(r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}")


def _matter_locks(queries) -> list[tuple[str, uuid.UUID]]:
    """(lock clause, Matter id) for every locking read of `matters_matter`."""
    locks = []
    for query in queries:
        sql = query["sql"]
        if "FOR " not in sql or 'FROM "matters_matter"' not in sql:
            continue
        clause = "FOR NO KEY UPDATE" if "FOR NO KEY UPDATE" in sql else "FOR UPDATE"
        where = sql.split("WHERE", 1)[1] if "WHERE" in sql else ""
        found = _UUID.search(where.lower())
        locks.append((clause, uuid.UUID(found.group(0)) if found else None))
    return locks


def _first_write(queries) -> int:
    for index, query in enumerate(queries):
        if query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            return index
    return len(queries)


def test_the_register_cutover_locks_its_matters_ascending_before_writing(monkeypatch) -> None:
    approve_snapshot(monkeypatch, sha256=FINAL_SNAPSHOT)
    build_world()
    plan = build_cutover_plan(snapshot_sha256=FINAL_SNAPSHOT)

    with CaptureQueriesContext(connection) as captured:
        apply_cutover_plan(plan)

    queries = list(captured.captured_queries)
    locks = _matter_locks(queries)
    assert locks and {clause for clause, _ in locks} == {"FOR NO KEY UPDATE"}
    before_writing = [pk for _, pk in _matter_locks(queries[: _first_write(queries)])]
    batch = list(dict.fromkeys(before_writing))
    assert len(batch) > 1
    assert batch == sorted(batch)
    assert {pk for _, pk in locks} == set(batch), "a Matter was first locked after a write"


def test_the_policy_area_apply_locks_only_the_matters_its_plan_names() -> None:
    _area(TAX_SECTION, "maksundus")
    named = [factories.MatterFactory() for _ in range(3)]
    for index, matter in enumerate(named):
        _link(matter, _page(key=f"a{index}", section=TAX_SECTION))
    unrelated = factories.MatterFactory()
    plan = build_policy_area_plan()

    with CaptureQueriesContext(connection) as captured:
        apply_policy_area_plan(plan, expect_plan_sha256=plan.digest)

    locks = _matter_locks(captured.captured_queries)
    assert locks and {clause for clause, _ in locks} == {"FOR NO KEY UPDATE"}
    locked = list(dict.fromkeys(pk for _, pk in locks))
    assert locked == sorted(uuid.UUID(str(matter.pk)) for matter in named)
    assert uuid.UUID(str(unrelated.pk)) not in locked
