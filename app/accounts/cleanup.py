"""Old sign-in state, deleted by the nightly ``maintenance`` step (KO 26.12.2026).

One-time links and counters of failed attempts that have been out of use for
`RETENTION_DAYS`. A lockout still in force stays, and so does every account.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from app.accounts.models import AccountCredentialToken, AuthenticationThrottle, SharedGateThrottle

RETENTION_DAYS = 90


def purge_expired(*, now: datetime | None = None, dry_run: bool = False) -> int:
    """Delete what has been out of use past the retention; how many rows went."""
    cutoff = (now or timezone.now()) - timedelta(days=RETENTION_DAYS)
    # A counter made for an attempt that then succeeded has no failure to date it by.
    quiet = Q(quiet_since__lt=cutoff) & (Q(locked_until__isnull=True) | Q(locked_until__lt=cutoff))
    old = [
        AccountCredentialToken.objects.filter(
            Q(expires_at__lt=cutoff) | Q(used_at__lt=cutoff) | Q(invalidated_at__lt=cutoff)
        ),
        *(
            model.objects.alias(quiet_since=Coalesce("last_failure_at", "updated_at")).filter(quiet)
            for model in (SharedGateThrottle, AuthenticationThrottle)
        ),
    ]
    if dry_run:
        return sum(rows.count() for rows in old)
    return sum(int(rows.delete()[0]) for rows in old)
