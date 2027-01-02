"""Deleting one Teema: what it would touch, what refuses, and what is left.

`app.matters.purge` inventories what a purge of *development* data would have to
account for and deliberately stops at planning. This module is the operation a
person performs on one Matter from `Muuda teemat`, and it answers the questions
that planner raised rather than describing them (docs/adr/0096 §4).

Three facts about this schema decide the whole shape, and all three were
measured from Django's own metadata rather than assumed:

1. **The `Matter` row cannot be removed.** ``audit.ChangeEvent.matter`` is
   ``PROTECT`` and ``audit_changeevent`` carries a ``BEFORE UPDATE OR DELETE``
   trigger, so the audit rows can be neither deleted nor detached — and every
   Matter has them from ``MATTER_CREATED`` onwards. ``matter.delete()`` raises
   ``ProtectedError``; nulling the pointer raises ``restrict_violation``. So the
   row stays, as a **tombstone**: ``deleted_at`` set, every owned business row
   gone, and excluded from every query by the default manager.
2. **An `Entry` that was ever corrected cannot be removed either — so it stays
   as an anchor** (r107, owner decision amending docs/adr/0096 §4.4).
   ``matters.EntryRevision`` is append-only in the database and hangs off
   ``Entry`` under ``CASCADE``, so deleting the entry issues a ``DELETE`` the
   trigger refuses. This used to refuse the whole deletion; a Teema must not
   become undeletable because somebody fixed a typo. The revisions stay (they
   are the immutable correction history), and so does the one `Entry` row each
   hangs off — **scrubbed and removed**: its text is replaced by
   `ENTRY_ANCHOR_BODY`, its link, organisation and author are cleared, and
   ``removed_at`` is set, so the row is outside every ``visible_to`` read and no
   list, count, search, statistic, MCP result or notification can show it as a
   live record. Only the revisions' own earlier wording remains, behind the
   tombstone, as audit history.
3. **Everything else really goes.** Entries, actions, engagements, opinions,
   submissions, documents and their versions and derivatives, links, snapshots,
   search projections, taxonomy joins, notices, register state — deleted rows,
   not hidden ones.

**Ownership runs one way**, exactly as it does in the planner: the walk follows
*reverse* relations only, so shared and archive data — an ``Organisation``, a
``Tag``, a ``PolicyArea``, an ``OpinionArchiveBinary``, an ``ImportBatch`` — is
out of the set by construction and not by exclusion list. One addition here that
the planner does not need: **another `Matter` is never owned**. The walk refuses
to follow ``Matter.superseded_by`` into a second record, and a Matter superseded
by this one is reported as a blocker instead.

**Nothing here bypasses anything.** No trigger is dropped, no append-only model
is made mutable, no audit row is rewritten, no ``on_delete`` is reinterpreted at
run time. Where the database refuses, this module refuses.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.db import models, transaction
from django.dispatch import Signal
from django.utils import timezone

from app.accounts.enums import Capability
from app.audit.enums import ChangeEventType, SecurityEventType
from app.audit.services import record_change_event, record_security_event
from app.core.authorization import has_capability
from app.core.errors import DomainError
from app.core.models import AppendOnlyModel
from app.documents.references import EVIDENCE_REFERENCES
from app.matters.models import Matter
from app.matters.purge import CHUNK, OWNING_BEHAVIOURS, behaviour_name, reverse_relations
from app.search.indexing import forget_matter, suspend_indexing

logger = logging.getLogger(__name__)

# -- refusal codes ----------------------------------------------------------

#: A document under this Matter is under a legal hold.
BLOCKED_BY_LEGAL_HOLD = "LEGAL_HOLD"
#: An owned row is append-only and is not part of the audit trail this
#: architecture keeps under the tombstone. Nothing is in this class today since
#: r107: `EntryRevision` is retained (`RETAINED_WITH_AUDIT`), its `Entry` anchored.
BLOCKED_BY_APPEND_ONLY_CHILD = "APPEND_ONLY_CHILD"
#: A record outside this Matter depends on something the deletion would remove.
BLOCKED_BY_OUTSIDE_REFERENCE = "OUTSIDE_REFERENCE"
#: An owned row also anchors a fact about something outside the Matter.
BLOCKED_BY_STRADDLING_ROW = "STRADDLING_ROW"
#: Another Matter points at this one under an owning relation.
BLOCKED_BY_RELATED_MATTER = "RELATED_MATTER"

#: The models that exist to name two Matters, and so are removed with either
#: one (docs/adr/0096 §4.2). Their `Matter` keys are the only ones
#: `_straddling_rows` does not count; labels rather than classes, so this module
#: does not import `related_materials` to state a fact about it.
MATTER_PAIR_MODELS: frozenset[str] = frozenset(
    {"related_materials.MatterRelation", "related_materials.RelatedSuggestionDismissal"}
)

#: What each refusal says to the person who pressed the button. One sentence
#: naming the obstacle in the product's own words, because "ProtectedError" is
#: not an answer and "something went wrong" is worse.
REFUSAL_TEXT: dict[str, str] = {
    BLOCKED_BY_LEGAL_HOLD: (
        "Teema dokumentidele on seatud säilitamiskohustus, seega ei saa teemat kustutada."
    ),
    BLOCKED_BY_APPEND_ONLY_CHILD: (
        "Teemal on kirjeid, mille muudatuslugu on jäädavalt salvestatud ja mida ei saa "
        "eemaldada. Seetõttu ei saa teemat kustutada."
    ),
    BLOCKED_BY_OUTSIDE_REFERENCE: (
        "Mõni teine kirje tugineb selle teema sisule, seega ei saa teemat kustutada."
    ),
    BLOCKED_BY_STRADDLING_ROW: (
        "Teema sisu on seotud väljaspool teemat oleva kirjega, seega ei saa teemat kustutada."
    ),
    BLOCKED_BY_RELATED_MATTER: (
        "Mõni teine teema viitab sellele teemale, seega ei saa seda kustutada."
    ),
}

#: Rows retained under the tombstone beside the audit trail, though they are
#: not append-only themselves.
#:
#: `matters.MatterStageEpisode` is the file's `Hetkeseis` history, and
#: `ChangeEvent.stage_episode` points at it under `PROTECT` — so the audit rows
#: the tombstone must keep would keep these alive anyway, and deleting them
#: would be the database refusing halfway (docs/adr/0131 §4). They are history
#: of the same kind and stay with it.
#:
#: `matters.EntryRevision` joins them in r107 (docs/adr/0096 §4.4 as amended):
#: the immutable correction history of a deleted Teema's entries stays, and the
#: `Entry` rows it hangs off stay as scrubbed, removed anchors (`ENTRY_LABEL`).
RETAINED_WITH_AUDIT: frozenset[str] = frozenset(
    {"matters.MatterStageEpisode", "matters.EntryRevision"}
)

ENTRY_LABEL = "matters.Entry"
ENTRY_REVISION_LABEL = "matters.EntryRevision"

#: What an anchored entry says instead of what it said. `matters_entry_body_required`
#: forbids an empty body, and the corrected text is business content the anchor
#: may not keep (the revisions keep the earlier wording, as audit history).
ENTRY_ANCHOR_BODY = "Kustutatud kirje"


def _retained(model: type[models.Model], label: str, owned: _Owned) -> bool:
    """Whether an owned row stays under the tombstone rather than being deleted."""
    if label in RETAINED_WITH_AUDIT:
        return True
    return issubclass(model, AppendOnlyModel) and label in owned.direct


#: The refusal a caller sees when it asks to delete a Matter that is blocked.
#: Named because the view prints it and the tests assert on it.
DELETION_REFUSED = "Teemat ei saa kustutada."

#: The refusal when the confirmation the person answered no longer describes
#: the Teema (docs/adr/0165 §4). Something arrived or went while the dialog was
#: open, so what they agreed to delete is not what would be deleted.
DELETION_CONFIRMATION_STALE = (
    "Teema sisu muutus pärast kinnituse avamist. Vaata üle, mis kustutataks, ja kinnita uuesti."
)

#: The refusal when a POST carries no confirmation at all — a crafted request,
#: or a form that never showed the person what would go.
DELETION_CONFIRMATION_MISSING = "Kustutamine vajab kinnitust."

#: What the tombstone's title becomes. `matters_title_required` forbids an
#: empty one, and the deleted title is business content the tombstone may not
#: keep (docs/adr/0165 §5).
TOMBSTONE_TITLE = "Kustutatud teema"

#: Free-text columns of the `Matter` row that are emptied on the tombstone. The
#: row stays because the audit trail points at it (docs/adr/0096 §4.1); what it
#: said does not.
TOMBSTONE_BLANKED_FIELDS: tuple[str, ...] = (
    "brief_summary",
    "position_summary",
    "rationale_summary",
    "disposition_reason",
    "policy_area_other",
    "legal_instrument_other",
    "former_owner_name",
)

#: Its other names, emptied the same way: lists, not text.
TOMBSTONE_EMPTIED_LISTS: tuple[str, ...] = ("aliases", "alternate_titles")

#: Sent inside the deleting transaction, once the tombstone is marked and before its
#: rows go, with ``matter_id``. For text about the Teema that lives in an app this
#: one does not know: that app listens and clears its own (docs/adr/0165 §5). A
#: receiver that fails rolls the whole deletion back.
matter_deleted_for_good = Signal()


class DeletionConfirmationStale(DomainError):
    """The confirmation was drawn from a plan that is no longer true."""


@dataclass(frozen=True, order=True)
class DeletionBlocker:
    """One reason this deletion refuses."""

    code: str
    label: str
    count: int
    detail: str = ""
    #: The other Teemad the blocking rows belong to (pks), where they can be told
    #: — for an operator who must see which pair of files is involved.
    matters: tuple[str, ...] = ()

    @property
    def message(self) -> str:
        return REFUSAL_TEXT.get(self.code, DELETION_REFUSED)


@dataclass(frozen=True, order=True)
class RowGroup:
    """One model's contribution to the deletion."""

    label: str
    count: int


