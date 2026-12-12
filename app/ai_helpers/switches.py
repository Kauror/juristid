"""Reading and changing the helpers' switches (docs/adr/0255 §1–§2).

A helper runs only while its switch is on, and only over its scope: the listed
Teemad, the Teemad of the listed vastutajad, and for `BILL_CHANGES` the picked
bills. Every change is one `HelperSwitchChange` row naming who made it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.db.models import QuerySet

from app.ai_helpers.enums import Helper
from app.ai_helpers.models import (
    BATCH_DEFAULT,
    BATCH_MAX,
    BILLS_MAX,
    HelperSwitch,
    HelperSwitchChange,
)
from app.core.errors import DomainError

_SPLIT = re.compile(r"[\s,;]+")
_BILL = re.compile(r"(\d{1,4})\s*(SE|OE|AE|RKE)\b", re.IGNORECASE)


def switch_for(helper: str) -> HelperSwitch:
    """The stored switch, or an unsaved one that is off (no row runs nothing)."""
    if helper not in Helper.values:
        raise DomainError(f"Tundmatu abiline {helper!r}.")
    found = HelperSwitch.objects.filter(helper=helper).first()
    return found if found is not None else HelperSwitch(helper=helper, enabled=False)


def is_on(helper: str) -> bool:
    return bool(switch_for(helper).enabled)


def scoped_matters(switch: HelperSwitch, matters: QuerySet[Any]) -> QuerySet[Any]:
    """``matters`` narrowed to the switch's scope; an unsaved switch narrows nothing."""
    if switch.pk is None:
        return matters
    listed = list(switch.matters.values_list("pk", flat=True))
    if listed:
        matters = matters.filter(pk__in=listed)
    owners = list(switch.owners.values_list("pk", flat=True))
    if owners:
        matters = matters.filter(owner_id__in=owners)
    return matters


def snapshot(switch: HelperSwitch) -> dict[str, Any]:
    """What the change log keeps: the values a person can see and set, never a row's content."""
    if switch.pk is None:
        return {"enabled": False, "matters": [], "owners": [], "bills": [], "batch": BATCH_DEFAULT}
    return {
        "enabled": bool(switch.enabled),
        "matters": sorted(m.display_reference for m in switch.matters.all()),
        "owners": sorted(str(u.pk) for u in switch.owners.all()),
        "bills": sorted(_bill_label(b) for b in switch.bills.all()),
        "batch": int(switch.batch_size),
    }


def _bill_label(bill: Any) -> str:
    return f"{bill.mark} {bill.type_code}".strip() if bill.mark else str(bill.uuid)


@dataclass(frozen=True)
class Scope:
    matters: list[Any]
    owners: list[Any]
    bills: list[Any]


def resolve_matters(text: str) -> list[Any]:
    """The Teemad a typed list of references names; an unknown one is refused by name."""
    from app.matters.models import Matter

    found: list[Any] = []
    unknown: list[str] = []
    for word in (w for w in _SPLIT.split(text or "") if w):
        q = Matter.reference_q(word)
        matter = Matter.objects.filter(q).first() if q is not None else None
        if matter is None:
            unknown.append(word)
        elif matter not in found:
            found.append(matter)
    if unknown:
        raise DomainError("Neid teemasid ei leitud: " + ", ".join(unknown) + ".")
    return found


def resolve_bills(text: str) -> list[Any]:
    """The bills typed marks («892 SE») name, newest membership first; an unknown is refused."""
    from app.riigikogu.models import Bill

    found: list[Any] = []
    unknown: list[str] = []
    for mark, code in _BILL.findall(text or ""):
        bill = (
            Bill.objects.filter(mark=int(mark), type_code=code.upper())
            .order_by("-membership", "-initiated_on")
            .first()
        )
        if bill is None:
            unknown.append(f"{mark} {code.upper()}")
        elif bill not in found:
            found.append(bill)
    leftover = _BILL.sub("", text or "")
    unknown.extend(w for w in _SPLIT.split(leftover) if w)
    if unknown:
        raise DomainError(
            "Neid eelnõusid ei leitud: "
            + ", ".join(unknown)
            + ". Eelnõu peab olema Juristides juba loetud (seotud mõne teemaga)."
        )
    if len(found) > BILLS_MAX:
        raise DomainError(f"Korraga võib valida kuni {BILLS_MAX} eelnõu.")
    return found


@transaction.atomic
def update(
    helper: str,
    *,
    enabled: bool,
    matters: Iterable[Any],
    owners: Iterable[Any],
    bills: Iterable[Any] = (),
    batch_size: int,
    actor: Any,
) -> HelperSwitch:
    """Set a switch and its scope; one change row when anything differs."""
    if helper not in Helper.values:
        raise DomainError(f"Tundmatu abiline {helper!r}.")
    if not 1 <= int(batch_size) <= BATCH_MAX:
        raise DomainError(f"Partii peab olema 1 kuni {BATCH_MAX}.")
    bills = list(bills)
    if helper != Helper.BILL_CHANGES and bills:
        raise DomainError("Eelnõusid saab valida ainult abilisele «Mis eelnõus muutus».")
    if len(bills) > BILLS_MAX:
        raise DomainError(f"Korraga võib valida kuni {BILLS_MAX} eelnõu.")
    switch, _ = HelperSwitch.objects.select_for_update().get_or_create(helper=helper)
    before = snapshot(switch)
    switch.enabled = bool(enabled)
    switch.batch_size = int(batch_size)
    switch.updated_by = actor
    switch.save(update_fields=["enabled", "batch_size", "updated_by", "updated_at"])
    switch.matters.set(list(matters))
    switch.owners.set(list(owners))
    switch.bills.set(bills)
    after = snapshot(switch)
    if after != before:
        HelperSwitchChange.objects.create(switch=switch, actor=actor, before=before, after=after)
    return switch
