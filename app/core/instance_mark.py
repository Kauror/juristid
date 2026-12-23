"""A database that says itself that it is a test copy (docs/adr/0271 §7).

`JURISTID_INSTANCE_ROLE` is a line in a file, and the dangerous mistake is the forgotten
one: a copy of the live data started without it would act as the live instance. So the job
that restores live data onto a test server also writes one row into that copy, before
anything starts on it. A process whose setting does not say `test` then refuses a database
that does (`juristid.E064`, and `require_not_a_test_copy` in the commands that start
without the database checks).

A row in a table, not a database setting: a dump carries it, so a backup of the test copy
is still a test copy wherever it is restored.
"""

from __future__ import annotations

from django.core.management.base import CommandError
from django.db import connection, transaction
from django.utils import timezone

from app.core import outbound
from app.core.models import InstanceMark

REFUSAL = "This database is marked as a test copy, and JURISTID_INSTANCE_ROLE does not say `test`."


def is_marked_test() -> bool:
    """Whether the database says it is a test copy.

    No table means a schema from before the mark, and a role that may not read the table is
    the write gateway's: neither can say, and `web` beside them does.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT CASE WHEN to_regclass(%s) IS NULL THEN false "
            "ELSE has_table_privilege(to_regclass(%s), 'SELECT') END",
            [InstanceMark._meta.db_table, InstanceMark._meta.db_table],
        )
        if not cursor.fetchone()[0]:
            return False
    return InstanceMark.objects.filter(role=outbound.TEST).exists()


def is_misplaced() -> bool:
    """A test copy under a process that does not know it is one."""
    return outbound.instance_role() != outbound.TEST and is_marked_test()


def require_not_a_test_copy() -> None:
    """For a command that reaches outside and starts without the database checks."""
    if is_misplaced():
        raise CommandError(REFUSAL)


def mark_test() -> bool:
    """Mark this database as a test copy; whether it was not one already.

    Only where the setting already says `test`: run on the live instance by mistake, it would
    stop the live site at its next start. There is no way back here on purpose.
    """
    if outbound.instance_role() != outbound.TEST:
        raise CommandError(
            "Only an instance with JURISTID_INSTANCE_ROLE=test marks its database as a test copy."
        )
    with transaction.atomic():
        _row, created = InstanceMark.objects.get_or_create(
            pk=1, defaults={"role": outbound.TEST, "marked_at": timezone.now()}
        )
    return created
