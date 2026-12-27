"""Changing the fields of a Teema: its track, senders and addressee, dates, position,
summary, title, tags, policy areas and legal instruments; the personal note; and
the revision tokens that refuse a stale save.

The rules for all services are at the top of `app/matters/service_support.py`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from typing import Any

from django.db import transaction
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.services import record_change_event
from app.core.errors import DomainError
from app.matters.enums import (
    TagAssignmentSource,
)
from app.matters.locks import (
    lock_matter_for_write,
)
from app.matters.models import (
    Matter,
    MatterPersonalNote,
    TagAssignment,
)
from app.matters.service_support import (
    _UNSET,
    normalize_source_organisations,
    refuse_several_legal_instruments,
)
from app.matters.source_ownership import refuse_source_owned_change
from app.workflow.enums import Track


@transaction.atomic
def change_track(
    *,
    matter: Matter,
    track: str,
    actor: Any = None,
    provenance: dict[str, Any] | None = None,
) -> Matter:
    """`Menetlusliik`. ``provenance`` names the run of a change no person made
    (the Lovable synchronisation, docs/adr/0213 §10.9), nested on the event."""
    if track and track not in Track.values:
        raise DomainError(f"Tundmatu menetlusliik {track!r}.")
    previous = matter.track
    if previous == track:
        return matter
    if (previous == Track.KODA_INITIATIVE) != (track == Track.KODA_INITIATIVE):
        # Whether it is a Chamber initiative is Lovable's `koja_ettepanek` on a
        # synchronised Teema (audit 2026-11-11 TL-01); the other tracks are not.
        refuse_source_owned_change(matter, "track", actor=actor)

    matter.track = track
    matter.save(update_fields=["track", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_TRACK_CHANGED,
        matter=matter,
        actor=actor,
        obj=matter,
        payload={
            "from": previous,
            "to": track,
            **({"provenance": provenance} if provenance else {}),
        },
    )
    return matter


def _sender_payload(organisations: Sequence[Any]) -> dict[str, Any]:
    """How a sender set is written into an audit payload.

    Sorted by name, with the primary keys beside the names. The ordering is
    explicit rather than inherited from whatever order the join table handed
    back, so re-reading the same set twice produces the same event body and a
    diff between two events means something actually moved.
    """
    ordered = sorted(
        organisations, key=lambda organisation: (organisation.name, str(organisation.pk))
    )
    return {
        "ids": [str(organisation.pk) for organisation in ordered],
        "names": [organisation.name for organisation in ordered],
    }


def resolve_addressee(*, chosen: Any, typed_name: str) -> Any:
    """The one addressee a Teema form asked for, from a choice and a typed name.

    Both Teema forms — `Uus teema` and `Muuda teemat` — offer the same two ways
    to answer one question, so the precedence between them is written once here
    rather than twice in two views.

    **A typed name wins over the chosen chip.** That is not a preference, it is
    the only rule that makes `Muuda teemat` work: its radio group always carries
    the addressee the Matter already has, so a rule that let the chip win would
    make replacing that addressee by typing a new name impossible — the very
    case this feature exists for. Typing into a field explicitly labelled for a
    new institution is a deliberate act; leaving the previous answer selected is
    not.

    What cannot reach this function is the disclosure's **search box**, which
    posts nothing at all and stays a client-side filter over the choices already
    rendered. That is deliberate: a half-typed «Kliima» left behind after
    somebody selected `Kliimaministeerium` from the filtered list must never
    become an institution of its own.

    Resolution itself is `app.organisations.services.resolve_organisation_name`
    and is not restated here — reuse an exact or alias match, create a genuinely
    new body, refuse an ambiguous spelling. It runs inside the caller's
    transaction, so a Teema save refused afterwards leaves no institution behind.
    """
    from app.organisations.services import resolve_organisation_name

    resolved = resolve_organisation_name(name=typed_name)
    if resolved is not None:
        return resolved
    return chosen


def resolve_source_organisations(*, chosen: Any, typed_name: str) -> list[Any]:
    """The sender set a Teema form asked for, from ticked chips and a typed name.

    **This replaces a rule, not just a control.** Until now the sender field was
    existing-organisations-only, and every sender surface said so:

        Kui saatjat siin ei ole, tuleb asutus enne lisada asutuste alla —
        teema vormilt uut asutust ei teki.

    The decision behind that sentence was that adding an institution is a
    deliberate act on reference data rather than a side effect of filing a
    matter. It is withdrawn, for the reason the addressee side was changed
    first: nobody abandoned a half-filled Teema, navigated to Asutused, created
    a body and came back to find it again. They filed the Teema with no sender,
    and the register lost the fact rather than gaining a considered one
    (docs/adr/0063).

    What is *not* withdrawn is the rule that keeps the catalogue honest, and it
    is not restated here: `resolve_organisation_name` reuses an exact or alias
    match, creates only a genuinely new body, and refuses a spelling that
    already names two. One definition, shared with the addressee field and with
    an opinion's recipients (`organisations.services.resolve_recipients`).

    **The sender relation is plural, so this is a union rather than a
    precedence.** That is the one place it differs from `resolve_addressee`,
    where a typed name has to win because the chip group always carries the
    value the Matter already has and nothing could otherwise replace it. A
    sender does not need replacing — «Euroopa Komisjon» ticked and «Eesti
    Näidisliit» typed is a Matter that arrived from both — so the typed name is
    added. A body reached twice, ticked and then typed, is one sender:
    `resolve_recipients` deduplicates by identity, which is also what
    `MatterSourceOrganisation` enforces.

    Runs inside the caller's transaction. A save refused after this point — a
    rejected attachment, a refused next action — leaves no institution behind.
    """
    from app.organisations.services import resolve_recipients

    return resolve_recipients(
        chosen=list(chosen or []),
        typed_names=[typed_name] if (typed_name or "").strip() else [],
    )


@transaction.atomic
def set_organisations(
    *,
    matter: Matter,
    source_organisations: Any = _UNSET,
    addressee_organisation: Any = _UNSET,
    actor: Any = None,
) -> Matter:
    """Set who the Matter came from and who it is addressed to.

    These are two different facts and are never unified. The register's own
    history is the argument: the counterparty column changed meaning from
    `KELLELT` to `KELLELE` in 2020, so merging them on name similarity would
    silently invert the direction of a decade of records
    (master specification 2.1, 19.3).

    The sender side is a *set* and the addressee side is a single organisation.
    ``_UNSET`` still means "leave this alone" on both, and on the sender side it
    is emphatically not the same as ``[]`` — one is an inline edit of the
    deadline that happened to reach this function, the other is somebody
    clearing the sender list on purpose (Agent-E brief 20).
    """
    changed: dict[str, Any] = {}
    fields: list[str] = []
    new_senders: list[Any] | None = None

    # The Matter first, for the reason `set_policy_areas` gives: `.set()` below
    # refreshes the search projection before the Matter row is saved, and two
    # overlapping saves must queue here rather than on the projection (ENG-029).
    # The comparison reads the locked row, not the caller's instance.
    locked = lock_matter_for_write(matter.pk)

    if source_organisations is not _UNSET:
        proposed = normalize_source_organisations(source_organisations)
        current = list(locked.source_organisations.all())
        if {organisation.pk for organisation in current} != {
            organisation.pk for organisation in proposed
        }:
            changed["source_from"] = _sender_payload(current)
            changed["source_to"] = _sender_payload(proposed)
            new_senders = proposed

    if (
        addressee_organisation is not _UNSET
        and addressee_organisation != locked.addressee_organisation
    ):
        changed["addressee_from"] = getattr(locked.addressee_organisation, "name", None)
        changed["addressee_to"] = getattr(addressee_organisation, "name", None)
        matter.addressee_organisation = addressee_organisation
        fields.append("addressee_organisation")

    if not changed:
        return matter

    if new_senders is not None:
        matter.source_organisations.set(new_senders)
        # `.set()` writes the join table and nothing else, so without this the
        # Matter that just changed would still claim it had not been touched
        # since whenever somebody last edited a scalar field. A sender change is
        # a real edit and every activity surface reads `updated_at`; the save
        # below carries `updated_at` whether or not a scalar field moved
        # (brief 22).

    matter.save(update_fields=[*fields, "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_ORGANISATION_CHANGED,
        matter=matter,
        actor=actor,
        obj=matter,
        payload=changed,
    )
    return matter


@transaction.atomic
def set_matter_dates(
    *,
    matter: Matter,
    received_date: Any = _UNSET,
    actor: Any = None,
    provenance: dict[str, Any] | None = None,
) -> Matter:
    """`Saabunud`. The deadline has its own writer, which keeps its history
    (`app.matters.response_deadlines.change_response_deadline`). ``provenance``:
    as on `change_track`."""
    changed: dict[str, Any] = {}
    fields: list[str] = []

    # Never establishes a date a Chamber initiative does not have; keeping,
    # moving or clearing one it holds is a correction (docs/adr/0151 §2).
    from app.matters.initiative import refuse_new_incoming_dates

    proposed: dict[str, Any] = {}
    if received_date is not _UNSET and received_date and matter.received_date is None:
        # Establishing one: read the track under the row lock, so a colleague
        # marking the Teema as an initiative in a transaction that commits first
        # is seen here rather than after (the header editor's guard takes the
        # same lock first since docs/adr/0166; other callers take none).
        matter.track = (
            Matter.objects.select_for_update(no_key=True)
            .values_list("track", flat=True)
            .get(pk=matter.pk)
        )
    if received_date is not _UNSET:
        proposed["received_date"] = received_date
    refuse_new_incoming_dates(matter, **proposed)
    if received_date is not _UNSET and received_date != matter.received_date:
        # Lovable's on a synchronised Teema (audit 2026-11-11 TL-01).
        refuse_source_owned_change(matter, "received", actor=actor)
        changed["received_from"] = (
            matter.received_date.isoformat() if matter.received_date else None
        )
        changed["received_to"] = received_date.isoformat() if received_date else None
        matter.received_date = received_date
        fields.append("received_date")

    if not fields:
        return matter

    matter.save(update_fields=[*fields, "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_DATE_CHANGED,
        matter=matter,
        actor=actor,
        obj=matter,
        payload={**changed, **({"provenance": provenance} if provenance else {})},
    )
    return matter


@transaction.atomic
def set_position(
    *,
    matter: Matter,
    position_summary: str | None = None,
    rationale_summary: str | None = None,
    actor: Any = None,
) -> Matter:
    """Record Koda's substantive position and the reasoning behind it."""
    fields: list[str] = []
    if position_summary is not None and position_summary != matter.position_summary:
        matter.position_summary = position_summary
        fields.append("position_summary")
    if rationale_summary is not None and rationale_summary != matter.rationale_summary:
        matter.rationale_summary = rationale_summary
        fields.append("rationale_summary")

    if not fields:
        return matter

    matter.save(update_fields=[*fields, "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_POSITION_UPDATED,
        matter=matter,
        actor=actor,
        obj=matter,
        payload={"fields": fields},
    )
    return matter


@transaction.atomic
def set_brief_summary(*, matter: Matter, value: str, actor: Any = None) -> Matter:
    """Record — or clear — the plain-language `Lühikokkuvõte`.

    The one field the redesign added, and the one thing on the page a formal
    title cannot supply: what this Matter means for the companies affected.

    Audited like every other substantive edit, and audited *without its text*.
    The summary is a working description somebody will rewrite as the file
    develops; copying each version into an audit row would turn the history
    into a second, unmanaged copy of a field whose whole point is that it stays
    current (Teema redesign §6.1).
    """
    cleaned = (value or "").strip()
    # A browser posts CRLF; a summary written through an integration holds LF.
    # The line ends alone are no edit.
    if cleaned.splitlines() == (matter.brief_summary or "").strip().splitlines():
        return matter

    was_empty = not matter.brief_summary
    matter.brief_summary = cleaned
    matter.save(update_fields=["brief_summary", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_BRIEF_SUMMARY_SET,
        matter=matter,
        actor=actor,
        obj=matter,
        payload={"created": was_empty and bool(cleaned), "cleared": not cleaned},
    )
    return matter


@transaction.atomic
def set_matter_aliases(
    *,
    matter: Matter,
    aliases: Sequence[str],
    actor: Any = None,
    provenance: dict[str, Any] | None = None,
) -> Matter:
    """Replace a Teema's «Tuntud ka kui» names with ``aliases``.

    Normalised by the one rule every writer uses (`normalize_aliases`) and
    refused past its caps rather than cut, because a name silently shortened is
    a name nobody searches by. An unchanged list writes nothing.

    Audited with both lists, like a rename: a popular name is how somebody
    finds the file, and the history must say who added or took one away.
    ``provenance`` names an operation (the AI data step's import) where no
    colleague made the change. The save reindexes the Teema's search row
    through the ordinary `post_save` handler (`app.search.signals`).
    """
    from app.matters.aliases import alias_problem, normalize_aliases

    cleaned = normalize_aliases(aliases)
    problem = alias_problem(cleaned)
    if problem is not None:
        raise DomainError(problem)
    previous = list(matter.aliases or [])
    if cleaned == previous:
        return matter
    matter.aliases = cleaned
    matter.save(update_fields=["aliases", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_ALIASES_CHANGED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=(
            f"Tuntud ka kui: {', '.join(cleaned)}"[:200] if cleaned else "Tuntud ka kui eemaldatud."
        ),
        payload={"previous": previous, "current": cleaned, **(provenance or {})},
    )
    return matter


#: What a stale whole-record save of `Muuda teemat` is told. The sibling of
#: `ENTRY_EDIT_CONFLICT` and `ENGAGEMENT_EDIT_CONFLICT`, and deliberately the
#: same shape of sentence: the page names the record, not the field, because a
#: stale copy of this form is stale about all of them at once.
MATTER_EDIT_CONFLICT = "Teemat on vahepeal mujal muudetud."


class MatterEditConflict(DomainError):
    """The Matter changed elsewhere between rendering an edit form and saving it.

    Carries the row as it now stands, because a conflict a person cannot see
    the other side of is a conflict they cannot resolve — the same reasoning,
    and deliberately the same shape, as :class:`EntryEditConflict`.
    """

    def __init__(self, current: Matter) -> None:
        super().__init__(MATTER_EDIT_CONFLICT)
        self.current = current


def matter_revision_token(matter: Matter) -> str:
    """Which version of a Matter a rendered whole-record form was filled from.

    ``updated_at``, rather than a column of its own — the token
    `entry_revision_token` uses, for the same reasons: `auto_now` sets it on
    every write, PostgreSQL stores it to the microsecond so two saves cannot
    share one, and having it costs no migration.

    **It moves for the facts this form owns and for nothing else.** Every
    service `matter_edit` calls saves the Matter row, including the three that
    write only a join table — `set_organisations` already carried `updated_at`
    for exactly this reason, and `set_policy_areas` and `set_legal_instruments`
    now do too. A `Märge`, an opinion or a file does *not* touch it, so adding
    content to a Matter never makes somebody's open edit page stale. That is
    the granularity a whole-record token wants: guard the record the form
    posts, and leave the rest of the file alone.
    """
    return matter.updated_at.isoformat()


def guard_matter_revision(*, matter: Matter, expected_revision: str | None) -> Matter:
    """Lock the Matter and refuse a whole-record save filled from an older one.

    The same discipline as `edit_entry`: take the row, then read the version
    *from the locked row* rather than from the instance the caller arrived
    with, so the comparison is against what is committed rather than against
    what was on screen. Must be called inside `transaction.atomic`.

    ``FOR NO KEY UPDATE`` — the same row at the same strength as
    `lock_matter_for_evidence_integrity` and `lock_open_matter_for_business_write`
    take it, so this adds no new lock and does not change the global order
    (`app/matters/locks.py`).

    An absent ``expected_revision`` is not a conflict. A caller that has no
    token is a caller that never rendered one — an inline header control, a
    service call, a test — and refusing those would make the guard a rule about
    who may write rather than about which version they wrote against.
    """
    locked = lock_matter_for_write(matter.pk)
    if expected_revision and matter_revision_token(locked) != expected_revision:
        raise MatterEditConflict(locked)
    return locked


#: What a stale inline save of one whole-value field is told (ENG-028). The
#: inline editors each replace one value whole, so a copy rendered before a
#: colleague's save is stale about exactly that value and nothing else.
MATTER_FIELD_CONFLICT = (
    "Seda välja on vahepeal mujal muudetud. Salvestatud väärtus on nüüd näha — "
    "vaata see üle ja salvesta uuesti."
)

#: The inline editors that replace a whole value and carry a revision of it.
#: `stage` joined on 2026-10-12, when the header's `Hetkeseis` became a one-click
#: menu (docs/adr/0156): a choice made on a stale page must not overwrite the
#: stage a colleague set meanwhile. `owner` and `received_date` joined on
#: 2026-10-14 (QA-WORKFLOW-03, docs/adr/0166 §1): a stale `Vastutaja` choice
#: reversed a colleague's reassignment — which also notifies people and moves
#: the open and planned steps — and a stale `Saabus` overwrote their date.
GUARDED_MATTER_FIELDS = frozenset(
    {"policy_areas", "source_organisations", "brief_summary", "stage", "owner", "received_date"}
)

#: The inline `update_field` fields deliberately left without a field revision,
#: each with its reason. `tests/test_header_field_guards.py` asserts that every
#: field `update_field` accepts is in exactly one of the two sets, so a new
#: header field cannot silently arrive without a token (docs/adr/0166 §1).
UNGUARDED_MATTER_FIELDS = frozenset(
    {
        # Through `update_field` this only ever *gives a first* `Arvamuse
        # tähtaeg` (no control on the page posts it there); changing or ending
        # one goes through `response_deadline_view`, which carries
        # `deadline_revision` (app/matters/response_deadlines.py).
        "response_deadline",
        # Free text qualifying the canonical areas in the `Valdkond` slot. Not
        # part of QA-WORKFLOW-03; guarding it is a separate decision.
        "policy_area_other",
    }
)


class MatterFieldConflict(MatterEditConflict):
    """One inline whole-value field changed elsewhere since it was rendered.

    A `MatterEditConflict`, so everything that already answers a stale
    `Muuda teemat` save with 409 recognises this one, and it carries the row as
    it now stands for the same reason.
    """

    def __init__(self, current: Matter, field: str) -> None:
        DomainError.__init__(self, MATTER_FIELD_CONFLICT)
        self.current = current
        self.field = field


def matter_field_revision(matter: Matter, field: str) -> str:
    """A digest of the one value an inline editor displays and replaces.

    **Scoped to the field, not the Matter** (ENG-028). ADR 0104's token for
    `Muuda teemat` is `updated_at`, because that form posts every fact at once.
    The inline editors are three separate fragments — Valdkonnad in the header,
    Saatja in the rail, Lühikokkuvõte under the meta line — and each re-renders
    only itself after a save. A token that moved on every Matter write would
    make the Saatja box stale the moment the same person saved Valdkonnad, and
    refuse them in their own tab. What a whole-value editor must not do is
    overwrite a *different value of its own field* than the one it showed, so
    that value is what the token is.

    Read with fresh queries rather than through the instance's caches, so the
    digest describes the database and not a prefetch.
    """
    return matter_field_revisions(matter, (field,))[field]


#: The inline editors whose value is a column of the Matter's own row, and the
#: column each reads (`matter_field_revisions`).
_ROW_REVISION_COLUMNS = {
    "brief_summary": "brief_summary",
    "stage": "stage_id",
    "owner": "owner_id",
    "received_date": "received_date",
}

#: The inline editors whose value is a set of related rows.
_SET_REVISION_FIELDS = ("policy_areas", "source_organisations")


def matter_field_revisions(matter: Matter, fields: Iterable[str]) -> dict[str, str]:
    """`matter_field_revision` for several fields, the row's columns read once.

    The header draws six inline editors, and four of them (`Lühikokkuvõte`,
    `Hetkeseis`, `Vastutaja`, `Saabus`) carry a column of the Matter's own row.
    Those used to be four single-column reads of one row on every page and
    every header fragment (HR-12, health review 2026-11-23); here they are one
    fresh read of the same row, so each digest is byte-for-byte the one
    `matter_field_revision` gives for that field alone. The two sets
    (`Valdkonnad`, `Saatja`) keep one fresh read each.
    """
    wanted = list(dict.fromkeys(fields))
    unknown = [
        field
        for field in wanted
        if field not in _ROW_REVISION_COLUMNS and field not in _SET_REVISION_FIELDS
    ]
    if unknown:  # pragma: no cover - a programming error, not a request
        raise ValueError(f"no revision for {unknown[0]!r}")
    columns = [_ROW_REVISION_COLUMNS[field] for field in wanted if field in _ROW_REVISION_COLUMNS]
    row: dict[str, Any] = {}
    if columns:
        row = Matter.objects.filter(pk=matter.pk).values(*columns).first() or {}
    revisions: dict[str, str] = {}
    for field in wanted:
        if field == "policy_areas":
            parts = sorted(str(pk) for pk in matter.policy_areas.values_list("pk", flat=True))
        elif field == "source_organisations":
            parts = sorted(
                str(pk) for pk in matter.source_organisations.values_list("pk", flat=True)
            )
        elif field == "brief_summary":
            parts = [row.get("brief_summary") or ""]
        elif field == "received_date":
            received = row.get("received_date")
            parts = [received.isoformat() if received else ""]
        else:  # `stage`, `owner`: the identifier, or nothing
            parts = [str(row.get(_ROW_REVISION_COLUMNS[field]) or "")]
        revisions[field] = _field_digest(field, parts)
    return revisions


def _field_digest(field: str, parts: list[str]) -> str:
    material = "\x1f".join([field, *parts]).encode("utf-8")
    return hashlib.sha256(material).hexdigest()[:32]


def owner_revision_for(owner_id: Any) -> str:
    """`matter_field_revision(matter, "owner")` for a row whose owner is already known.

    The register draws `Määra ▾` on every unassigned row of a page, and a fresh
    query per row to learn an owner the row was just read with would be an N+1
    for nothing. The same digest of the same value, so the route's guard
    compares like with like (QA-WORKFLOW-03, docs/adr/0166 §1).
    """
    return _field_digest("owner", [str(owner_id or "")])


def guard_matter_field_revision(*, matter: Matter, field: str, expected: str | None) -> Matter:
    """Lock the Matter and refuse an inline save of a value that moved since.

    The Matter row at `FOR NO KEY UPDATE` — the same lock the set editors take
    for their search refresh (ENG-029), so one lock both decides whether the
    save is stale and serialises it against the colleague it might overwrite.
    Must be called inside `transaction.atomic`, before anything is written.

    **A missing token is a conflict here**, unlike `guard_matter_revision`.
    These forms always render one, so a POST without it came from a page older
    than the guard or from something that is not the page; accepting it would
    make the guard optional in exactly the case it exists for.
    """
    locked = lock_matter_for_write(matter.pk)
    if not expected or matter_field_revision(locked, field) != expected:
        raise MatterFieldConflict(locked, field)
    return locked


@transaction.atomic
def set_matter_title(
    *, matter: Matter, value: str, actor: Any = None, provenance: dict[str, Any] | None = None
) -> Matter:
    """Rename a Matter.

    Editable, and deliberately not editable inline in the header. A rename is
    the one change most likely to make a colleague think they are looking at a
    different file, so it belongs on the edit page beside the rest of the
    record, where somebody is already deciding what this Matter *is*.

    The title is required and stays required: a Matter with no name cannot be
    found, cited or handed over, and `create_matter` refuses one for the same
    reason (specification 3.8). Trimmed and capped exactly as creation trims and
    caps it, in one place, because two callers normalising a string two ways is
    how the same value starts comparing unequal to itself.

    Unlike `Lühikokkuvõte`, the audit payload carries both strings. The summary
    is a working description somebody rewrites as the file develops; the title
    is the handle everything else refers to, and the old one is how a person
    finds a Matter again after it stopped being called what they remember
    (Teema QA §2.4).

    What this does **not** touch: the reference, the register identity, the
    origin, or any imported provenance. A rename is a rename.

    ``provenance`` means what it means on `assign_matter`: no colleague renamed
    the file, an operation did — the nightly Lovable synchronisation
    (docs/adr/0192) — and the event says which run, from which source version.
    """
    cleaned = (value or "").strip()
    if not cleaned:
        raise DomainError("Teemal peab olema pealkiri.")
    cleaned = cleaned[:1000]
    if cleaned == matter.title:
        return matter
    if cleaned != (matter.title or "").strip()[:1000]:
        # Lovable's on a synchronised Teema (audit 2026-11-11 TL-01). Compared
        # the way a title is stored, so a stored title only this
        # normalisation changes — longer than the cap, or padded — is no
        # change of a person's to refuse.
        refuse_source_owned_change(matter, "title", actor=actor)

    previous = matter.title
    matter.title = cleaned
    matter.save(update_fields=["title", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_TITLE_CHANGED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=cleaned[:200],
        payload={"previous": previous, "current": cleaned, **(provenance or {})},
    )
    return matter


@transaction.atomic
def set_former_owner_name(
    *, matter: Matter, value: str, actor: Any = None, provenance: dict[str, Any] | None = None
) -> Matter:
    """Record the name of a synchronised Teema's former owner (owner decision
    14.11.2026), or clear it.

    Lovable names an owner who has no assignable Juristid account — a lawyer who
    has left the Chamber. No user is created for them, and the Teema is not
    shown as ownerless either: the name is kept as text beside «Vastutaja» and
    is searchable. Only the nightly Lovable synchronisation writes it (``actor``
    is ``None``, ``provenance`` names the run); no person has an editor for it.

    Allowed on a closed Teema, like the title: it is a description of who held
    the file, not work on it, and every Teema it exists for is closed. Trimmed
    and capped like the column; an unchanged value writes nothing.
    """
    cleaned = (value or "").strip()[:255]  # the column's max_length
    previous = matter.former_owner_name or ""
    if cleaned == previous:
        return matter
    matter.former_owner_name = cleaned
    matter.save(update_fields=["former_owner_name", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_SOURCE_FIELDS_REFRESHED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=(
            f"Endine vastutaja: {cleaned}"[:200] if cleaned else "Endine vastutaja eemaldatud."
        ),
        payload={
            "fields": ["former_owner_name"],
            "previous": previous,
            "current": cleaned,
            **(provenance or {}),
        },
    )
    return matter


@transaction.atomic
def set_tags(*, matter: Matter, tags: Sequence[Any], actor: Any = None) -> Matter:
    """Replace the Matter's Sildid with the chosen set.

    The set is replaced whole rather than diffed, like `set_policy_areas`,
    because that is what a checkbox list posts: an unticked box is simply
    absent.

    Two things this keeps that a plain `.set()` would quietly destroy.

    **Provenance.** A `TagAssignment` records *how* a tag got there — by hand,
    from the import, or from an approved rule — and who confirmed it. Rewriting
    the whole set every save would restamp an imported assignment as manual and
    lose the day somebody confirmed it, so assignments that survive the edit are
    left completely alone; only genuine additions and removals are written.

    **The one-event-per-change rule.** Adding two tags and removing one is three
    facts, and the timeline records three: `TAG_ASSIGNED` and `TAG_REMOVED`
    already exist for exactly this and there is no combined event to invent.

    Nothing here creates a `Tag`. The vocabulary is governed elsewhere and an
    edit page is not where new taxonomy gets invented (master specification
    11.2, 21.2).
    """
    # The Matter first, like every other set on this record: each assignment
    # written below refreshes the search projection (ENG-029).
    lock_matter_for_write(matter.pk)
    chosen = {tag.pk: tag for tag in tags}
    existing = {
        assignment.tag_id: assignment
        for assignment in TagAssignment.objects.filter(matter=matter).select_related("tag")
    }

    for tag_id, assignment in existing.items():
        if tag_id in chosen:
            continue
        name = assignment.tag.name_et
        assignment.delete()
        record_change_event(
            event_type=ChangeEventType.TAG_REMOVED,
            matter=matter,
            actor=actor,
            obj=matter,
            summary=name[:200],
            payload={"tag": str(tag_id)},
        )

    for tag_id, tag in chosen.items():
        if tag_id in existing:
            continue
        TagAssignment.objects.create(
            matter=matter,
            tag=tag,
            source=TagAssignmentSource.MANUAL,
            confirmed_by=actor if getattr(actor, "is_authenticated", False) else None,
            confirmed_at=timezone.now(),
        )
        record_change_event(
            event_type=ChangeEventType.TAG_ASSIGNED,
            matter=matter,
            actor=actor,
            obj=matter,
            summary=tag.name_et[:200],
            payload={"tag": str(tag_id)},
        )
    return matter


def personal_note_for(*, matter: Matter, author: Any) -> str:
    """One person's private note on one Matter, or an empty string.

    Read by user, never by visibility: there is no product surface that shows a
    colleague's notes, so there is no reader here but the author
    (app/matters/models.py, `MatterPersonalNote`).
    """
    record = personal_note_record(matter=matter, author=author)
    return record.body if record is not None else ""


def personal_note_record(*, matter: Matter, author: Any) -> MatterPersonalNote | None:
    """The row itself, for a caller that needs its body **and** when it was saved.

    The Teema rail needs both — the text goes in the box, `updated_at` goes in
    `Salvestatud HH:mm` — and reading them through two helpers would ask the same
    table the same question twice per page render (docs/adr/0074 §18).
    """
    if author is None or not getattr(author, "is_authenticated", False):
        return None
    return MatterPersonalNote.objects.filter(matter=matter, author=author).first()


#: What the reader was told when they were handed the box.
#:
#: One sentence, and it says what happened rather than what to do about it —
#: their own text is still in the textarea and the newer version is under it, so
#: the choice is theirs to make with both in front of them.
PERSONAL_NOTE_CONFLICT = "Märget on muudetud teises aknas. Sinu muudatust ei salvestatud."


class PersonalNoteConflict(DomainError):
    """The note changed elsewhere between rendering this box and saving it.

    Carries the row as it now stands, because a conflict a person cannot see the
    other side of is a conflict they cannot resolve.
    """

    def __init__(self, current: MatterPersonalNote) -> None:
        super().__init__(PERSONAL_NOTE_CONFLICT)
        self.current = current


def personal_note_revision(record: MatterPersonalNote | None) -> str:
    """Which version of the note a rendered box was filled from.

    `updated_at`, rather than a column of its own. It is set by `auto_now` on
    every write, it is already what the rail prints as `Salvestatud HH:mm`, and
    PostgreSQL stores it to the microsecond — so two saves cannot share a token
    and no migration is needed to have one. A note that has never been saved has
    no version, and the empty string says so.
    """
    return record.updated_at.isoformat() if record is not None else ""


def _same_note_text(stored: str, sent: str) -> bool:
    """Whether a stored note is the text a page says it sent.

    Compared as the form stores it: trimmed, and with one kind of line end, as
    the two ways a page sends a note write a line break differently.
    """

    def plain(text: str) -> str:
        return text.replace("\r\n", "\n").replace("\r", "\n").strip()

    return plain(stored) == plain(sent)


def save_personal_note(
    *,
    matter: Matter,
    author: Any,
    body: str,
    expected_revision: str | None = None,
    sent_before: Sequence[str] = (),
) -> MatterPersonalNote:
    """Autosave a private draft.

    Writes no `ChangeEvent` on purpose, and is the only write in the product
    that does not. It is not a business change: nothing downstream reads it, no
    statistic counts it, it never appears on the timeline and it is not
    evidence. Recording every autosave of somebody's scratch paper as
    authoritative history would bury the history it sits beside
    (Teema redesign §22.4).

    **Optimistic concurrency** (adversarial QA 2026-09-12, QA-09). Two tabs on
    one Teema is the ordinary way a lawyer works. Tab A wrote a note and saved
    it; tab B, still holding the text as it was before that, autosaved 900 ms
    after its own next keystroke — and last-write-wins overwrote A silently. No
    warning, no copy kept, and nothing anywhere from which to recover it: this
    is the only write in the product that files no history, so the overwritten
    version was simply gone. That is persisted data loss, and it is the one
    thing an autosave must not be able to do.

    So a caller that knows which version its box was filled from says so, and a
    save whose ``expected_revision`` is not the stored one raises
    :class:`PersonalNoteConflict` and **writes nothing**. What the person typed
    is theirs to keep; what the other tab saved is theirs to read; which one wins
    is not this function's decision to make, and it does not silently retry with
    the newer token either.

    ``expected_revision=None`` means «no opinion», and is not an unchecked
    door: it is for the caller that is creating a Matter and its first note in
    one act, where there is no earlier version for a second tab to be holding.

    ``sent_before`` is what the same page has already sent and had no answer to.
    A page that is left while an autosave is travelling sends its last words
    with the revision from before that autosave, and cannot know the new one. A
    stored note that is exactly such a text is this page's own earlier save, so
    writing over it loses nothing the page has not seen. Any other stored text
    is another tab's, and is refused as above.
    """
    if author is None or not getattr(author, "is_authenticated", False):
        raise DomainError("Märkmeid saab salvestada ainult sisselogitud kasutaja.")
    with transaction.atomic():
        # `no_key=True` throughout this module: a plain `FOR UPDATE` on a row
        # other transactions reference by foreign key is how the two deadlock
        # cycles in this codebase were built (app/matters/locks.py).
        locked = (
            MatterPersonalNote.objects.select_for_update(no_key=True)
            .filter(matter=matter, author=author)
            .first()
        )
        if (
            expected_revision is not None
            and personal_note_revision(locked) != expected_revision
            and not (locked and any(_same_note_text(locked.body, text) for text in sent_before))
        ):
            # Read *after* the lock, so the version compared against is the one
            # that is committed rather than the one that was on screen.
            raise PersonalNoteConflict(locked or MatterPersonalNote(matter=matter, author=author))
        if locked is None:
            # Two tabs saving the first note at once: the second waits here on
            # the unique row, and is told of the other's note like any later one.
            written, created = MatterPersonalNote.objects.select_for_update(
                no_key=True
            ).get_or_create(matter=matter, author=author, defaults={"body": body or ""})
            if created or written.body == (body or ""):
                return written
            if not any(_same_note_text(written.body, text) for text in sent_before):
                raise PersonalNoteConflict(written)
            locked = written
        locked.body = body or ""
        locked.save(update_fields=["body", "updated_at"])
        return locked


@transaction.atomic
def set_policy_areas(*, matter: Matter, policy_areas: Sequence[Any], actor: Any = None) -> Matter:
    """Replace the Matter's Valdkonnad with the chosen set.

    Inline from the Teema header, so filing a Matter correctly no longer means
    opening an edit page. The set is replaced whole rather than diffed, because
    that is what the control posts: an unticked checkbox is simply absent, so
    "none of them" and "this POST is about something else" would otherwise be
    indistinguishable — which is why the endpoint names the field in its URL.

    Retired areas are not removed here. A Matter filed years ago under
    `Halduskoormus` keeps it, because the header's control is seeded from the
    Matter's *current* areas plus the offered vocabulary, and unticking one is a
    decision somebody makes deliberately (Teema redesign §7.2).
    """
    # **The Matter first, then the set** (ENG-029). `.set()` fires the search
    # refresh from inside the join-table write, *before* the Matter row is
    # saved, so without this lock the refresh reached `SearchDocument` first:
    # two overlapping saves of one Teema then locked the projection row and the
    # Matter row in opposite orders and deadlocked, or both deleted the same
    # projection and one re-insert hit its unique index. Locked here, every
    # writer of this Teema queues on its row before touching anything else,
    # which is the order every scalar setter already had (app/matters/locks.py).
    #
    # And `before` is read from the locked row rather than from the caller's
    # instance, whose `policy_areas` may be a prefetch taken before the wait.
    locked = lock_matter_for_write(matter.pk)
    chosen = list(policy_areas)
    before = {area.pk for area in locked.policy_areas.all()}
    after = {area.pk for area in chosen}
    if before == after:
        return matter

    matter.policy_areas.set(chosen)
    # `.set()` writes the join table and nothing else, so without this the
    # Matter that just changed would still claim it had not been touched since
    # whenever somebody last edited a scalar field. `set_organisations` has
    # carried `updated_at` for that reason since brief 22; a whole-record
    # revision token makes it load-bearing here too, because a stale copy of
    # `Muuda teemat` must not be accepted as current after somebody else
    # changed exactly these (`matter_revision_token`).
    matter.save(update_fields=["updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_POLICY_AREAS_CHANGED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=", ".join(area.name_et for area in chosen)[:200],
        payload={
            "added": sorted(str(pk) for pk in after - before),
            "removed": sorted(str(pk) for pk in before - after),
        },
    )
    return matter


@transaction.atomic
def set_policy_area_other(*, matter: Matter, value: str, actor: Any = None) -> Matter:
    """Record — or clear — the free-text area beside the canonical ones.

    The counterpart to what `create_matter` accepts, so a Matter filed under
    "Muu" on the day it arrived is not stuck with whatever was typed then. Same
    trimming and same length cap, in one place, because two callers normalising
    a string two ways is how the same value starts comparing unequal to itself.

    It stays free text. Nothing here creates a `PolicyArea`, nothing creates a
    `Tag`, and no statistic counts it (Stage-2E.1 brief 20).
    """
    cleaned = (value or "").strip()[:400]
    if cleaned == matter.policy_area_other:
        return matter

    matter.policy_area_other = cleaned
    matter.save(update_fields=["policy_area_other", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_POLICY_AREA_OTHER_SET,
        matter=matter,
        actor=actor,
        obj=matter,
        # The value itself is not in the payload. A timeline entry that quotes
        # the old and new text turns an audit row into a second, unmanaged copy
        # of a field somebody may later have had a reason to clear.
        payload={"cleared": not cleaned},
    )
    return matter


@transaction.atomic
def set_legal_instruments(
    *,
    matter: Matter,
    legal_instruments: Sequence[Any],
    actor: Any = None,
    provenance: dict[str, Any] | None = None,
) -> Matter:
    """Replace the Matter's Õigusakt with the chosen set.

    The counterpart to what `create_matter` accepts, so a canonical fact
    recorded on the day a file arrived is not stuck that way. Everything about
    the shape mirrors `set_policy_areas` above, deliberately: the set is
    replaced whole rather than diffed, because an unticked checkbox is simply
    absent from a POST and "none of them" and "this request is about something
    else" would otherwise be indistinguishable.

    **A view never writes this relation directly.** The whole reason this
    function exists rather than an `matter.legal_instruments.set(...)` in the
    edit view is the change event below: a canonical classification that moved
    without one is a correction the audit trail cannot answer for (task §19).

    Returns early when nothing moved, so a save that changed a title writes one
    event rather than two.

    **A change leaves at most one** (docs/adr/0070, amendment of 2026-10-09).
    The unchanged set of a Matter that already holds several is not a change —
    that is the early return above the rule, and it is what lets `Muuda teemat`
    keep a historical classification through a save about something else.
    """
    chosen = list(legal_instruments)
    before = {item.pk for item in matter.legal_instruments.all()}
    after = {item.pk for item in chosen}
    if before == after:
        return matter
    # Lovable's on a synchronised Teema (audit 2026-11-11 TL-01).
    refuse_source_owned_change(matter, "legal_act", actor=actor)
    refuse_several_legal_instruments(chosen)

    matter.legal_instruments.set(chosen)
    # `.set()` writes the join table and nothing else, so without this the
    # Matter that just changed would still claim it had not been touched since
    # whenever somebody last edited a scalar field. `set_organisations` has
    # carried `updated_at` for that reason since brief 22; a whole-record
    # revision token makes it load-bearing here too, because a stale copy of
    # `Muuda teemat` must not be accepted as current after somebody else
    # changed exactly these (`matter_revision_token`).
    matter.save(update_fields=["updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_LEGAL_INSTRUMENTS_CHANGED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=", ".join(item.label_et for item in chosen)[:200],
        payload={
            "added": sorted(str(pk) for pk in after - before),
            "removed": sorted(str(pk) for pk in before - after),
            # Who changed it when no person did (docs/adr/0213 §10.9).
            **({"provenance": provenance} if provenance else {}),
        },
    )
    return matter


@transaction.atomic
def set_legal_instrument_other(*, matter: Matter, value: str, actor: Any = None) -> Matter:
    """Record — or clear — the free text beside the canonical instruments.

    Same trimming and same length cap as `create_matter` applies, in one place,
    because two callers normalising a string two ways is how the same value
    starts comparing unequal to itself.

    It stays free text. Nothing here creates a `LegalInstrumentType` and no
    statistic counts it as one — the rule `set_policy_area_other` follows, for
    the same reason: a taxonomy that grows from whatever somebody typed is a
    taxonomy that stops being reviewed (docs/adr/0070).
    """
    cleaned = (value or "").strip()[:400]
    if cleaned == matter.legal_instrument_other:
        return matter
    # Part of the Õigusakt on a synchronised Teema (audit 2026-11-11 TL-01).
    refuse_source_owned_change(matter, "legal_act", actor=actor)

    matter.legal_instrument_other = cleaned
    matter.save(update_fields=["legal_instrument_other", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.MATTER_LEGAL_INSTRUMENT_OTHER_SET,
        matter=matter,
        actor=actor,
        obj=matter,
        # The value itself is not in the payload, for the reason
        # `set_policy_area_other` keeps it out: a timeline entry that quotes the
        # old and new text becomes a second, unmanaged copy of a field somebody
        # may later have had a reason to clear.
        payload={"cleared": not cleaned},
    )
    return matter


@transaction.atomic
def add_source_derived_policy_areas(
    *,
    matter: Matter,
    policy_areas: Sequence[Any],
    actor: Any = None,
    provenance: dict[str, Any] | None = None,
) -> list[Any]:
    """Add canonical areas a reviewed source mapping proposed. Never removes.

    The one write path for classification derived from imported evidence, and
    deliberately narrow. It exists because the OneNote enrichment would
    otherwise reach through ``matter.policy_areas`` from a management command,
    which is the one place in this codebase where a business change would happen
    with no named use case and no audit row behind it.

    **Additive, always.** The modern taxonomy and the way the department filed
    things in OneNote are not the same classification, and a page that lived in
    one drawer is not evidence that a lawyer's own choice was wrong. An area
    somebody set by hand survives this untouched (Agent-G brief 45).

    **It creates no taxonomy.** The caller resolves a mapping to an existing
    ``PolicyArea`` or reports a configuration error; a source section that
    matches nothing stays unmapped, which is a valid answer (brief 46).

    Recorded as ``IMPORT_APPLIED`` — the event this codebase already uses for
    "an import wrote something onto this Matter" — with the mapping's identity
    in the payload. A new event type would mean an audit migration for
    vocabulary, and this one is truthful: an import applied it, and the
    provenance says which. It is not in ``TIMELINE_EVENT_TYPES``, so filing does
    not push meeting notes out of the professional narrative.

    Adding nothing raises nothing. That is what makes a second apply a no-op in
    the audit trail as well as in the data.
    """
    existing = set(matter.policy_areas.values_list("pk", flat=True))
    missing: list[Any] = []
    for area in policy_areas:
        # Deduplicated as well as filtered. Two accepted source pages filed in
        # the same place propose the same area twice, and counting that as two
        # additions would report a number the database never held.
        if area.pk in existing:
            continue
        existing.add(area.pk)
        missing.append(area)
    if not missing:
        return []

    matter.policy_areas.add(*missing)
    # `updated_at` moves, as `set_policy_areas` and `set_legal_instruments` move
    # it: `Muuda teemat` replaces the area set wholesale behind the whole-record
    # token (`matter_revision_token`), and a form opened before this ran would
    # otherwise pass that check and remove the areas it never showed.
    matter.save(update_fields=["updated_at"])
    payload: dict[str, Any] = {"policy_area_keys": sorted(area.key for area in missing)}
    if provenance:
        payload["provenance"] = provenance
    record_change_event(
        event_type=ChangeEventType.IMPORT_APPLIED,
        matter=matter,
        actor=actor,
        obj=matter,
        summary=", ".join(sorted(area.name_et for area in missing))[:200],
        payload=payload,
    )
    return missing
