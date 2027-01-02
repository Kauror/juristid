"""Which `ChangeEvent` rows a reader may be shown.

A `ChangeEvent` is an audit fact about *something*, and that something is not
always the Matter. `EVIDENCE_VERSION_ADDED` carries a filename;
`NEXT_ACTION_SET` carries the step's text; `IMPORTANT_DATE_ADDED` carries a
milestone's description. Every one of those subjects is a
`VisibilityInheritingModel` — it has a `visibility_override` that can make it
stricter than the Matter it hangs off.

So `ChangeEvent.objects.filter(matter=matter)` is not a visibility rule. It is a
*parent* visibility rule applied to rows whose subjects have their own, and the
gap between the two is a leak: a reader properly refused a restricted document
could still read its filename out of the timeline, because the row describing it
was selected by the Matter alone (AUTH-003).

This module is the one place that closes that gap, and it deliberately holds no
rule of its own. `_child_families` says which event types are *about* a child and how to reach
that child's Matter; the predicate itself is `child_visibility_q`, which is
`app.core.authorization` as it is everywhere else.

Two properties worth stating because both are load-bearing:

**The population is built inside the boundary.** The child filter is part of the
query, matched on `ChangeEvent.object_id`, rather than a check applied to rows
already fetched. There is no moment at which a forbidden row exists in memory
waiting to be filtered, and no second code path that could forget to filter it.

**Nothing is copied.** The child's restriction is read live, so restricting a
document removes it from the timeline on the next request rather than the next
reindex — the same property `docs/adr/0013` argues for in the search projection.

An event type absent from the map is treated as Matter-level, which is correct
for `MATTER_CREATED`, `MATTER_CLOSED` and their siblings: the Matter genuinely is
the subject. It is also the reason a *new* child event family must be added here
deliberately — and `tests/test_child_projection_visibility.py` fails if one is
carried by a surface without being classified.
"""

from __future__ import annotations

from typing import Any

from django.db.models import Exists, OuterRef, Q, QuerySet

from app.audit.enums import ChangeEventType, SecurityEventType
from app.audit.models import ChangeEvent, SecurityAuditEvent
from app.core.authorization import apply as apply_scope
from app.core.authorization import child_scope_q, may_read_business_content, scope_for_user


