"""Old connection state, deleted by the nightly ``maintenance`` step (KO 26.12.2026).

Links, codes, tokens and counters that have been out of use for `RETENTION_DAYS`. What says
who was given access, and when, is never touched: the grant, its authenticator and every
`McpAccessEvent`.

A connection's tokens go together and only when the whole connection has ended: while one of
them could still be used, a spent one is what tells that somebody presents it again
(`app.mcp_access.services`). The code a connection began with stays as long as its tokens.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from app.mcp_access.models import (
    McpAccessGrant,
    McpAuthorizationCode,
    McpAuthorizeThrottle,
    McpEnrolmentLink,
    McpToken,
)

RETENTION_DAYS = 90


def _expired(cutoff: datetime) -> tuple[Any, Any, Any]:
    """The links, the codes and the tokens that were over before ``cutoff``."""
    over = Q(expires_at__lt=cutoff) | Q(revoked_at__lt=cutoff)
    in_use = McpToken.objects.filter(family_id=OuterRef("family_id")).exclude(over)
    return (
        McpEnrolmentLink.objects.filter(
            Q(expires_at__lt=cutoff) | Q(used_at__lt=cutoff) | Q(invalidated_at__lt=cutoff)
        ),
        McpAuthorizationCode.objects.filter(
            Q(expires_at__lt=cutoff) | Q(used_at__lt=cutoff), ~Exists(in_use)
        ),
        McpToken.objects.filter(~Exists(in_use)),
    )


def purge_expired(*, now: datetime | None = None, dry_run: bool = False) -> int:
    """Delete what has been out of use past the retention; how many rows went."""
    cutoff = (now or timezone.now()) - timedelta(days=RETENTION_DAYS)
    throttles = McpAuthorizeThrottle.objects.filter(window_started_at__lt=cutoff)
    kinds = _expired(cutoff)
    if dry_run:
        return throttles.count() + sum(rows.count() for rows in kinds)
    deleted = int(throttles.delete()[0])
    grants = {pk for rows in kinds for pk in rows.values_list("grant_id", flat=True).distinct()}
    for grant_id in sorted(grants):
        deleted += _purge_grant(grant_id, cutoff)
    return deleted


@transaction.atomic
def _purge_grant(grant_id: Any, cutoff: datetime) -> int:
    """One grant's old rows, under the grant's lock, as every writer of them takes it."""
    McpAccessGrant.objects.select_for_update().get(pk=grant_id)
    links, codes, tokens = (rows.filter(grant_id=grant_id) for rows in _expired(cutoff))
    ended = list(tokens.values_list("pk", flat=True))
    deleted = int(links.delete()[0]) + int(codes.delete()[0])
    # A rotated token names its successor, and the link would protect it.
    McpToken.objects.filter(pk__in=ended).update(replaced_by=None)
    return deleted + int(McpToken.objects.filter(pk__in=ended).delete()[0])
