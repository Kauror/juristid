"""Recording a person's decisions on the inventory's held rows (docs/adr/0213 §17).

``lovable_inventory decide`` reads a list a person made and writes one
`LovableInventoryDecision` per row, all or nothing. It creates, links and changes
no Teema: what a decision does is `lovable_inventory._apply_decisions`'s and
`lovable_backfill.eligible`'s.

**The list is data about real topics, so it is never in the repository.** A JSON
file on the host::

    {"decisions": [
        {"nr": "2019_12", "kind": "NOT_SAME", "reason": "..."},
        {"id": "<Lovable uuid>", "kind": "NOT_SAME", "reason": "...",
         "teemad": ["2018_4", "<Teema uuid>"]},
        {"id": "...", "nr": "...", "kind": "LINK", "reason": "...", "teemad": ["2018_4"]},
        {"nr": "...", "kind": "EXCLUDE", "reason": "..."},
        {"nr": "...", "kind": "RECREATE", "reason": "...", "copy": "<deleted Teema uuid>"}]}

``id`` or ``nr`` names the topic; both must agree when both are given. ``teemad``
is the one Teema a LINK means. For NOT_SAME and RECREATE it is **every** live
Teema the ledger offers for the row by its archive page or its title: a person says
which Teemad they looked at, and a row naming fewer or others is refused.

**RECREATE** is for a topic whose earlier Teema was only an automatic import copy
and is deleted. ``copy`` names that Teema by its id, and the row is refused unless
the record proves it was one (`lovable_recreation.recreation_problems`).

**Refused, and then nothing at all is written:** a count other than the one
expected, an unknown or repeated topic, a number two topics share, a row already
decided, a topic a Teema already represents, a topic a tombstone holds (except a
proven RECREATE), and a NOT_SAME or RECREATE that would not free the topic for the
backfill (an identity or reference collision, an operational topic, no valid number).

**Undo.** The records are append-only — a database trigger refuses UPDATE and
DELETE — so a decision is taken back by a later ``WITHDRAWN`` one, which leaves
the topic undecided. The journal an apply writes names the decisions; undo takes
back exactly those, each only while it still stands and no Teema carries the topic.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.db import transaction
from django.utils import timezone

from app.legacy_import.integrity import canonical_sha256
from app.legacy_import.limits import load_json_document
from app.legacy_import.lovable_backfill import eligible
from app.legacy_import.lovable_inventory import (
    OWN_TOPIC_KINDS,
    TOMBSTONE_REFERENCE,
    TOMBSTONE_UUID,
    Category,
    InventoryError,
    Ledger,
    LedgerRow,
    _read_juristid,
    build_ledger,
    standing_decisions,
    store_run,
)
from app.legacy_import.lovable_inventory_models import (
    InventoryDecisionKind,
    LovableInventoryDecision,
)
from app.legacy_import.lovable_pilot import DECIDED_HISTORY_COHORT
from app.legacy_import.lovable_recreation import recreation_problems
from app.legacy_import.lovable_sync import run_lock

JOURNAL_FORMAT = "juristid.lovable-inventory-decisions"
#: What a list may say; WITHDRAWN is only ever written by `undo`.
LISTED_KINDS = frozenset(InventoryDecisionKind) - {InventoryDecisionKind.WITHDRAWN}
LISTED_KEYS = frozenset({"id", "nr", "kind", "reason", "teemad", "copy"})


@dataclass
class Recorded:
    """What one `record` or `undo` did (or, on a dry run, would do). Counts only."""

    applied: bool
    count: int
    list_sha256: str = ""
    by_kind: dict[str, int] = field(default_factory=dict)
    was_held_as: dict[str, int] = field(default_factory=dict)
    journal: str = ""


def _refuse(code: str, problems: list[str]) -> None:
    if problems:
        raise InventoryError(code, "nothing was written:\n  " + "\n  ".join(problems))


def _expect(found: int, expect: int) -> None:
    if expect <= 0 or found != expect:
        raise InventoryError(
            "COUNT_MISMATCH", f"{found} decision(s), not the {expect} expected; nothing written."
        )


def load_list(path: str | Path) -> list[dict[str, Any]]:
    """The list's rows, their shape checked; who they name is checked in `record`."""
    try:
        loaded = load_json_document(Path(path).read_bytes(), what="The decision list")
    except (OSError, ValueError) as error:
        raise InventoryError("LIST_UNREADABLE", f"The list cannot be read: {error}") from error
    rows = loaded.get("decisions") if isinstance(loaded, dict) else None
    if not isinstance(rows, list) or set(loaded) != {"decisions"}:
        raise InventoryError("LIST_SHAPE", 'The list is {"decisions": [...]} and nothing else.')
    problems = []
    for n, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not set(row) <= LISTED_KEYS:
            problems.append(f"row {n}: an object with {', '.join(sorted(LISTED_KEYS))} only.")
            continue
        texts = [row.get(key, "") for key in ("id", "nr", "kind", "reason", "copy")]
        teemad = row.get("teemad", [])
        if not all(isinstance(value, str) for value in texts) or not (
            isinstance(teemad, list) and all(isinstance(t, str) and t.strip() for t in teemad)
        ):
            problems.append(f"row {n}: every value is text, and teemad a list of texts.")
        elif not (texts[0].strip() or texts[1].strip()):
            problems.append(f"row {n}: names no topic (id or nr).")
        elif texts[2] not in LISTED_KINDS:
            problems.append(f"row {n}: kind is one of {', '.join(sorted(LISTED_KINDS))}.")
        elif not texts[3].strip():
            problems.append(f"row {n}: has no reason.")
        elif (texts[2] == InventoryDecisionKind.RECREATE) != bool(texts[4].strip()):
            problems.append(f"row {n}: a RECREATE names its deleted copy, and no other kind does.")
    _refuse("LIST_SHAPE", problems)
    return rows


