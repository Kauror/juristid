"""Used one-time marks of saved forms, deleted by the nightly ``maintenance`` step.

`MatterSaveOnce` stops one drawn form from being saved twice (docs/adr/0135). A form nobody
has sent again for `RETENTION_DAYS` will not be: the mark holds nothing else.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.utils import timezone

from app.matters.models import MatterSaveOnce

RETENTION_DAYS = 90


def purge_expired(*, now: datetime | None = None, dry_run: bool = False) -> int:
    """Delete the marks used longer ago than the retention; how many went."""
    cutoff = (now or timezone.now()) - timedelta(days=RETENTION_DAYS)
    old = MatterSaveOnce.objects.filter(created_at__lt=cutoff)
    return old.count() if dry_run else int(old.delete()[0])
