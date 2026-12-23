"""One export, made in somebody's name and written down (docs/adr/0268 §5).

Used by the command a person types on the server and by the one that runs what
was asked for on Haldus → Eksport.
"""

from __future__ import annotations

import os
from typing import Any

from app.accounts.enums import Capability
from app.audit.enums import SecurityEventType
from app.audit.services import record_security_event
from app.core.authorization import has_capability
from app.data_export.checks import Report
from app.data_export.exporter import Export


def may_export(user: Any) -> bool:
    """Everything leaves, restricted content too: only who administers accounts."""
    return (
        user is not None
        and user.is_active
        and has_capability(user, Capability.MANAGE_ACCOUNTS.value)
    )


def record(actor: Any, reason: str, *, succeeded: bool = True, **detail: Any) -> None:
    record_security_event(
        event_type=SecurityEventType.EXPORT_GENERATED,
        actor=actor,
        succeeded=succeeded,
        detail={"export": "all_data", "reason": reason, **detail},
    )


def record_refusal(actor: Any) -> None:
    record_security_event(
        event_type=SecurityEventType.ACCESS_REFUSED,
        actor=actor,
        succeeded=False,
        detail={"export": "all_data"},
    )


def make(export: Export, *, actor: Any, reason: str) -> Report:
    record(actor, reason, state="started")
    # Owner only, folders and files alike: the export is as confidential as
    # its most confidential page.
    previous = os.umask(0o077)
    try:
        report = export.run()
    except BaseException:
        record(actor, reason, state="stopped", succeeded=False)
        raise
    finally:
        os.umask(previous)
    record(
        actor,
        reason,
        state="finished",
        succeeded=report.complete,
        teemad=len(export.teemad),
        files=export.files.count,
        missing=export.missing.count,
    )
    return report