def _child_families() -> tuple[tuple[tuple[str, ...], Any, dict[str, str]], ...]:
    """Event types about a child, the model that holds it, and how to reach the
    Matter from that model.

    Imported lazily. `app.audit` is imported by the services of every app that
    records history, so a module-level import of those apps' models here would
    close a ring.

    The third element is what `child_visibility_q` needs to build the predicate
    without a per-model call: the path from the row to its Matter, and the
    column carrying its own restriction. For every family but one those are the
    defaults. ``EVIDENCE_VERSION_ADDED`` is the exception and the reason this is
    data rather than a method call — the event's ``obj`` is a
    ``DocumentVersion``, which has no visibility of its own, so both paths run
    one join further out through the document that does.
    """
    from app.documents.models import Document, DocumentVersion
    from app.intelligence.models import (
        MatterEffectiveDate,
        MatterImportantDate,
        MatterWorkVictory,
    )
    from app.matters.models import (
        Entry,
        MatterEngagement,
        MatterExternalPosition,
        MatterProceduralDevelopment,
        MatterProceduralLink,
        MatterWebsiteOverview,
    )
    from app.submissions.models import Submission
    from app.workflow.models import NextAction

    direct: dict[str, str] = {}
    through_document = {
        "parent_prefix": "document__matter__",
        "override_field": "document__visibility_override",
    }

    return (
        (
            (
                ChangeEventType.ENTRY_ADDED,
                ChangeEventType.ENTRY_EDITED,
                ChangeEventType.ENTRY_REMOVED,
            ),
            Entry,
            direct,
        ),
        (
            (
                ChangeEventType.NEXT_ACTION_SET,
                ChangeEventType.NEXT_ACTION_COMPLETED,
                ChangeEventType.NEXT_ACTION_REVIEWED,
                ChangeEventType.NEXT_ACTION_CANCELLED,
                # A follow-up check's day moved (docs/adr/0146 §6): about the
                # check, so it reaches exactly the readers the check does.
                ChangeEventType.NEXT_ACTION_RESCHEDULED,
            ),
            NextAction,
            direct,
        ),
        (
            (
                ChangeEventType.SUBMISSION_CREATED,
                ChangeEventType.SUBMISSION_SENT,
                ChangeEventType.SUBMISSION_WITHDRAWN,
                ChangeEventType.SUBMISSION_REGISTRATION_VOIDED,
                ChangeEventType.SUBMISSION_SUPERSEDED,
                ChangeEventType.SUBMISSION_RECIPIENTS_CHANGED,
                ChangeEventType.SUBMISSION_CORRECTED,
            ),
            Submission,
            direct,
        ),
        (
            (
                ChangeEventType.DOCUMENT_CREATED,
                ChangeEventType.DOCUMENT_ROLE_CHANGED,
                ChangeEventType.DOCUMENT_TITLE_CHANGED,
                ChangeEventType.DOCUMENT_REMOVED,
            ),
            Document,
            direct,
        ),
        ((ChangeEventType.EVIDENCE_VERSION_ADDED,), DocumentVersion, through_document),
        (
            (
                ChangeEventType.IMPORTANT_DATE_ADDED,
                ChangeEventType.IMPORTANT_DATE_CHANGED,
                ChangeEventType.IMPORTANT_DATE_CANCELLED,
                ChangeEventType.IMPORTANT_DATE_REMOVED,
            ),
            MatterImportantDate,
            direct,
        ),
        (
            (
                ChangeEventType.EFFECTIVE_DATE_ADDED,
                ChangeEventType.EFFECTIVE_DATE_CHANGED,
                ChangeEventType.EFFECTIVE_DATE_CANCELLED,
                ChangeEventType.EFFECTIVE_DATE_REMOVED,
                # The answers to «Kontrolli jõustumist» name the commencement
                # as their subject (docs/adr/0188).
                ChangeEventType.COMMENCEMENT_CHECK_ACKNOWLEDGED,
                ChangeEventType.COMMENCEMENT_CHECK_DEFERRED,
                ChangeEventType.COMMENCEMENT_CHECK_DISMISSED,
            ),
            MatterEffectiveDate,
            direct,
        ),
        (
            (
                ChangeEventType.ENGAGEMENT_ADDED,
                ChangeEventType.ENGAGEMENT_CHANGED,
                ChangeEventType.ENGAGEMENT_FEEDBACK_CLOSED,
                ChangeEventType.ENGAGEMENT_REMOVED,
            ),
            MatterEngagement,
            direct,
        ),
        (
            (
                ChangeEventType.EXTERNAL_POSITION_RECORDED,
                ChangeEventType.EXTERNAL_POSITION_CORRECTED,
                ChangeEventType.EXTERNAL_POSITION_SOURCE_CHANGED,
                ChangeEventType.EXTERNAL_POSITION_DOCUMENT_LINKED,
                ChangeEventType.EXTERNAL_POSITION_REMOVED,
            ),
            MatterExternalPosition,
            direct,
        ),
        (
            # `Menetluse link`. Both payloads carry the address itself — which
            # is the whole content of the record and the reason the events are
            # worth having — so an event about a link restricted below its
            # Matter would put that address in front of a reader properly
            # refused the link. Neither event is in `TIMELINE_EVENT_TYPES`, so
            # no surface renders one today; it is classified here anyway,
            # because the leak arrives the day one does and the classification
            # is what this module exists to require (docs/adr/0089 §11,
            # AUTH-003).
            (
                ChangeEventType.PROCEDURAL_LINK_RECORDED,
                ChangeEventType.PROCEDURAL_LINK_CORRECTED,
                ChangeEventType.PROCEDURAL_LINK_REMOVED,
            ),
            MatterProceduralLink,
            direct,
        ),
        (
            (
                ChangeEventType.PROCEDURAL_DEVELOPMENT_RECORDED,
                ChangeEventType.PROCEDURAL_DEVELOPMENT_CORRECTED,
                ChangeEventType.PROCEDURAL_DEVELOPMENT_DOCUMENT_LINKED,
                ChangeEventType.PROCEDURAL_DEVELOPMENT_REMOVED,
            ),
            MatterProceduralDevelopment,
            direct,
        ),
        (
            (
                ChangeEventType.WORK_VICTORY_PROPOSED,
                ChangeEventType.WORK_VICTORY_CHANGED,
                ChangeEventType.WORK_VICTORY_CONFIRMED,
                ChangeEventType.WORK_VICTORY_REJECTED,
                ChangeEventType.WORK_VICTORY_REMOVED,
            ),
            MatterWorkVictory,
            direct,
        ),
        (
            # `Ülevaade / uudis`, classified at last.
            #
            # `MATTER_LEVEL_EVENT_TYPES` has said since it was written that
            # these four were kept off the audit page because
            # `MatterWebsiteOverview` is a `VisibilityInheritingModel` whose
            # summary carries what the record holds, that classifying them here
            # was the right fix, and that until somebody did it the page was
            # «incomplete rather than unsafe». OWNER-04 made the removal of one
            # a thing a lawyer does, and an act with no line in `Kõik
            # muudatused` is the half of that act nobody can check — so this is
            # the day (docs/adr/0102 §2).
            (
                ChangeEventType.WEBSITE_OVERVIEW_PLANNED,
                ChangeEventType.WEBSITE_OVERVIEW_PUBLISHED,
                ChangeEventType.WEBSITE_OVERVIEW_CANCELLED,
                ChangeEventType.WEBSITE_OVERVIEW_LINK_CORRECTED,
                ChangeEventType.WEBSITE_OVERVIEW_REMOVED,
            ),
            MatterWebsiteOverview,
            direct,
        ),
    )