def _live_teemad() -> dict[str, set[str]]:
    """Every live Teema's id, by its id and by its reference — but none of the OneNote
    archive Teemad, which no Lovable topic may be tied to (docs/adr/0285)."""
    from app.matters.models import Matter

    out: dict[str, set[str]] = {}
    register = Matter.objects.exclude(pk__in=Matter.objects.made_from_onenote_page())
    for pk, year, number in register.values_list("pk", "reference_year", "reference_number"):
        out.setdefault(str(pk), set()).add(str(pk))
        if year is not None and number is not None:
            out.setdefault(f"{year}_{number}", set()).add(str(pk))
    return out


def _topic(row: dict[str, Any], ledger: Ledger) -> LedgerRow | str:
    """The one source topic a list row names, or why there is none."""
    source_id, reference = row.get("id", "").strip().lower(), row.get("nr", "").strip()
    found = [
        r
        for r in ledger.rows
        if r.in_source
        and (not source_id or r.source_id == source_id)
        and (not reference or r.reference == reference)
    ]
    if len(found) == 1:
        return found[0]
    return "several topics share this number; name the id." if found else "no such topic."


def _named_teemad(names: list[str], live: dict[str, set[str]]) -> tuple[set[str], list[str]]:
    ids: set[str] = set()
    unknown = []
    for name in names:
        found = live.get(name.strip().lower(), set())
        if len(found) != 1:
            unknown.append(f"{name.strip()} is not one live Teema.")
        ids |= found
    return ids, unknown