@dataclass(frozen=True)
class DeletionPlan:
    """What deleting this Matter would remove, and every reason it would not.

    Read-only. Built by `plan_matter_deletion` and re-built inside
    `delete_matter` under the row lock, because a plan taken to render a
    confirmation page is a plan taken before somebody had time to press the
    button (docs/adr/0096 §4.4).
    """

    matter_id: Any
    owned: tuple[RowGroup, ...] = ()
    retained: tuple[RowGroup, ...] = ()
    evidence_keys: tuple[str, ...] = ()
    derivative_keys: tuple[str, ...] = ()
    blockers: tuple[DeletionBlocker, ...] = ()
    #: Sent opinions among the `submissions.Submission` rows above — said out
    #: loud on the confirmation, because they are the records whose final
    #: evidence is otherwise immutable (docs/adr/0165 §3).
    sent_opinions: int = 0
    #: Of those, how many no longer stand (withdrawn or deleted):
    #: the confirmation says so, so a withdrawn letter is not read as a live
    #: opinion being deleted (live user test L-170). Not part of the digest.
    withdrawn_opinions: int = 0
    #: Corrected entries that stay as scrubbed, removed anchors under the
    #: tombstone, because their revisions are append-only (`ENTRY_ANCHOR_BODY`).
    anchored_entries: int = 0
    #: A digest of exactly which rows and stored objects this plan would
    #: remove. The confirmation carries it and `delete_matter` compares it
    #: under the row lock, so a confirmation drawn before a new file, opinion
    #: or note arrived is refused rather than silently widened (docs/adr/0165 §4).
    digest: str = ""

    @property
    def is_blocked(self) -> bool:
        return bool(self.blockers)

    @property
    def refusals(self) -> tuple[str, ...]:
        """The distinct sentences to show, in the order they were found."""
        seen: list[str] = []
        for blocker in self.blockers:
            if blocker.message not in seen:
                seen.append(blocker.message)
        return tuple(seen)

    def count_of(self, label: str) -> int:
        for group in self.owned:
            if group.label == label:
                return group.count
        return 0


@dataclass
class _Owned:
    """Primary keys reached, per model, during the ownership walk."""

    ids: dict[str, set[Any]] = field(default_factory=dict)
    models: dict[str, type[models.Model]] = field(default_factory=dict)
    #: Which models were reached by a relation coming straight off the Matter.
    #: Only those may be *retained* when they are append-only — an audit row
    #: about the Matter survives under the tombstone; an audit row about a
    #: business child would keep that child alive and is a refusal instead.
    direct: set[str] = field(default_factory=set)
    #: Every `_referring_ids` answer this walk has already asked for, keyed by
    #: the relation and the exact id list. `_outside_references` asks every
    #: reverse relation of every owned model, and for the owning ones that is
    #: the same question `_collect_owned` asked on the way down — a third of
    #: the plan's queries were those repeats. One plan, one snapshot: the plan
    #: `delete_matter` rebuilds under the row lock starts from an empty memo.
    referring: dict[tuple[str, str, tuple[Any, ...]], frozenset[Any]] = field(
        default_factory=dict, repr=False
    )

    def referring_ids(self, relation: Any, ids: Sequence[Any]) -> frozenset[Any]:
        key = (relation.related_model._meta.label, relation.field.name, tuple(ids))
        if key not in self.referring:
            self.referring[key] = frozenset(_referring_ids(relation, ids))
        return self.referring[key]