def child_event_types() -> frozenset[str]:
    """Every event type this module knows to be about a child."""
    return frozenset(
        event_type for event_types, _, _ in _child_families() for event_type in event_types
    )


#: Event types whose subject genuinely **is** the Matter, and which are therefore
#: safe to render to anybody the Matter itself is visible to.
#:
#: **An explicit vocabulary, because the default here is the wrong default for a
#: rendering surface.** :func:`scope_change_events` lets an unclassified event
#: type through — correctly, because for `MATTER_CREATED` and its siblings the
#: Matter really is the subject, and the caller's own Matter filter is the whole
#: answer. That rule is safe for a *caller that names its own vocabulary*, which
#: every surface did until `Kõik muudatused` asked for «everything». «Everything»
#: plus "unknown means Matter-level" is "unknown means allowed", and the day a
#: new child family is added it becomes "unknown means leaked"
#: (docs/adr/0092 §11, AUTH-003).
#:
#: So the change log renders this set, unioned with the child families
#: :func:`child_event_types` has classified, and nothing else. A family that is
#: neither is absent from the page until somebody decides which of the two it is.
#: `tests/test_substantive_matter_history.py` fails if that stops being true.
#:
#: **Two families are deliberately not here**, and each is a concrete leak rather
#: than a precaution:
#:
#: * `MATTER_RELATION_ADDED` / `MATTER_RELATION_REMOVED` — the summary names the
#:   *other* Matter. A reader refused a RESTRICTED related Matter with a 404 could
#:   read its title here.
#: * `BACKGROUND_MATERIAL_ADDED` / `BACKGROUND_MATERIAL_REMOVED` — the summary
#:   names a `Document` or a foreign `Submission`, each of which carries its own
#:   override.
#:
#: `WEBSITE_OVERVIEW_PLANNED` / `_PUBLISHED` / `_CANCELLED` / `_LINK_CORRECTED`
#: used to be the third of those, for the same reason:
#: `MatterWebsiteOverview` is a `VisibilityInheritingModel` and the summary
#: carries what it holds. This note said classifying them in
#: :func:`_child_families` was the right fix, and that until somebody made it
#: the audit page was incomplete rather than unsafe. OWNER-04 made it, because
#: removing an `Ülevaade / uudis` is now a thing a lawyer does and an act with
#: no line in `Kõik muudatused` is the half of that act nobody can check. They
#: render scoped, from that map, and are no longer named here.
#:
#: Neither of the remaining two has a visibility classifier in
#: :func:`_child_families` today. Classifying them is the right fix and it is a
#: change to *that* map, not to this one; until somebody makes it, the audit
#: page is incomplete rather than unsafe, which is the trade this vocabulary
#: exists to take.
#:
#: `TAG_ASSIGNED` and `TAG_REMOVED` are here because a `Tag` is department
#: reference data with no visibility of its own. `IMPORT_APPLIED` and the four
#: cutover events name an operation over the Matter, never a child.
MATTER_LEVEL_EVENT_TYPES: frozenset[str] = frozenset(
    {
        ChangeEventType.MATTER_CREATED,
        ChangeEventType.MATTER_ASSIGNED,
        ChangeEventType.MATTER_TITLE_CHANGED,
        ChangeEventType.MATTER_STAGE_CHANGED,
        ChangeEventType.MATTER_TRACK_CHANGED,
        ChangeEventType.MATTER_ORGANISATION_CHANGED,
        ChangeEventType.MATTER_DATE_CHANGED,
        ChangeEventType.MATTER_POSITION_UPDATED,
        ChangeEventType.MATTER_BRIEF_SUMMARY_SET,
        ChangeEventType.MATTER_ALIASES_CHANGED,
        ChangeEventType.MATTER_POLICY_AREAS_CHANGED,
        ChangeEventType.MATTER_POLICY_AREA_OTHER_SET,
        ChangeEventType.MATTER_LEGAL_INSTRUMENTS_CHANGED,
        ChangeEventType.MATTER_LEGAL_INSTRUMENT_OTHER_SET,
        ChangeEventType.MATTER_VISIBILITY_CHANGED,
        ChangeEventType.MATTER_DATA_CLASS_CHANGED,
        ChangeEventType.MATTER_CLOSED,
        ChangeEventType.MATTER_REOPENED,
        # A closed Teema's closure reason (and successor) set to its source's
        # (docs/adr/0213 §10.4, LK-01). The Matter is the subject; the summary
        # names no other Matter, and `Kõik muudatused` names a successor only
        # to a reader who may open it (`matters.timeline_views.closure_reason_change_line`).
        # The payload's `reason` may name it (latent, docs/adr/0213 §10.12).
        ChangeEventType.MATTER_CLOSURE_REASON_CHANGED,
        ChangeEventType.MATTER_PROMOTED,
        # A «Muud tööd» page's rows and years (docs/adr/0290): no visibility of their own.
        ChangeEventType.OTHER_WORK_ROW_ADDED,
        ChangeEventType.OTHER_WORK_ROW_CHANGED,
        ChangeEventType.OTHER_WORK_ROW_REMOVED,
        ChangeEventType.OTHER_WORK_YEAR_ADDED,
        ChangeEventType.OTHER_WORK_YEAR_CHANGED,
        ChangeEventType.OTHER_WORK_YEAR_REMOVED,
        ChangeEventType.MATTER_HISTORICAL_CUTOVER_CLOSED,
        ChangeEventType.MATTER_REGISTER_CUTOVER_RETIRED,
        ChangeEventType.MATTER_REGISTER_CUTOVER_ACTIVATED,
        ChangeEventType.MATTER_SOURCE_FIELDS_REFRESHED,
        ChangeEventType.TAG_ASSIGNED,
        ChangeEventType.TAG_REMOVED,
        ChangeEventType.IMPORT_APPLIED,
        # `Tööplaan` (docs/adr/0133). A plan step has no visibility of its own
        # — it is guidance on the Matter, read only on the Matter's page — so
        # its audit rows are exactly as visible as the Matter.
        ChangeEventType.PLAN_SEEDED,
        ChangeEventType.PLAN_STEP_ADDED,
        ChangeEventType.PLAN_STEP_CHANGED,
        ChangeEventType.PLAN_STEP_MOVED,
        ChangeEventType.PLAN_STEP_SKIPPED,
        ChangeEventType.PLAN_STEP_RESTORED,
        ChangeEventType.PLAN_STEP_ACTIVATED,
        ChangeEventType.PLAN_STEP_COMPLETED,
        # An `Arvamuse tähtaeg` that stopped being current. The payload carries
        # the date and the outcome, never the opinion that answered it, which
        # keeps its own visibility on `MatterResponseDeadline`.
        ChangeEventType.RESPONSE_DEADLINE_ENDED,
        # An answered `Arvamuse tähtaeg` tied to the Koja arvamus registered as
        # its answer (r104 J-05, docs/adr/0214 FUNB-03). Recorded on the Matter
        # like the ending above; the summary and payload carry the deadline's
        # date and the answer's kind, never the opinion, which keeps its own
        # visibility (the opinion's own `SUBMISSION_SENT` row is a child's).
        ChangeEventType.RESPONSE_DEADLINE_ANSWER_LINKED,
    }
)