def _row_problems(
    kind: str, topic: LedgerRow, named: set[str], repeated: bool, copy_id: str
) -> list[str]:
    out = []
    if repeated:
        out.append("listed more than once.")
    if topic.decision:
        out.append("already decided; undo that decision first.")
    if topic.category == Category.EXACT:
        out.append("a Teema already represents it.")
    if kind == InventoryDecisionKind.RECREATE:
        out.extend(
            recreation_problems(
                source_id=topic.source_id, reference=topic.reference, copy_id=copy_id
            )
        )
    elif {TOMBSTONE_UUID, TOMBSTONE_REFERENCE} & set(topic.notes):
        out.append(f"held by a deleted Teema (tombstone); {kind} never frees it.")
    if kind == InventoryDecisionKind.LINK and len(named) != 1:
        out.append("a LINK names exactly one Teema.")
    if kind == InventoryDecisionKind.EXCLUDE and named:
        out.append("an EXCLUDE names no Teema.")
    if kind in OWN_TOPIC_KINDS:
        # A candidate that is a Teema, not another source topic.
        offered = {str(c["matter_id"]) for c in topic.candidates if not c["source_id"]}
        if named != offered:
            out.append(
                "teemad must name every Teema the ledger offers for it, and no other: "
                + (", ".join(sorted(offered)) or "none")
                + "."
            )
    return out


def record(
    document: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    expect: int,
    actor: Any,
    apply: bool = False,
    journal: str | Path = "",
) -> Recorded:
    """Write one decision per row of ``rows`` (`load_list`), in one transaction.

    The rows are checked against the ledger ``document`` (a saved full reading)
    gives now, which is stored with them (`LovableInventoryDecision.run`); the
    ledger is built again with the decisions, and every NOT_SAME or RECREATE topic
    must then be free for the backfill. Without ``apply`` everything is rolled back."""
    _expect(len(rows), expect)
    list_sha256 = canonical_sha256(rows)
    done = Recorded(applied=apply, count=len(rows), list_sha256=list_sha256)
    # The journal is outside the transaction, so a failed commit removes it, and
    # inside the lock, so a failure to release the lock after the commit does not.
    with run_lock(), _journal(journal if apply else "") as undo_file, transaction.atomic():
        transaction.on_commit(undo_file.keep)
        before = build_ledger(document)
        live = _live_teemad()
        found = [_topic(row, before) for row in rows]
        times = Counter(t.source_id for t in found if isinstance(t, LedgerRow))
        problems: list[str] = []
        ready: list[tuple[dict[str, Any], LedgerRow, set[str]]] = []
        for n, (row, topic) in enumerate(zip(rows, found, strict=True), 1):
            if isinstance(topic, str):
                problems.append(f"row {n}: {topic}")
                continue
            named, unknown = _named_teemad(row.get("teemad", []), live)
            found_wrong = unknown or _row_problems(
                row["kind"],
                topic,
                named,
                times[topic.source_id] > 1,
                row.get("copy", "").strip(),
            )
            problems.extend(f"row {n} ({topic.reference}): {p}" for p in found_wrong)
            ready.append((row, topic, named))
        _refuse("DECISION_REFUSED", problems)

        run = store_run(before)
        now = timezone.now()
        written = [
            LovableInventoryDecision.objects.create(
                run=run,
                source_id=topic.source_id,
                reference=topic.reference,
                decision=row["kind"],
                matter_id=_meant(row, named),
                reason=row["reason"].strip(),
                actor=actor,
                decided_at=now,
            )
            for row, topic, named in ready
        ]
        after = {r.source_id: r for r in build_ledger(document).rows}
        _refuse(
            "DECISION_WITHOUT_EFFECT",
            [
                f"{topic.reference}: still held ({after[topic.source_id].category} "
                f"{after[topic.source_id].reason}, {why})."
                for row, topic, _named in ready
                if row["kind"] in OWN_TOPIC_KINDS
                and (why := eligible(after[topic.source_id], DECIDED_HISTORY_COHORT))
            ],
        )
        done.by_kind = dict(sorted(Counter(d.decision for d in written).items()))
        done.was_held_as = dict(sorted(Counter(t.reason for _r, t, _n in ready).items()))
        if apply:
            done.journal = str(journal)
            undo_file.write(
                {
                    "format": JOURNAL_FORMAT,
                    "recorded_at": now.isoformat(),
                    "list_sha256": list_sha256,
                    "reading_sha256": before.source_sha256,
                    "run": str(run.pk),
                    "decisions": [
                        {
                            "id": str(d.pk),
                            "source_id": str(d.source_id),
                            "reference": d.reference,
                            "kind": str(d.decision),
                        }
                        for d in written
                    ],
                }
            )
        else:
            transaction.set_rollback(True)
    return done


