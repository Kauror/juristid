"""Which skipped tests CI accepts, by name and by reason, and nothing else.

A skip reads as green. In CI that made three kinds of gap look like coverage
(ENG-051):

* tests whose condition depended on the thing under test — a control that was
  removed turned its own regression test into a permanent skip;
* tests whose condition depended on the seed — a shape the seeded world never
  had, so the assertion never ran;
* a missing environment variable, which would have skipped the browser gate
  wholesale and reported it green.

So in CI every skip must be one this list names: a test pattern *and* the exact
reason it states. Anything else fails the run, with the tests and their reasons
printed. Local runs keep skipping freely — a laptop without Tesseract or a
running server is not a defect — unless `JURISTID_ENFORCE_EXPECTED_SKIPS=1`.

The list is short on purpose, and each entry says why the skip is legitimate
rather than a gap. Adding to it is a reviewed decision, not a way to go green.
"""

from __future__ import annotations

import fnmatch
import os
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class ExpectedSkip:
    #: `fnmatch` pattern over the node id.
    node: str
    #: The reason, as the skip states it, or its beginning.
    reason_starts_with: str
    #: Why this skip is legitimate — kept beside it so a reviewer can judge it.
    why: str


#: The switch that runs the `historical_migration` tests: set to "1" by the
#: weekly full run only (`.github/workflows/weekly-full.yml` → `ci.yml`), and
#: by hand when somebody wants them locally. Off everywhere else.
HISTORICAL_MIGRATIONS_SWITCH = "JURISTID_HISTORICAL_MIGRATIONS"

#: The reason a `historical_migration` test states when the switch is off.
HISTORICAL_MIGRATION_SKIP_REASON = (
    "historical migration round trip: runs in the weekly full run "
    f"(set {HISTORICAL_MIGRATIONS_SWITCH}=1 to run it here)"
)


def historical_migrations_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Whether this run takes the `historical_migration` tests (W5-05, KO 18.12.2026)."""
    return (os.environ if environ is None else environ).get(HISTORICAL_MIGRATIONS_SWITCH) == "1"


EXPECTED_SKIPS: tuple[ExpectedSkip, ...] = (
    ExpectedSkip(
        node="e2e/*",
        reason_starts_with="the document reading is withdrawn from Uus teema (docs/adr/0088)",
        why=(
            "An optional, switched-off capability. ADR 0088 withdrew the reading from the "
            "lawyer-facing form and kept the capability behind "
            "MATTER_INTAKE_SUGGESTIONS_ENABLED, which is off in every deployment. The "
            "server-side reading is covered by pytest with the flag on "
            "(tests/test_intake_staging.py, READING_ON); these browser scenarios are what "
            "a reinstatement runs against a server started with the flag."
        ),
    ),
    ExpectedSkip(
        node="tests/test_restore_needs_the_dumps_roles.py::test_a_real_dump_names_the_roles_it_grants_to",
        reason_starts_with="pg_dump on PATH is older than the PostgreSQL",
        why=(
            "A client-version skip. The unit shards reach the postgres:18 service with the "
            "runner's own pg_dump (Ubuntu 24.04's, PostgreSQL 16), which refuses a newer "
            "server. The same `dump_roles` parser runs on real PostgreSQL 18 dumps in the "
            "`Backup and restore rehearsal` job — every `juristid-restore.sh` there passes "
            "step 3 («every role the dump names exists in this cluster») — and the four "
            "listing tests beside this one pin it without a client. It runs wherever the "
            "client matches the server."
        ),
    ),
    ExpectedSkip(
        node="tests/test_lovable_observation_collector.py::test_measure_a_register_of_2600_topics",
        reason_starts_with="measurement; set LOVABLE_OBSERVE_PERF=1",
        why=(
            "An opt-in measurement, not a check: it times a synthetic 2,600-topic reading "
            "for the storage and run-time projection in docs/adr/0201 §8. The reading's "
            "behaviour at that size is covered by the collector tests beside it; timing on "
            "a shared runner would only be noise."
        ),
    ),
    ExpectedSkip(
        node="tests/test_lovable_pending_history.py::test_scale_250_teemad_by_30_nights",
        reason_starts_with="scale measurement, run on demand",
        why=(
            "An opt-in measurement, not a check: it times the pending-history read at "
            "250 synchronised Teemad over 30 nights (docs/adr/0202 §6). Its behaviour is "
            "pinned by the two tests beside it — the answers agree with the reference walk "
            "and the query count does not grow with nights; timing on a shared runner "
            "would only be noise."
        ),
    ),
    ExpectedSkip(
        node="tests/test_ai_usage_scale.py::*",
        reason_starts_with="set R98_SCALE=1 to measure",
        why=(
            "An opt-in measurement, not a check: it times the AI ledger at one year, ten times "
            "a year and five years at ten times (docs/adr/0236, «Measured»). What it asks is "
            "pinned in CI by the smaller fixtures beside it (a flat query count, bounded writes "
            "per request, one row under concurrent finalization); timing on a shared runner "
            "would only be noise."
        ),
    ),
    ExpectedSkip(
        node="tests/test_test_isolation.py::*",
        reason_starts_with="symlink creation needs a privilege on Windows",
        why="A platform skip. CI runs on Linux, where it never fires.",
    ),
    ExpectedSkip(
        node="tests/*",
        reason_starts_with=HISTORICAL_MIGRATION_SKIP_REASON,
        why=(
            "A weekly test, not a gap (W5-05; KO 18.12.2026: «the slow tests should run "
            "weekly»). Each one walks the schema back and forth over a migration production "
            "applied long ago — about 750 s of suite time a run. They run every Monday in "
            "the weekly full run, which sets the switch; only tests carrying the "
            "`historical_migration` marker can state this reason, and "
            "tests/test_historical_migration_tests.py holds which tests carry it."
        ),
    ),
)


def enforced() -> bool:
    """Whether unexpected skips fail this run: in GitHub Actions, or on request."""
    return (
        os.environ.get("GITHUB_ACTIONS") == "true"
        or os.environ.get("JURISTID_ENFORCE_EXPECTED_SKIPS") == "1"
    )


def is_expected(node_id: str, reason: str) -> bool:
    return any(
        fnmatch.fnmatchcase(node_id, entry.node) and reason.startswith(entry.reason_starts_with)
        for entry in EXPECTED_SKIPS
    )


def unexpected(skips: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The (node id, reason) pairs no entry accepts."""
    return [(node_id, reason) for node_id, reason in skips if not is_expected(node_id, reason)]


def skip_reason(longrepr: object) -> str:
    """The reason pytest recorded for a skipped report."""
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        message = str(longrepr[2])
    else:
        message = str(longrepr or "")
    return message.removeprefix("Skipped: ")