#: Types `Kõik muudatused` draws only through a line built for the reader
#: (`app.matters.change_lines`), never with the stored summary: a relation's
#: names the other Matter, which this reader may be refused, and a timeline
#: edit's holds internal phase keys (owner, 22.12.2026). Not in
#: :func:`change_log_event_types`, whose callers print the summary as it is.
READER_LINE_EVENT_TYPES: frozenset[str] = frozenset(
    {
        ChangeEventType.MATTER_RELATION_ADDED,
        ChangeEventType.MATTER_RELATION_REMOVED,
        ChangeEventType.TIMELINE_STEPS_CHANGED,
    }
)

#: Event types no history surface renders, each deliberately (LK-01): every
#: `ChangeEventType` is in exactly one of `MATTER_LEVEL_EVENT_TYPES`,
#: `child_event_types()`, `READER_LINE_EVENT_TYPES` and this set, and
#: `tests/test_substantive_matter_history.py` fails on a type in none of them,
#: so a new event family is classified when it is added — never left out by
#: accident, as `MATTER_CLOSURE_REASON_CHANGED` was in r54.
HIDDEN_BY_DESIGN_EVENT_TYPES: frozenset[str] = frozenset(
    {
        # A tombstone's own event: no Teema page is left to show it on
        # (docs/adr/0096 §4).
        ChangeEventType.MATTER_DELETED,
        # The Document or Submission is named in the summary and has its own
        # visibility, and no classifier in `_child_families` yet (see the note
        # above `MATTER_LEVEL_EVENT_TYPES`).
        ChangeEventType.BACKGROUND_MATERIAL_ADDED,
        ChangeEventType.BACKGROUND_MATERIAL_REMOVED,
        # About a `Submission`, which carries its own override, with no
        # classifier for these four: absent rather than allowed.
        ChangeEventType.SUBMISSION_TAG_ASSIGNED,
        ChangeEventType.SUBMISSION_TAG_REMOVED,
        ChangeEventType.SUBMISSION_OVERVIEW_LINKED,
        ChangeEventType.SUBMISSION_OVERVIEW_UNLINKED,
        # The signed file is simply there, beside the letter: no history says it
        # came (owner, 2.1.2027; docs/adr/0286 §7). The rows are kept for the undo.
        ChangeEventType.SUBMISSION_SIGNED_ORIGINAL_ADDED,
        ChangeEventType.SUBMISSION_SIGNED_ORIGINAL_REMOVED,
        # The department's reference vocabulary: these name no Matter.
        ChangeEventType.ORGANISATION_CREATED,
        ChangeEventType.ORGANISATION_RENAMED,
        ChangeEventType.ORGANISATION_ALIAS_ADDED,
        ChangeEventType.ORGANISATION_ALIAS_REMOVED,
        ChangeEventType.TAG_CREATED,
        ChangeEventType.TAG_CHANGED,
        ChangeEventType.TAG_ALIAS_ADDED,
        ChangeEventType.TAG_ALIAS_REMOVED,
        ChangeEventType.TAG_MERGED,
        ChangeEventType.TAG_DEACTIVATED,
        ChangeEventType.TAG_REACTIVATED,
    }
)


