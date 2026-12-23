"""The database-free guard tests: seconds to run, and each has caught a real defect.

One list, read in three places:

* the FAST tier runs it on every draft (`ci_focused_selection.ALWAYS`);
* the FULL tier's preflight runs it before the expensive jobs start
  (`.github/workflows/ci.yml`, "Guard tests");
* `scripts/check_before_push.py` runs it on a laptop.

Why the preflight too. Between 14 and 22 December 2026 the FULL tier failed 94
times, and 54 of those rounds belonged to pull requests that had never been
drafts, so the FAST tier never saw them; 15 rounds failed on a file of this
list. A guard that fails in a shard is found after some fifteen minutes and
120 runner-minutes; the same guard in the preflight is found in three, and the
shards never start.

**Nothing here decides what FULL proves.** The shards still partition the whole
collection (ci_sharding.py) and run every one of these files again; the
preflight is not a required check. Adding a file here makes a failure earlier,
never a suite smaller.

A file belongs here only if it needs no database, no OCR runtime and no
browser, and runs in seconds: the preflight has none of the three, and
`tests/test_ci_tiers.py` holds the list to files that exist.

    python3 ci_guard_tests.py        # one path per line, for `mapfile`

Standard library only, so it runs on the bare runner before `uv` exists.
"""

from __future__ import annotations

import sys

GUARD_TESTS: tuple[str, ...] = (
    "tests/test_ui_contract.py",
    "tests/test_templates.py",
    "tests/test_era_contracts.py",
    "tests/test_reporting_contract.py",
    "tests/test_runtime_safety.py",
    "tests/test_repository_data_safety.py",
    "tests/test_architecture_decisions.py",
    "tests/test_negative_tests_name_their_refusal.py",
    "tests/test_e2e_contracts.py",
    # The Lovable contract suite's cheap invariants (QA audit 2026-11-11 §D.4):
    # the oracle's independence (I-6), synthetic data only (I-7), the read-only
    # transport (LC-R1) and Lovable's vocabulary coverage (LC-V1). The rest of
    # `tests/lovable_contract/` needs PostgreSQL and runs in FULL.
    "tests/lovable_contract/test_contract_invariants.py",
    "tests/lovable_contract/test_vocabulary_coverage.py",
    # Added 22.12.2026 from the failed FULL rounds of 14-22.12: a setting added
    # without regenerating its inventory failed six rounds, and an import of
    # the «Küsi andmetelt» add-on from outside it failed two.
    "tests/test_settings_inventory.py",
    "tests/test_stats_chat_boundary.py",
    # The apps' mutual imports may shrink and may not grow.
    "tests/test_app_dependency_ratchet.py",
    # A new way out of the application, which a test instance must close (ADR 0271).
    "tests/test_outbound_doors.py",
)


def main() -> int:
    # Bytes, so the lines end in a bare newline on Windows too and `mapfile`
    # in Git Bash reads the same paths the runner does.
    sys.stdout.buffer.write("".join(f"{path}\n" for path in GUARD_TESTS).encode())
    return 0


if __name__ == "__main__":
    sys.exit(main())
