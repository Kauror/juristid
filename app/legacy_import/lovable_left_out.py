"""The Lovable topics a run left out: outside every followed cohort (docs/adr/0213 §18).

The synchronisation follows enrolled cohorts only. `build` lists every other live
topic of the night's reading with its number and why it is not followed; the run
keeps the list (`LovableSyncRun.left_out`). A run is **clean** only when the list is
empty or a person has decided every topic on it (`decided`). The list never changes
a run's status and never stops one.

The reasons are the inventory ledger's own (`lovable_inventory._categorise`), asked
with what the nightly reading holds. For a topic it does not follow that is the
index alone — id, number, year, version, scope — so what needs a title or the
OneNote link (a near title, an archive page, proven absence) is never decided here:
it is taken from the newest stored inventory, marked as such, or it is `NOT_KNOWN`.

Identities, numbers and codes only; never a title.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from app.legacy_import import lovable_inventory as inventory
from app.legacy_import.lovable_inventory_models import InventoryDecisionKind
from app.legacy_import.lovable_pilot import parse_reference
from app.legacy_import.lovable_sync_models import LovableSyncRun, SyncTrigger

#: Neither the nightly reading nor a stored inventory says why.
NOT_KNOWN = "NOT_KNOWN"
#: Every check passed; the next run that creates topics creates it.
AWAITING_CREATION = "AWAITING_CREATION"

#: What only a full reading can say (titles, the OneNote link).
INVENTORY_ONLY = frozenset(
    {
        inventory.ARCHIVE_PAGE_GUID,
        inventory.NEAR_IDENTICAL_TITLE,
        inventory.NEAR_IDENTICAL_TEEMA_TITLE,
        inventory.PROVEN_ABSENT,
    }
)


def decided(source_ids: Iterable[str]) -> dict[str, str]:
    """Lovable id → the decision that leaves it out: the person's newest decision
    is EXCLUDE, or LINK to a Teema that is not deleted. Any other topic is undecided."""
    from app.matters.models import Matter

    newest: dict[str, tuple[str, Any]] = {}
    for source_id, kind, matter_id in (
        inventory._decisions()
        .filter(source_id__in=list(source_ids))
        .order_by("created_at", "id")
        .values_list("source_id", "decision", "matter_id")
    ):
        newest[str(source_id)] = (kind, matter_id)
    linked = {m for kind, m in newest.values() if kind == InventoryDecisionKind.LINK and m}
    live = set(
        Matter.all_objects.filter(pk__in=linked, deleted_at__isnull=True).values_list(
            "pk", flat=True
        )
    )
    return {
        source_id: kind
        for source_id, (kind, matter_id) in newest.items()
        if kind == InventoryDecisionKind.EXCLUDE
        or (kind == InventoryDecisionKind.LINK and matter_id in live)
    }


def build(
    run: LovableSyncRun,
    index: list[dict[str, Any]],
    followed: set[str],
    new_topics: dict[str, str],
) -> dict[str, Any]:
    """The run's list. ``followed`` holds the cohorts' ids and the topics this run
    created; ``new_topics`` the reason the run itself gave each new operational
    topic (``""``: it would be created). Reads Juristid only, never Lovable."""
    outside = {str(row["id"]): row for row in index if str(row["id"]) not in followed}
    if not outside:
        return {"inventory_taken_at": None, "topics": []}
    from app.legacy_import.lovable_sync import NEW_UUID_TOMBSTONE, _identity_holds

    held = inventory._read_juristid()
    holds = _identity_holds(list(outside))
    by_nr: dict[str, list[str]] = defaultdict(list)
    for row in index:
        by_nr[str(row.get("nr") or "")].append(str(row["id"]))
    stored = inventory.latest_inventory()
    known = {
        str(r.get("source_id")): r
        for r in (stored.rows if stored is not None else [])
        if r.get("reason") in INVENTORY_ONLY
    }

    def reason_of(source_id: str, row: dict[str, Any]) -> tuple[str, bool]:
        reference = str(row.get("nr") or "")
        ledger = inventory.LedgerRow(
            source_id=source_id.lower(),
            reference=reference,
            year=None,
            operational=bool(row.get("operatiivne_ulatus")),
            activity="",
            category=inventory.Category.ABSENT,
            reason=inventory.PROVEN_ABSENT,
        )
        inventory._categorise(ledger, row, {}, parse_reference(reference), held, by_nr)
        if source_id.lower() not in held.holders and (
            holds.get(source_id) == NEW_UUID_TOMBSTONE or source_id.lower() in held.tombstone_uuids
        ):
            return inventory.TOMBSTONE_UUID, False
        if ledger.reason != inventory.PROVEN_ABSENT:
            return ledger.reason, False
        if reference in held.tombstone_references:
            return inventory.TOMBSTONE_REFERENCE, False
        if source_id in new_topics:
            return new_topics[source_id].split(":")[0] or AWAITING_CREATION, False
        # Not found by id or number. That is not proof of absence: the title and the
        # archive page were not read tonight.
        earlier = known.get(source_id.lower())
        if earlier is not None and earlier.get("reference") == reference:
            return str(earlier["reason"]), True
        return NOT_KNOWN, False

    before = _previous_ids(run)
    decisions = decided(outside)
    topics = []
    for source_id, row in sorted(outside.items(), key=lambda i: (str(i[1].get("nr") or ""), i[0])):
        reason, from_inventory = reason_of(source_id, row)
        topics.append(
            {
                "id": source_id,
                "nr": str(row.get("nr") or ""),
                "reason": reason,
                "from_inventory": from_inventory,
                "decision": decisions.get(source_id, ""),
                "new": source_id not in before,
            }
        )
    return {
        "inventory_taken_at": stored.taken_at.isoformat()
        if stored is not None and stored.taken_at
        else None,
        "topics": topics,
    }


def _previous_ids(run: LovableSyncRun) -> set[str]:
    """The topics of the newest earlier run that kept a list. A run that failed
    before keeping one is passed over; with no earlier list every topic is new."""
    previous = (
        LovableSyncRun.objects.exclude(pk=run.pk)
        .exclude(trigger=SyncTrigger.CHECK)
        .filter(left_out__isnull=False)
        .order_by("-started_at")
        .values_list("left_out", flat=True)
        .first()
    )
    return {str(t["id"]) for t in (previous or {}).get("topics") or []}


@dataclass(frozen=True)
class LeftOut:
    """A run's list against the decisions recorded **now** (one may have been made
    since the night)."""

    #: False when the run could not build its list: how many are undecided is not known.
    known: bool
    topics: list[dict[str, Any]]
    inventory_taken_at: str | None = None

    @property
    def undecided(self) -> int:
        return sum(1 for t in self.topics if not t["decision"])

    @property
    def clean(self) -> bool:
        return self.known and not self.undecided


def left_out(run: LovableSyncRun | None) -> LeftOut | None:
    """``None`` for no run, and for one from before runs kept the list."""
    if run is None or "left_out_undecided" not in (run.counts or {}):
        return None
    if run.left_out is None:
        return LeftOut(False, [])
    topics = run.left_out.get("topics") or []
    decisions = decided(t["id"] for t in topics)
    return LeftOut(
        True,
        [{**t, "decision": decisions.get(t["id"], "")} for t in topics],
        run.left_out.get("inventory_taken_at"),
    )


def latest() -> LeftOut | None:
    """The newest list a run kept, against today's decisions: a run still going, or
    one that failed before its list, does not hide the last one."""
    return left_out(
        LovableSyncRun.objects.exclude(trigger=SyncTrigger.CHECK)
        .filter(counts__has_key="left_out_undecided")
        .order_by("-started_at")
        .first()
    )


def night_text(counts: dict[str, Any] | None) -> str:
    """What the run counted, for the operator's lines: ``""`` when nothing is left
    undecided and nothing is new. The host's monitor reads this wording
    (`juristid-monitor.sh`, left_out_of)."""
    c = counts or {}
    if "left_out_undecided" not in c:
        return ""
    if c["left_out_undecided"] is None:
        return "left out: not known"
    undecided, new = int(c["left_out_undecided"]), int(c.get("left_out_new") or 0)
    if not (undecided or new):
        return ""
    return f"left out: {undecided} undecided, {new} new"