def change_log_event_types() -> frozenset[str]:
    """The whole vocabulary `Kõik muudatused` may render.

    Explicitly-safe Matter-level types, plus the child families
    :func:`_child_families` knows how to scope — and nothing else. Both halves
    are enumerated rather than derived by exclusion, so a new event family
    reaches that page only when somebody adds it to one of them.
    """
    return MATTER_LEVEL_EVENT_TYPES | child_event_types()


def scope_change_events(events: QuerySet[ChangeEvent], user: Any) -> QuerySet[ChangeEvent]:
    """Narrow a `ChangeEvent` queryset to rows this reader may be shown.

    The caller has already decided *which* events are interesting — a timeline
    filters to its own vocabulary, a feed to its own — and has already bounded
    them to Matters the reader may open. This adds the part neither of those
    does: for a row about a child, the child must be visible too.

    Matter-level events pass through untouched. That is not a gap: the Matter is
    genuinely their subject, and the caller's own Matter filter is the whole
    answer for them.

    **The scope is resolved once.** `visible_to` looks up whether this person
    holds a break-glass grant every time it is called, and there are ten
    families here — so the obvious spelling of this function put one identical
    lookup per family on every page that renders a timeline, and took the Matter
    page from 38 queries to 47. Resolving once and building each predicate from
    that scope is the same rule at a fraction of the cost, and is what
    `app.matters.activity.annotate_last_activity` already documents for the same
    reason.

    **Asked per event, not per child table (ENG-076).** Each family was an
    uncorrelated ``object_id IN (SELECT pk FROM <child> WHERE <visible>)``.
    For the lawyer roles the predicate is empty, so every Matter page, chronology
    page and change-log page built a set of *every* entry, next step, document
    and development in the database to test a handful of events against it —
    a cost that grew with the corpus, not with the Matter being read. The same
    test is now a correlated ``EXISTS`` on the event's own ``object_id``: one
    primary-key probe per event read, with the visibility predicate unchanged.
    Same rows, same rule — an event about a child this reader may not see, or
    about a child that no longer exists, is still hidden.
    """
    scope = scope_for_user(user)
    known = child_event_types()

    eligible = ~Q(event_type__in=known)
    for event_types, model, paths in _child_families():
        population = apply_scope(model._default_manager.all(), child_scope_q(model, scope, **paths))
        eligible |= Q(event_type__in=event_types) & Q(
            Exists(population.filter(pk=OuterRef("object_id")))
        )

    return events.filter(eligible)