def _meant(row: dict[str, Any], named: set[str]) -> str | None:
    """The Teema the decision itself names: a LINK's one, a RECREATE's deleted
    copy. A NOT_SAME names none: it settles every candidate its ledger offered."""
    if row["kind"] == InventoryDecisionKind.LINK:
        return next(iter(named))
    if row["kind"] == InventoryDecisionKind.RECREATE:
        return str(row["copy"]).strip()
    return None


class _journal:
    """The undo journal, written before the commit and gone if there is none: an
    unwritable journal stops the apply, and a failed apply leaves no journal. Once
    the transaction has committed (`keep`) nothing here removes it."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path) if path else None
        self.ours = False

    def __enter__(self) -> _journal:
        return self

    def keep(self) -> None:
        self.ours = False

    def write(self, body: dict[str, Any]) -> None:
        if self.path is None:
            raise InventoryError("NO_JOURNAL", "An apply needs a journal file.")
        text = json.dumps({**body, "sha256": canonical_sha256(body)}, indent=1, sort_keys=True)
        try:
            with self.path.open("x", encoding="utf-8") as out:
                self.ours = True
                out.write(text)
        except OSError as error:
            raise InventoryError("JOURNAL", f"The journal cannot be written: {error}") from error

    def __exit__(self, kind: Any, *_rest: Any) -> None:
        if kind is not None and self.ours and self.path is not None:
            self.path.unlink(missing_ok=True)


def load_journal(path: str | Path) -> list[dict[str, str]]:
    try:
        loaded = load_json_document(Path(path).read_bytes(), what="The journal")
    except (OSError, ValueError) as error:
        raise InventoryError("JOURNAL", f"The journal cannot be read: {error}") from error
    body = dict(loaded) if isinstance(loaded, dict) else {}
    digest = body.pop("sha256", None)
    if body.get("format") != JOURNAL_FORMAT or digest != canonical_sha256(body):
        raise InventoryError("JOURNAL", "This is not an unaltered decision journal.")
    return list(body["decisions"])


def undo(
    decisions: list[dict[str, str]], *, expect: int, actor: Any, reason: str, apply: bool = False
) -> Recorded:
    """Take back exactly the journal's ``decisions`` (`load_journal`), all or none."""
    _expect(len(decisions), expect)
    reason = reason.strip()
    if not reason:
        raise InventoryError("NO_REASON", "Taking decisions back needs a reason.")
    with run_lock(), transaction.atomic():
        standing = standing_decisions()
        holders = _read_juristid().holders
        problems = []
        for item in decisions:
            now = standing.get(item["source_id"], {})
            if (now.get("id"), now.get("kind")) != (item["id"], item["kind"]):
                problems.append(f"{item['reference']}: this decision does not stand any more.")
            elif item["source_id"] in holders:
                problems.append(f"{item['reference']}: a Teema already carries the topic.")
        _refuse("UNDO_REFUSED", problems)
        for item in decisions:
            LovableInventoryDecision.objects.create(
                source_id=uuid.UUID(item["source_id"]),
                reference=item["reference"],
                decision=InventoryDecisionKind.WITHDRAWN,
                reason=reason,
                actor=actor,
                decided_at=timezone.now(),
            )
        if not apply:
            transaction.set_rollback(True)
    kinds = Counter(item["kind"] for item in decisions)
    return Recorded(applied=apply, count=len(decisions), by_kind=dict(sorted(kinds.items())))
