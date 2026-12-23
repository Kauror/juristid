"""The whole-database fingerprint helpers the operator-command dry-run tests used.

The Excel register import and cutover commands these tests ran were removed on
23.12.2026 (tag `excel-register-import-last`). `fingerprint` and `changed` stay
because `tests/test_coordinated_qa_2026_11_05.py` imports them.
"""

from __future__ import annotations

from django.db import connection


def fingerprint() -> dict[str, str]:
    """Every table's every row, as one digest per table."""
    digests = {}
    with connection.cursor() as cursor:
        for table in sorted(connection.introspection.table_names()):
            quoted = connection.ops.quote_name(table)
            cursor.execute(
                f"SELECT md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), '')) "  # noqa: S608
                f"FROM {quoted} AS t"
            )
            digests[table] = cursor.fetchone()[0]
    return digests


def changed(before: dict[str, str]) -> list[str]:
    after = fingerprint()
    return sorted(table for table in after if after[table] != before.get(table))