#: The security events a technical administrator needs without business access: who
#: signed in, and what was done to accounts and to the application itself.
TECHNICAL_SECURITY_EVENT_TYPES: frozenset[str] = frozenset(
    {
        SecurityEventType.BREAK_GLASS_GRANTED,
        SecurityEventType.BREAK_GLASS_REVOKED,
        SecurityEventType.ROLE_CHANGED,
        SecurityEventType.AUTHENTICATION_SUCCEEDED,
        SecurityEventType.AUTHENTICATION_FAILED,
        SecurityEventType.SHARED_GATE_PASSED,
        SecurityEventType.SHARED_GATE_CLOSED,
        SecurityEventType.PERSONA_SELECTED,
        SecurityEventType.SIGNED_OUT,
        SecurityEventType.SESSION_ENDED,
        SecurityEventType.REAUTHENTICATED,
        SecurityEventType.ACCOUNT_CREATED,
        SecurityEventType.ACCOUNT_UPDATED,
        SecurityEventType.ACCOUNT_INVITED,
        SecurityEventType.ACCOUNT_INVITATION_CANCELLED,
        SecurityEventType.ACCOUNT_ACTIVATED,
        SecurityEventType.ACCOUNT_DEACTIVATED,
        SecurityEventType.ACCOUNT_REACTIVATED,
        SecurityEventType.LOGIN_EMAIL_CHANGED,
        SecurityEventType.EMAIL_EXCEPTION_APPROVED,
        SecurityEventType.CAPABILITIES_CHANGED,
        SecurityEventType.ADMINISTRATOR_BOOTSTRAPPED,
        SecurityEventType.PASSWORD_SET,
        SecurityEventType.PASSWORD_CHANGED,
        SecurityEventType.PASSWORD_RESET_REQUESTED,
        SecurityEventType.CREDENTIAL_LINK_ISSUED,
        SecurityEventType.ACCOUNT_EMAIL_DELIVERY,
        SecurityEventType.MFA_ENROLLED,
        SecurityEventType.MFA_REMOVED,
        SecurityEventType.MFA_RECOVERY_CODE_USED,
        SecurityEventType.MFA_RECOVERY_CODES_REGENERATED,
        SecurityEventType.ACCESS_REFUSED,
        SecurityEventType.ADMINISTRATOR_SESSION_STARTED,
        SecurityEventType.ADMINISTRATOR_SESSION_ENDED,
        SecurityEventType.EMERGENCY_ACCOUNT_DISABLED,
        SecurityEventType.FILE_SCANNER_SWITCHED,
        SecurityEventType.VERSION_UPDATE_REQUESTED,
        SecurityEventType.VERSION_UPDATE_CANCELLED,
        SecurityEventType.VERSION_PUBLISHED,
        SecurityEventType.VERSION_WITHDRAWN,
    }
)