def _chunked(values: Sequence[Any], size: int = CHUNK) -> Iterable[Sequence[Any]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _referring_ids(relation: Any, ids: Sequence[Any]) -> set[Any]:
    child = relation.related_model
    found: set[Any] = set()
    for chunk in _chunked(ids):
        found.update(
            child._base_manager.filter(**{f"{relation.field.name}__in": chunk}).values_list(
                "pk", flat=True
            )
        )
    return found


def _collect_owned(matter: Matter) -> _Owned:
    """Breadth-first over ownership relations, starting at this one Matter.

    `Matter` itself is never followed into. ``Matter.superseded_by`` is a
    ``PROTECT`` reverse relation and would otherwise pull a *second* record into
    the owned set and delete it, which is the one mistake this whole module
    exists to be incapable of. The relation is reported as a blocker in
    `_related_matters` instead.
    """
    owned = _Owned()
    label = Matter._meta.label
    owned.ids[label] = {matter.pk}
    owned.models[label] = Matter

    queue: list[tuple[type[models.Model], list[Any]]] = [(Matter, [matter.pk])]
    while queue:
        model, ids = queue.pop(0)
        if not ids:
            continue
        for relation in reverse_relations(model):
            if relation.on_delete not in OWNING_BEHAVIOURS:
                continue
            child = relation.related_model
            if child is Matter:
                continue
            child_label = child._meta.label
            found = owned.referring_ids(relation, ids)
            if not found:
                continue
            if model is Matter:
                owned.direct.add(child_label)
            known = owned.ids.setdefault(child_label, set())
            owned.models.setdefault(child_label, child)
            fresh = found - known
            known.update(found)
            if fresh:
                queue.append((child, sorted(fresh, key=str)))
    return owned


def _append_only_blockers(owned: _Owned) -> list[DeletionBlocker]:
    """Append-only rows that would keep an ordinary business record alive.

    An append-only model reached straight off the Matter — `audit.ChangeEvent`,
    `legacy_import.ImportRowLedger` — is the audit proof the tombstone exists to
    carry, and is retained deliberately. One reached further down hangs off a
    row this deletion has to remove, and the database will refuse that removal.

    **Nothing is in that class today.** `matters.EntryRevision` was, until r107:
    it is now retained, and the `Entry` it hangs off stays as a scrubbed, removed
    anchor (`RETAINED_WITH_AUDIT`, docs/adr/0096 §4.4 as amended). The check
    stands for the next append-only model somebody hangs under a business record:
    until it is decided how that one is kept, the deletion is refused rather than
    stopped halfway by the database.
    """
    blockers: list[DeletionBlocker] = []
    for label in sorted(owned.ids):
        model = owned.models[label]
        if model is Matter or not issubclass(model, AppendOnlyModel):
            continue
        if label in owned.direct or label in RETAINED_WITH_AUDIT:
            continue
        blockers.append(
            DeletionBlocker(
                code=BLOCKED_BY_APPEND_ONLY_CHILD,
                label=label,
                count=len(owned.ids[label]),
                detail="append-only rows hang off a business record this deletion must remove",
            )
        )
    return blockers


def _legal_holds(owned: _Owned) -> list[DeletionBlocker]:
    """A legal hold outlives a deletion request.

    Somebody deciding a record should not exist is not, and can never be,
    permission to destroy something the organisation has been told to preserve
    (the rule `app.matters.purge` states for development data, applied to the
    one operation a person can reach).
    """
    from app.documents.models import Document

    ids = sorted(owned.ids.get(Document._meta.label, set()), key=str)
    if not ids:
        return []
    held = 0
    for chunk in _chunked(ids):
        held += Document._base_manager.filter(pk__in=chunk, legal_hold=True).count()
    if not held:
        return []
    return [
        DeletionBlocker(
            code=BLOCKED_BY_LEGAL_HOLD,
            label=Document._meta.label,
            count=held,
            detail="legal_hold is set on a document under this matter",
        )
    ]


def _related_matters(matter: Matter) -> list[DeletionBlocker]:
    """Another Matter that points at this one under an owning relation.

    ``Matter.superseded_by`` is the only one today. A record that says "this
    file was replaced by that one" is a real record depending on this one, and
    the honest answer is to refuse rather than to delete somebody else's Teema
    or to leave a pointer into a tombstone that reads as a live replacement.

    **Live predecessors only** (QA-20). A deleted predecessor keeps its
    ``superseded_by`` — the edge is history under the tombstone, and nothing
    clears it — but it is not a record that depends on this one: no reader is
    ever shown a tombstone, and a tombstone can never be deleted again to clear
    the way, so counting it made this Matter undeletable for ever. Both pointers
    then name tombstones, which is what the architecture already allows for
    every other row kept under one.
    """
    count = Matter.objects.filter(superseded_by=matter.pk).exclude(pk=matter.pk).count()
    if not count:
        return []
    return [
        DeletionBlocker(
            code=BLOCKED_BY_RELATED_MATTER,
            label=Matter._meta.label,
            count=count,
            detail="another matter names this one as its successor",
        )
    ]


def _matter_path(model: type[models.Model], depth: int = 3) -> str | None:
    """The shortest forward-key lookup from ``model`` to `Matter` (``matter``,
    ``document__matter``, …), or None when there is none within ``depth``."""
    queue: list[tuple[type[models.Model], str]] = [(model, "")]
    for _ in range(depth):
        following: list[tuple[type[models.Model], str]] = []
        for current, prefix in queue:
            for key in current._meta.concrete_fields:
                if not key.is_relation or key.related_model is None:
                    continue
                path = f"{prefix}{key.name}"
                if key.related_model is Matter:
                    return path
                following.append((key.related_model, f"{path}__"))
        queue = following
    return None


def _matters_of(model: type[models.Model], ids: Iterable[Any]) -> tuple[str, ...]:
    if model is Matter:
        return tuple(sorted({str(pk) for pk in ids if pk}))
    path = _matter_path(model)
    if path is None:
        return ()
    found = model._base_manager.filter(pk__in=list(ids)).values_list(path, flat=True)
    return tuple(sorted({str(pk) for pk in found if pk}))


#: The one pointer that may be cleared. A file of «Failid teemata» was there before
#: somebody tied it to the Teema, and without its document it is back on that list
#: (docs/adr/0289): nothing else about the row depends on what is deleted.
LET_GO: frozenset[tuple[str, str]] = frozenset({("documents.LooseFile", "document")})


def _outside_references(owned: _Owned) -> list[DeletionBlocker]:
    """Rows outside the owned set that point into it.

    The check this exercise exists for. A ``DocumentVersion`` under this Matter
    can be the ``final_version`` a *different* Matter's submission stands on; a
    row outside can hang off an owned fragment. Every one of those is a real
    record that depends on something this deletion would remove.

    All four deletion behaviours are refused, not only the loud ones. A cascade
    would destroy the outside row, a PROTECT would abort the deletion halfway,
    and a cleared pointer would change an outside record with nothing failing.
    The quiet one is the worst of them. `LET_GO` names the exception.

    The Matter row is deliberately **not** a source here: it is not deleted, so
    nothing pointing at it is disturbed, and scanning it would report every
    ordinary inbound reference — including the audit rows this design retains
    on purpose.
    """
    blockers: list[DeletionBlocker] = []
    for label in sorted(owned.ids):
        model = owned.models[label]
        if model is Matter:
            continue
        target = sorted(owned.ids[label], key=str)
        if not target:
            continue
        for relation in reverse_relations(model):
            child_label = relation.related_model._meta.label
            if (child_label, relation.field.name) in LET_GO:
                continue
            outside = owned.referring_ids(relation, target) - owned.ids.get(child_label, set())
            if not outside:
                continue
            blockers.append(
                DeletionBlocker(
                    code=BLOCKED_BY_OUTSIDE_REFERENCE,
                    label=f"{child_label}.{relation.field.name}",
                    count=len(outside),
                    detail=(
                        f"{behaviour_name(relation.on_delete)} onto {label}; "
                        "the referring row is outside this matter"
                    ),
                    matters=_matters_of(relation.related_model, outside),
                )
            )
    return blockers


def _straddling_rows(owned: _Owned) -> list[DeletionBlocker]:
    """Owned rows that also anchor a fact about something outside the Matter.

    The pass above finds outside rows pointing *in*. This finds the harder case:
    a row legitimately owned here that is at the same time the only record of a
    fact about data that survives. ``documents.EmailAttachmentLink`` is the
    concrete one — it says "this exact binary arrived inside that exact
    message" and holds two versions under ``PROTECT``.

    So a row is owned only if every forward key it holds *into a model this
    deletion already owns* lands inside the set.

    **`Matter`-valued keys count like any other — except on the two pair
    models.** `MatterRelation` and `RelatedSuggestionDismissal` exist precisely
    to name two Matters, and they are reached from either end. Deleting the row
    that says "these two files are related" is the correct consequence of one of
    them ceasing to exist — it is not a fact about the surviving Matter that
    this deletion is destroying, it is a fact about the pair (docs/adr/0096).

    Every other row whose `matter` is *another* Matter is that Matter's record.
    `MatterBackgroundMaterial` is the case that was live: Y citing X's opinion
    as background hangs off X's `Submission` under ``CASCADE``, so the walk
    owned it, and a blanket exemption for Matter keys deleted Y's row with
    nothing on Y to say so (ENG-042). It is a blocker now, with the same
    generic sentence as every straddling row — the refusal does not name Y.
    Shared vocabulary is not considered at all, because those models never
    enter the owned inventory.
    """
    blockers: list[DeletionBlocker] = []
    for label in sorted(owned.ids):
        model = owned.models[label]
        if model is Matter:
            continue
        ids = sorted(owned.ids[label], key=str)
        if not ids:
            continue
        for key in model._meta.get_fields():
            if not (key.is_relation and getattr(key, "concrete", False)):
                continue
            if not (key.many_to_one or key.one_to_one):
                continue
            related = key.related_model
            if related is None:
                continue
            if related is Matter and label in MATTER_PAIR_MODELS:
                continue
            if related._meta.label not in owned.ids:
                continue
            column = cast(Any, key).attname
            inside = owned.ids[related._meta.label]
            outside = 0
            far: set[Any] = set()
            for chunk in _chunked(ids):
                targets = model._base_manager.filter(pk__in=chunk).values_list(column, flat=True)
                strays = [target for target in targets if target and target not in inside]
                outside += len(strays)
                far.update(strays)
            if not outside:
                continue
            blockers.append(
                DeletionBlocker(
                    code=BLOCKED_BY_STRADDLING_ROW,
                    label=f"{label}.{key.name}",
                    count=outside,
                    detail=f"also holds a {related._meta.label} outside this matter",
                    matters=_matters_of(related, far),
                )
            )
    return blockers


def _evidence_keys(owned: _Owned) -> tuple[str, ...]:
    """Canonical evidence objects held by rows this deletion removes.

    Read through ``EVIDENCE_REFERENCES`` rather than through a second definition
    of "evidence", so a future holder of evidence bytes is picked up here at the
    moment it is registered there — and so ``OpinionArchiveBinary`` is excluded
    for the right reason: it is a registered holder that a Matter never owns.
    """
    keys: set[str] = set()
    for reference in EVIDENCE_REFERENCES:
        model = reference.model()
        ids = sorted(owned.ids.get(model._meta.label, set()), key=str)
        for chunk in _chunked(ids):
            rows = model._base_manager.filter(pk__in=chunk).values_list(reference.field, flat=True)
            keys.update(key for key in rows if key)
    return tuple(sorted(keys))


def _derivative_keys(owned: _Owned) -> tuple[str, ...]:
    """Derived files, counted separately because they are a different promise.

    Derivatives live in their own storage class and are rebuildable from the
    evidence, which is why the evidence registry excludes them (docs/adr/0014).
    They are still stored objects this deletion leaves unreferenced.
    """
    from app.documents.models import DocumentDerivative

    ids = sorted(owned.ids.get(DocumentDerivative._meta.label, set()), key=str)
    keys: set[str] = set()
    for chunk in _chunked(ids):
        for key in DocumentDerivative._base_manager.filter(pk__in=chunk).values_list(
            "storage_key", flat=True
        ):
            if key:
                keys.add(key)
    return tuple(sorted(keys))


def _deletion_order(owned: _Owned) -> list[str]:
    """Model labels, in an order the database will accept.

    A row holding a ``PROTECT`` or ``RESTRICT`` key must be gone before the row
    it points at, and *only* those two constrain the order: a ``CASCADE`` parent
    takes its children with it and a ``SET_NULL`` pointer is cleared for free.
    That is the edge set this sorts on, which is why a deepest-first order would
    be wrong — ``submissions.Submission`` sits one step from the Matter and
    holds ``final_version`` onto a ``DocumentVersion`` two steps away.

    Kahn's algorithm, with ties broken by label so that two runs over the same
    graph delete in the same order. A cycle would be a schema in which two rows
    each protect the other, which cannot be satisfied and cannot be deleted; the
    remaining labels are appended in name order so the caller still attempts
    them and gets the database's own refusal rather than a silent skip.
    """
    labels = [label for label in owned.ids if owned.models[label] is not Matter]
    known = set(labels)
    # `after[a]` — every model `a` must be deleted before.
    after: dict[str, set[str]] = {label: set() for label in labels}
    incoming: dict[str, int] = dict.fromkeys(labels, 0)
    for label in labels:
        model = owned.models[label]
        for key in model._meta.get_fields():
            if not (key.is_relation and getattr(key, "concrete", False)):
                continue
            if not (key.many_to_one or key.one_to_one):
                continue
            if cast(Any, key).remote_field.on_delete not in (models.PROTECT, models.RESTRICT):
                continue
            related = key.related_model
            if related is None:
                continue
            target = related._meta.label
            if target not in known or target == label:
                continue
            if target not in after[label]:
                after[label].add(target)
                incoming[target] += 1

    ready = sorted(label for label in labels if not incoming[label])
    order: list[str] = []
    while ready:
        label = ready.pop(0)
        order.append(label)
        for target in sorted(after[label]):
            incoming[target] -= 1
            if not incoming[target]:
                ready.append(target)
                ready.sort()
    order.extend(sorted(set(labels) - set(order)))
    return order


def deletion_may_be_offered(matter: Matter) -> bool:
    """Whether the header may offer `Kustuta`, without walking the ownership graph.

    `plan_matter_deletion` is the authoritative answer, and it stays where the
    answer is acted on: the confirmation page renders it and `delete_matter`
    rebuilds it under the row lock. Asked on every writer's Teema page only to
    decide whether to draw one link, the walk was most of the page — 105–109
    queries, 127–205 ms (AUD-002).

    So the offer asks the blockers that are facts about this Matter's own rows,
    each one `EXISTS`, in the order the plan checks them — all in one query
    since HR-12:

    * a document under a legal hold (`BLOCKED_BY_LEGAL_HOLD`);
    * another Matter naming this one as its successor (`BLOCKED_BY_RELATED_MATTER`);
    * (a corrected entry is no longer a blocker since r107: it is anchored,
      docs/adr/0096 §4.4 as amended);
    * the cross-Matter dependencies the walk exists to find
      (`BLOCKED_BY_OUTSIDE_REFERENCE`, `BLOCKED_BY_STRADDLING_ROW`): another
      Matter's opinion standing on a version filed here, another Matter citing
      an opinion of this one as background, and an e-mail attachment link that
      joins a version here to one elsewhere.

    A blocker none of these names — a structural one a future relation adds
    before this list learns it — is still refused, by the confirmation page and
    by `delete_matter`, exactly as before (docs/adr/0120 §7, amended
    2026-10-10). The offer can only be wrong towards offering; it never hides
    a deletion that could succeed.
    """
    from app.documents.derivatives import EmailAttachmentLink
    from app.documents.models import Document
    from app.related_materials.models import MatterBackgroundMaterial
    from app.submissions.models import Submission

    pk = matter.pk
    blocked = (
        Document._base_manager.filter(matter_id=pk, legal_hold=True),
        # Live predecessors only, as `_related_matters` counts them (QA-20).
        Matter.objects.filter(superseded_by=pk).exclude(pk=pk),
        Submission._base_manager.filter(final_version__document__matter_id=pk).exclude(
            matter_id=pk
        ),
        MatterBackgroundMaterial._base_manager.filter(submission__matter_id=pk).exclude(
            matter_id=pk
        ),
        EmailAttachmentLink._base_manager.filter(parent_version__document__matter_id=pk).exclude(
            attachment_version__document__matter_id=pk
        ),
        EmailAttachmentLink._base_manager.filter(
            attachment_version__document__matter_id=pk
        ).exclude(parent_version__document__matter_id=pk),
    )
    # **One statement, not one per blocker** (HR-12, health review 2026-11-23):
    # the same `EXISTS` questions, OR-ed in the `WHERE` of a single read of this
    # Matter's own row. Seven round trips on every Teema page a department head
    # opened became one; what is asked, and so what is offered, is unchanged.
    # `_base_manager`, so the row is found whatever a default manager hides —
    # the question is about the blockers, never about the Matter's own state.
    any_blocker = models.Q()
    for queryset in blocked:
        any_blocker |= models.Q(models.Exists(queryset))
    return not Matter._base_manager.filter(pk=pk).filter(any_blocker).exists()


def plan_matter_deletion(
    matter: Matter, *, ignore_rows: dict[str, set[Any]] | None = None
) -> DeletionPlan:
    """Inventory what deleting this Matter would do. Reads only.

    Deterministic by construction: every collection is a set of primary keys and
    every reported sequence is sorted by a stable label, so a plan taken to
    render the confirmation page is comparable with the one taken under the lock
    a moment later.
    """
    owned = _collect_owned(matter)
    # Rows another operation removes before this deletion runs (the source
    # replacement's pair rows between two retiring Teemad): the plan is the plan
    # of the deletion that will actually happen, so they are not in it.
    for label, ignored in (ignore_rows or {}).items():
        if label in owned.ids:
            wanted = {str(pk) for pk in ignored}
            owned.ids[label] -= {pk for pk in owned.ids[label] if str(pk) in wanted}
            if not owned.ids[label]:
                del owned.ids[label]  # as if the walk had never found any
    blockers = (
        _legal_holds(owned)
        + _related_matters(matter)
        + _append_only_blockers(owned)
        + _outside_references(owned)
        + _straddling_rows(owned)
    )
    removed: list[RowGroup] = []
    retained: list[RowGroup] = []
    for label in sorted(owned.ids):
        model = owned.models[label]
        if model is Matter:
            continue
        group = RowGroup(label=label, count=len(owned.ids[label]))
        if _retained(model, label, owned):
            retained.append(group)
        else:
            removed.append(group)
    evidence_keys = _evidence_keys(owned)
    derivative_keys = _derivative_keys(owned)
    return DeletionPlan(
        matter_id=matter.pk,
        owned=tuple(removed),
        retained=tuple(retained),
        evidence_keys=evidence_keys,
        derivative_keys=derivative_keys,
        blockers=tuple(sorted(blockers)),
        sent_opinions=_sent_opinions(owned),
        withdrawn_opinions=_sent_opinions(owned, standing=False),
        anchored_entries=len(_anchored_entry_ids(owned)),
        digest=_plan_digest(matter, owned, evidence_keys),
    )


def _anchored_entry_ids(owned: _Owned) -> set[Any]:
    """The owned entries that have revisions — those cannot be deleted (r107)."""
    from app.matters.models import EntryRevision

    ids = sorted(owned.ids.get(ENTRY_LABEL, set()), key=str)
    found: set[Any] = set()
    for chunk in _chunked(ids):
        found.update(
            EntryRevision._base_manager.filter(entry_id__in=chunk).values_list(
                "entry_id", flat=True
            )
        )
    return found


def _scrub_entry_anchors(ids: Iterable[Any], when: Any, actor: Any) -> None:
    """Make an anchored entry unable to pass for a business record.

    `update()`, so no signal re-projects it; removed, so `visible_to` — the one
    chokepoint every list, count, search projection, statistic and MCP read
    passes through — never returns it. The text, link, organisation and author
    are cleared: the row is a technical anchor for the append-only revisions
    and says nothing itself (r107, docs/adr/0096 §4.4 as amended).
    """
    from app.matters.models import Entry

    for chunk in _chunked(sorted(ids, key=str)):
        Entry._base_manager.filter(pk__in=chunk).update(
            body=ENTRY_ANCHOR_BODY,
            url="",
            organisation=None,
            author=None,
            removed_at=when,
            removed_by=getattr(actor, "pk", None),
            updated_at=when,
        )


def _sent_opinions(owned: _Owned, *, standing: bool | None = None) -> int:
    """How many of the owned opinions carry final evidence — a recorded send.

    Withdrawn and superseded opinions were sent too, and their evidence goes
    with the Teema just the same, so they count; a draft does not. A
    deleted opinion (`REGISTERED_IN_ERROR`) keeps its file and so
    counts here as well, which is why the dialog says «lõpliku failiga
    arvamust» rather than «välja saadetud» (TQ-A-09): that letter never went.
    The number and the audit row's ``sent_opinions`` key are unchanged.

    ``standing=False`` counts only those withdrawn or deleted.
    """
    from app.submissions.enums import SubmissionStatus
    from app.submissions.models import Submission

    ids = sorted(owned.ids.get(Submission._meta.label, set()), key=str)
    gone = (SubmissionStatus.WITHDRAWN, SubmissionStatus.REGISTERED_IN_ERROR)
    sent = 0
    for chunk in _chunked(ids):
        rows = Submission._base_manager.filter(pk__in=chunk, sent_at__isnull=False).exclude(
            status=SubmissionStatus.DRAFT
        )
        if standing is False:
            rows = rows.filter(status__in=gone)
        sent += rows.count()
    return sent


#: Rows that are rebuilt from the evidence rather than written by a person, and
#: so are not part of what a confirmation describes (`_plan_digest`). They are
#: still deleted with the Teema.
DERIVED_DATA: frozenset[str] = frozenset(
    {"documents.DocumentDerivative", "documents.DocumentTextFragment"}
)


def _plan_digest(
    matter: Matter,
    owned: _Owned,
    evidence_keys: Sequence[str],
) -> str:
    """What the person is agreeing to, reduced to one comparable value.

    The primary keys of every *removed* row, per model, and every stored object
    key. Counts alone would not do: a note deleted and another added leaves
    every count where it was and still changes what goes. The retained audit
    rows are left out on purpose — writing one is not new content, and the
    deletion itself writes one — and so is derived data (`DERIVED_DATA`, the
    search projection): a search refresh or an extraction run finishing while
    the dialog is open re-creates rows nobody wrote, and refusing the person's
    confirmation over it would be a refusal they cannot understand.
    """
    hasher = hashlib.sha256()
    hasher.update(f"matter:{matter.pk}|".encode())
    for label in sorted(owned.ids):
        model = owned.models[label]
        if model is Matter or _retained(model, label, owned):
            continue
        if label in DERIVED_DATA or model._meta.app_label == "search":
            continue
        ids = ",".join(sorted(str(pk) for pk in owned.ids[label]))
        hasher.update(f"{label}:{ids}|".encode())
    hasher.update(("evidence:" + ",".join(evidence_keys) + "|").encode())
    return hasher.hexdigest()


def _still_referenced_evidence(key: str) -> bool:
    """Whether any canonical row anywhere still names this evidence object.

    Asked after the commit, of the database the deletion left behind. Every
    `DocumentVersion` key is minted per version today, so a key this Matter
    owned is normally referenced by nothing once its rows are gone — but the
    opinion archive deduplicates by hash, a restore or an import may copy a
    key, and a future holder may share one. The bytes are the one thing this
    operation cannot take back, so a key that *anything* still names is left
    exactly where it is (docs/adr/0165 §6).
    """
    for reference in EVIDENCE_REFERENCES:
        if reference.model()._base_manager.filter(**{reference.field: key}).exists():
            return True
    return False


def _still_referenced_derivative(key: str) -> bool:
    """The same question for a derived file, through the one model that names them."""
    from app.documents.models import DocumentDerivative

    return DocumentDerivative._base_manager.filter(storage_key=key).exists()


def _forget_storage(
    evidence_keys: Sequence[str],
    derivative_keys: Sequence[str] = (),
    *,
    matter_id: Any = None,
    actor_id: Any = None,
) -> tuple[str, ...]:
    """Best effort, after the commit, with the pruners as the guarantee.

    Storage cleanup is deliberately *not* part of the transaction. The bytes are
    outside PostgreSQL and cannot be rolled back, so deleting them before the
    commit would destroy evidence a rollback then claims still exists.

    **Each key through its own store.** Evidence and derivatives are two storage
    classes with two roots (docs/adr/0014), and a key means nothing outside the
    store that issued it. Every key used to be deleted through the evidence
    store, where a derivative key names nothing — so each delete "succeeded"
    without an error and every PDF render and downscaled image of a deleted
    Teema stayed on disk, in the backups and on the appdata share (ENG-032).
    Which store a key belongs to is known from the row it was read off
    (`DeletionPlan.evidence_keys` / `.derivative_keys`), never guessed from its
    shape.

    **A key something still names is never deleted** (docs/adr/0165 §6). The
    rows this deletion removed are gone by now, so a remaining reference is a
    row outside this Teema — shared bytes — and those stay.

    **A failure is recorded, not lost** (docs/adr/0165 §7). The database is
    already consistent — nothing points at the object — so the only thing a
    failed delete leaves is disk. The keys that failed go into one
    `MATTER_DELETION_STORAGE_PENDING` security event (keys only: they are
    `<matter id>/<document id>/<version>` paths, not names), and
    ``prune_orphaned_evidence`` / ``prune_orphaned_derivatives`` reclaim them on
    their next run. Returns the keys that failed, for the tests.
    """
    from app.documents.extraction.orchestrator import derivative_storage
    from app.documents.services import evidence_storage

    failed: dict[str, list[str]] = {"evidence": [], "derivative": []}
    for label, storage_for, keys, pruner, referenced in (
        (
            "evidence",
            evidence_storage,
            evidence_keys,
            "prune_orphaned_evidence",
            _still_referenced_evidence,
        ),
        (
            "derivative",
            derivative_storage,
            derivative_keys,
            "prune_orphaned_derivatives",
            _still_referenced_derivative,
        ),
    ):
        if not keys:
            continue
        storage = storage_for()
        for key in keys:
            try:
                if referenced(key):
                    continue
                storage.delete(key)
            except Exception:
                failed[label].append(key)
                logger.warning(
                    "matter deletion could not remove %s object %s; "
                    "it is unreferenced and %s will reclaim it",
                    label,
                    key,
                    pruner,
                    extra={"storage_key": key},
                )
    if failed["evidence"] or failed["derivative"]:
        try:
            record_security_event(
                event_type=SecurityEventType.MATTER_DELETION_STORAGE_PENDING,
                actor=_user_or_none(actor_id),
                subject=Matter.all_objects.filter(pk=matter_id).first() if matter_id else None,
                succeeded=False,
                detail={
                    "evidence_keys": failed["evidence"],
                    "derivative_keys": failed["derivative"],
                    "retry": "prune_orphaned_evidence / prune_orphaned_derivatives",
                },
            )
        except Exception:  # pragma: no cover - the log line above is the fallback
            logger.exception("matter deletion could not record its pending storage cleanup")
    return tuple(failed["evidence"] + failed["derivative"])


def _user_or_none(user_id: Any) -> Any:
    if user_id is None:
        return None
    from django.contrib.auth import get_user_model

    return get_user_model()._base_manager.filter(pk=user_id).first()


def may_delete_permanently(user: Any) -> bool:
    """Whether this person may permanently delete a Teema (docs/adr/0165 §2).

    An explicit capability, not a role check and not "administrator implies":
    the department head holds it by default, a business writer may be granted
    it individually, and a SPECIALIST or a technical ADMINISTRATOR without that
    grant does not. The shared-gate visitor and anybody not acting hold nothing
    (`app.core.authorization.has_capability`).
    """
    return has_capability(user, Capability.DELETE_MATTERS)


def record_refused_deletion(
    *, actor: Any, matter_id: Any, ip_address: str | None = None, user_agent: str = ""
) -> None:
    """A trace for a deletion POST from somebody without the capability.

    `ACCESS_REFUSED`, as for every other security-sensitive request refused at
    the boundary: somebody probing it leaves a row. The Matter id as given in
    the address and nothing about the Matter itself — not even whether it
    exists.
    """
    record_security_event(
        event_type=SecurityEventType.ACCESS_REFUSED,
        actor=actor if getattr(actor, "is_authenticated", False) else None,
        ip_address=ip_address,
        user_agent=user_agent,
        succeeded=False,
        detail={"operation": Capability.DELETE_MATTERS.value, "matter_id": str(matter_id)},
    )


def _deletion_counts(plan: DeletionPlan) -> dict[str, int]:
    """The counts the audit keeps — numbers per kind of record, nothing else."""
    return {
        "documents": plan.count_of("documents.Document"),
        "opinions": plan.count_of("submissions.Submission"),
        "sent_opinions": plan.sent_opinions,
        "engagements": plan.count_of("matters.MatterEngagement"),
        "entries": plan.count_of("matters.Entry"),
        "entries_kept_as_anchor": plan.anchored_entries,
        "evidence_objects": len(plan.evidence_keys),
        "derivative_objects": len(plan.derivative_keys),
    }


def delete_matter(
    *,
    matter: Matter,
    actor: Any = None,
    expected_digest: str | None = None,
    ip_address: str | None = None,
    user_agent: str = "",
    provenance: dict[str, Any] | None = None,
    forget_storage: bool = True,
    retain: frozenset[str] = frozenset(),
) -> DeletionPlan:
    """Delete one Teema. All of it, or none of it.

    **This is the operation, not the permission.** It does not ask who the
    actor is; `permanently_delete_matter` does, and it is the only door the
    product opens onto this function (tests/test_permanent_deletion.py guards
    that no other module calls it).

    The locking is the canonical order and nothing more: the Matter is taken
    ``FOR NO KEY UPDATE`` — the strength every write in this codebase takes on a
    Matter, so that inserting a child row still goes through — and the owned
    rows are removed underneath it. Anything that arrives afterwards asks
    `Matter.objects` for a row the default manager no longer returns and is
    refused by the surface it arrived at.

    **The plan is rebuilt under the lock.** The one rendered on the confirmation
    page was true when it was drawn; a legal hold, a joint submission or a
    second Matter naming this one may have appeared while somebody was reading
    it, and the refusal has to be decided against the database the deletion is
    about to act on. With ``expected_digest`` the rebuilt plan must also be the
    *same* plan the person confirmed, row for row, or the deletion is refused
    with `DeletionConfirmationStale` (docs/adr/0165 §4).

    Raises `DomainError` when the deletion refuses. Nothing is written in that
    case — the refusal happens before the first delete, inside the transaction,
    so there is no partial state to undo. Any failure *during* the deletion
    rolls the whole transaction back, and no stored object has been touched
    yet: bytes are removed only after the commit.

    Three parameters exist for the one system operation that is not a person's
    deletion (`retire_for_source_replacement`, docs/adr/0203) and default to the
    product's behaviour: ``provenance`` is carried on both deletion events;
    ``forget_storage=False`` leaves the stored bytes as orphans (reclaimed only
    by the pruners, a separate decision); ``retain`` keeps provenance rows
    (`RETAINABLE_PROVENANCE` only) under the tombstone. None of them weakens a
    blocker, the digest check or the order of the purge.
    """
    if not retain <= RETAINABLE_PROVENANCE:
        raise DomainError(DELETION_REFUSED)
    with transaction.atomic():
        try:
            locked = Matter.all_objects.select_for_update(no_key=True).get(pk=matter.pk)
        except Matter.DoesNotExist as error:  # pragma: no cover - defensive
            raise DomainError(DELETION_REFUSED) from error
        if locked.deleted_at is not None:
            # Somebody else won the race. Saying so is honest and is not an
            # error the reader can act on differently, so it reads as done —
            # and nothing is written twice.
            return DeletionPlan(matter_id=locked.pk)

        # Then the Teema's Lovable state, before anything is read of what it owns: the
        # synchronisation records its run holding that row, and what it writes
        # there belongs to the plan below.
        list(apps.get_model(LOVABLE_SYNC_STATE).objects.select_for_update().filter(matter=locked))

        plan = plan_matter_deletion(locked)
        if plan.is_blocked:
            raise DomainError(" ".join((DELETION_REFUSED, *plan.refusals)))
        if expected_digest is not None and expected_digest != plan.digest:
            raise DeletionConfirmationStale(DELETION_CONFIRMATION_STALE)

        owned = _collect_owned(locked)
        reference = locked.display_reference
        # A Lovable cohort member leaves its cohort with its Teema (audit 2026-11
        # C-L-04): its state is read here, before the purge removes it, with its
        # membership of the cohort proven (or recorded from the cohort's
        # provenance) while that still exists (REL-01), and the
        # retirement is recorded beside the MATTER_DELETED event below. The
        # replacement retires whole cohorts through its own enrolment instead
        # (docs/adr/0203 §3).
        cohort_members = (
            []
            if (provenance or {}).get("source") == SOURCE_REPLACEMENT
            else _lovable_cohort_members(owned)
        )

        # **The tombstone is marked first, and that ordering is load-bearing.**
        #
        # `app.search.signals` re-projects a Matter when one of its children is
        # deleted, and `indexable_matters()` reads `Matter.objects`. Marked
        # first, the Matter is already outside that manager, so every refresh
        # the purge provokes finds nothing and writes nothing. Marked last, the
        # first `Entry` removed would put a fresh `SearchDocument` back — which
        # is exactly what happened, and what a reader would have seen in the
        # register's search for a Teema that no longer exists.
        #
        # `update()` rather than `save()`, so no `post_save` fires and the
        # indexer is never asked about a row mid-deletion. Indexing is suspended
        # over the loop as well: the refreshes would all be no-ops now, and
        # doing nothing is cheaper than proving it several dozen times.
        #
        # **And the row stops saying what it was about** (docs/adr/0165 §5).
        # The tombstone exists because the audit trail points at it; its title
        # and summaries are the deleted business content and do not stay.
        deleted_at = timezone.now()
        Matter.all_objects.filter(pk=locked.pk).update(
            deleted_at=deleted_at,
            deleted_by=getattr(actor, "pk", None),
            updated_at=deleted_at,
            title=TOMBSTONE_TITLE,
            **dict.fromkeys(TOMBSTONE_BLANKED_FIELDS, ""),
            **{name: [] for name in TOMBSTONE_EMPTIED_LISTS},
        )

        # Before the purge: a receiver that changes other Teemad's rows locks them and this
        # Teema's own in one order, which it no longer could once its own were removed.
        matter_deleted_for_good.send(sender=Matter, matter_id=locked.pk)

        with suspend_indexing():
            for label in _deletion_order(owned):
                model = owned.models[label]
                if (
                    issubclass(model, AppendOnlyModel)
                    or label in RETAINED_WITH_AUDIT
                    or label in retain
                ):
                    # Retained under the tombstone. Only the direct audit
                    # children — and the `Hetkeseis` periods they point at —
                    # reach this line; anything else append-only was a blocker.
                    continue
                ids = sorted(owned.ids[label], key=str)
                if label == ENTRY_LABEL:
                    # A corrected entry's revisions are append-only, so the row
                    # cannot be deleted: it stays, scrubbed and removed.
                    anchored = _anchored_entry_ids(owned)
                    _scrub_entry_anchors(anchored, deleted_at, actor)
                    ids = [pk for pk in ids if pk not in anchored]
                for chunk in _chunked(ids):
                    model._base_manager.filter(pk__in=chunk).delete()

        # The projection, once more and unconditionally, through the search
        # app's own door. The two guards above make this a no-op, and it is here
        # because «a deleted Teema disappears from search at once» is a promise
        # to a reader rather than a property of whichever signal handlers happen
        # to exist next year.
        #
        # `forget_matter` rather than a `SearchDocument` query: no module
        # outside `app.search` may name that table, which is the rule that keeps
        # business state from depending on derived data
        # (tests/test_search_reliability.py).
        forget_matter(locked.pk)
        # The audit rows point at the tombstone and are the thing that keeps it
        # from ever being removed — which is the architecture stating its own
        # reason. Written last, so they describe a deletion that happened.
        #
        # **Minimal by design** (docs/adr/0165 §5): who, when, which Matter id
        # and reference, and how much went. No title, no summary, no file name.
        counts = _deletion_counts(plan)
        deletion_event = record_change_event(
            event_type=ChangeEventType.MATTER_DELETED,
            matter=locked,
            actor=actor,
            summary="Teema kustutati jäädavalt",
            payload={
                "reference": reference,
                "counts": counts,
                "rows": {group.label: group.count for group in plan.owned},
                **({"provenance": provenance} if provenance else {}),
            },
        )
        if cohort_members:
            _retire_lovable_cohort_members(locked, cohort_members, deletion_event, actor)
        record_security_event(
            event_type=SecurityEventType.MATTER_DELETED,
            actor=actor,
            subject=locked,
            ip_address=ip_address,
            user_agent=user_agent,
            detail={
                "reference": reference,
                "counts": counts,
                **({"provenance": provenance} if provenance else {}),
            },
        )
        matter_id = locked.pk
        actor_id = getattr(actor, "pk", None)
        if forget_storage:
            transaction.on_commit(
                lambda: _forget_storage(
                    plan.evidence_keys,
                    plan.derivative_keys,
                    matter_id=matter_id,
                    actor_id=actor_id,
                )
            )
    return plan


#: The Lovable synchronisation's per-Teema state (docs/adr/0192). The purge removes
#: it with its Teema; the member's retirement from its cohort is recorded with
#: the deletion (`app.legacy_import.lovable_sync_retirement`, audit 2026-11 C-L-04).
LOVABLE_SYNC_STATE = "legacy_import.LovableSyncState"


def _lovable_cohort_members(owned: _Owned) -> list[Any]:
    """The cohort states this deletion will remove, read before it does."""
    ids = owned.ids.get(LOVABLE_SYNC_STATE)
    if not ids:
        return []
    from app.legacy_import import lovable_sync_retirement

    return lovable_sync_retirement.members_of(ids)


def _retire_lovable_cohort_members(
    matter: Matter, members: list[Any], deletion_event: Any, actor: Any
) -> None:
    """Each removed state's member leaves its cohort, attributed to this deletion."""
    from app.legacy_import import lovable_sync_retirement

    lovable_sync_retirement.record_for_deletion(
        matter=matter, members=members, deletion_event=deletion_event, actor=actor
    )


#: Owned rows the source replacement keeps under a tombstone: the pilots'
#: provenance records, which say what an import wrote (docs/adr/0203 §2).
RETAINABLE_PROVENANCE: frozenset[str] = frozenset({"legacy_import.EvidencePilotRecord"})
#: The provenance source the replacement names; nothing else uses this door.
SOURCE_REPLACEMENT = "LOVABLE_REPLACEMENT"


def retire_for_source_replacement(
    *, matter: Matter, provenance: dict[str, Any], expected_digest: str
) -> DeletionPlan:
    """Retire one Teema for the source-authoritative replacement (docs/adr/0203 §1).

    The second door onto `delete_matter`, and a system one: no person, so
    ``actor=None``, with the replacement's provenance on both deletion events
    instead. Every blocker and the digest the approved plan recorded still
    apply. The stored bytes are **not** deleted — they stay as orphans, so a
    database restore reverses the replacement completely — and the pilots'
    provenance records stay under the tombstone. Called only from
    `app.legacy_import.lovable_pilot` inside its gated, locked transaction.
    """
    if (provenance or {}).get("source") != SOURCE_REPLACEMENT or not expected_digest:
        raise DomainError(DELETION_REFUSED)
    return delete_matter(
        matter=matter,
        actor=None,
        expected_digest=expected_digest,
        provenance=provenance,
        forget_storage=False,
        retain=RETAINABLE_PROVENANCE,
    )


#: The provenance source the undo below names; nothing else uses this door.
ONENOTE_ARCHIVE_UNDO = "ONENOTE_ARCHIVE_UNDO"


def undo_onenote_archive(
    *, matters: Sequence[tuple[Matter, str]], provenance: dict[str, Any]
) -> list[DeletionPlan]:
    """Take back the archive Teemad one import made from OneNote pages (docs/adr/0285).

    The third door onto `delete_matter`, a system one like the replacement's: no
    person, the undo's provenance on both deletion events, every blocker and each
    plan's digest still applied. All of ``matters`` or none, and only Teemad that
    carry the import's own mark. The stored bytes stay as orphans, so a database
    restore reverses it. Called only from `app.legacy_import.onenote_archive_teemad`,
    which has proven the journal and that nobody worked on them.
    """
    if (provenance or {}).get("source") != ONENOTE_ARCHIVE_UNDO:
        raise DomainError(DELETION_REFUSED)
    with transaction.atomic():
        marked = set(
            Matter.objects.made_from_onenote_page()
            .filter(pk__in=[matter.pk for matter, _ in matters])
            .values_list("pk", flat=True)
        )
        if any(matter.pk not in marked or not digest for matter, digest in matters):
            raise DomainError(DELETION_REFUSED)
        return [
            delete_matter(
                matter=matter,
                actor=None,
                expected_digest=digest,
                provenance=provenance,
                forget_storage=False,
            )
            for matter, digest in matters
        ]


def permanently_delete_matter(
    *,
    matter: Matter,
    actor: Any,
    confirmation: str,
    ip_address: str | None = None,
    user_agent: str = "",
) -> DeletionPlan:
    """`Kustuta jäädavalt` — the authorised, confirmed deletion (docs/adr/0165).

    The one entry point the product uses. In order, each refusal before any
    write:

    1. **The capability.** `may_delete_permanently`, or `PermissionDenied` — a
       SPECIALIST or a technical ADMINISTRATOR without an explicit grant is
       refused here whatever route they reached it by.
    2. **A confirmation.** The digest the confirmation dialog was drawn with;
       none at all is refused, because a POST that never showed the person what
       would go is not a confirmation.
    3. **The same confirmation.** `delete_matter` rebuilds the plan under the
       row lock and refuses a digest that no longer matches it.
    """
    if not may_delete_permanently(actor):
        raise PermissionDenied
    if not (confirmation or "").strip():
        raise DomainError(DELETION_CONFIRMATION_MISSING)
    return delete_matter(
        matter=matter,
        actor=actor,
        expected_digest=confirmation.strip(),
        ip_address=ip_address,
        user_agent=user_agent,
    )