#: The rest: each says what was done with a Teema, a file or an export of them.
BUSINESS_SECURITY_EVENT_TYPES: frozenset[str] = frozenset(
    {
        SecurityEventType.BREAK_GLASS_USED,
        SecurityEventType.RESTRICTED_RECORD_ACCESSED,
        SecurityEventType.DOCUMENT_DOWNLOADED,
        SecurityEventType.EXPORT_GENERATED,
        SecurityEventType.IMPORT_RUN,
        SecurityEventType.MATTER_DELETED,
        SecurityEventType.MATTER_DELETION_STORAGE_PENDING,
        SecurityEventType.REFERENCE_RELEASED,
        SecurityEventType.FILE_SCAN_DECIDED,
        SecurityEventType.DATA_EXPORT_DOWNLOADED,
        SecurityEventType.DATA_EXPORT_DELETED,
    }
)

#: The subjects a technical row may name. A type above can be about something else as
#: well: `ACCESS_REFUSED` is also a refused deletion of a Teema.
_TECHNICAL_SUBJECTS = ("", "accounts.User", "accounts.BreakGlassGrant")


def scope_security_events(
    events: QuerySet[SecurityAuditEvent], user: Any
) -> QuerySet[SecurityAuditEvent]:
    """The security events this person may be shown.

    All of them with business access; without it the technical ones
    (:data:`TECHNICAL_SECURITY_EVENT_TYPES`), because technical administration is not
    business access (docs/adr/0005). An allowlist: a new type stays out until somebody
    classifies it, and `tests/test_admin_is_not_a_back_door.py` fails until then.
    """
    if may_read_business_content(user):
        return events
    return events.filter(
        event_type__in=TECHNICAL_SECURITY_EVENT_TYPES, subject_type__in=_TECHNICAL_SUBJECTS
    )
