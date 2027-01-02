"""Who may execute a native business write — every mutating route, every actor.

AUTH-002 was not one bug. The policy was right and had been right for a long
time: `may_write_business_content` says SPECIALIST and DEPARTMENT_HEAD, and says
that technical administration is not business authorship. What was missing was
that fifteen mutating HTTP routes never asked it. A READER could change a
Matter's owner, set a Järgmiseks, register incoming material, upload evidence
and mark a Chamber opinion sent — not through a loophole in the rule, but past
a door with no lock on it.

So the fix is a boundary, and the test for a boundary is not a handful of cases.
It is a matrix, and a way of knowing the matrix is complete.

**The matrix.** `WRITE_ROUTES` below names every class-A mutation with a payload
that would really change something and a probe that reports whether it did.
Every forbidden actor is fired at every one of them, and the assertion is not
only the status code — a refusal that returned 404 and wrote anyway would pass a
status assertion and fail the product. Each case checks the response, the state,
and the absence of a `ChangeEvent` claiming the thing happened.

**Completeness.** `test_every_mutating_route_is_classified` walks Django's own
URL resolver, finds every POST-capable route in the application, and fails if
one is neither in the matrix nor in an explicitly classified exemption. A new
mutating view added later cannot quietly arrive unguarded: it has to be either
gated or argued for, in this file, by whoever adds it.

What this file deliberately does not test: whether an actor may *see* a Matter
(`visible_to`, tests/test_authorization.py), and whether a person may *receive*
work (`app.accounts.selectors`, tests/test_work_assignment_eligibility.py).
Three separate questions; this one is only the first.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest
from django.urls import get_resolver, reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.dates import format_estonian_date
from app.core.enums import Visibility
from app.documents.enums import DocumentRole
from app.documents.links import DocumentLink
from app.matters.enums import ExternalPositionProvenance
from app.matters.models import Matter, MatterTimelineStep
from app.matters.staging import MatterIntakeFile
from app.related_materials.models import (
    MatterBackgroundMaterial,
    MatterRelation,
    RelatedSuggestionDismissal,
)
from app.submissions.enums import SubmissionStatus
from app.taxonomy.models import LegalInstrumentType
from app.workflow.enums import ActionKind, ActionStatus, DateSemantics
from tests import factories

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# The actors
# ---------------------------------------------------------------------------


def _reader():
    return factories.ReaderFactory()


def _administrator():
    return factories.AdministratorFactory()


def _inactive_specialist():
    return factories.UserFactory(is_active=False)


def _staff_without_business_role():
    """`is_staff` is a Django flag, not a business role."""
    return factories.ReaderFactory(is_staff=True)


def _superuser_without_business_role():
    """Neither is `is_superuser`. The rule reads `role`, and only `role`."""
    return factories.AdministratorFactory(is_superuser=True, is_staff=True)


#: Everybody who must be refused, and the answer they must get.
#:
#: 404 is the business-write refusal. The inactive specialist is 302 and that is
#: not a weaker answer, it is an earlier one: Django's authentication backend
#: will not give an inactive account a session at all, so the request never
#: reaches the gate and is sent to sign in. Written out per actor rather than
#: accepted as "either code", because "refused somehow" is exactly the assertion
#: that would keep passing if one of these actors started slipping through.
FORBIDDEN: dict[str, tuple[Any, int]] = {
    "READER": (_reader, 404),
    "ADMINISTRATOR": (_administrator, 404),
    "staff without a business role": (_staff_without_business_role, 404),
    "superuser without a business role": (_superuser_without_business_role, 404),
    "inactive SPECIALIST": (_inactive_specialist, 302),
}

ALLOWED = {
    "SPECIALIST": lambda: factories.UserFactory(),
    "DEPARTMENT_HEAD": lambda: factories.DepartmentHeadFactory(),
}


# ---------------------------------------------------------------------------
# The routes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WriteRoute:
    """One native mutation, and how to tell whether it happened."""

    #: The URL name, which is also how the completeness guard matches it.
    name: str
    #: What a person would call this, for a readable failure.
    label: str
    #: Builds ``(kwargs, payload)`` from the fixture world.
    request: Any
    #: Returns a comparable snapshot of what this route would change.
    probe: Any
    #: Extra files, if the route takes an upload.
    files: Any = None
    #: Event types this route would write, so a refusal can be checked for them.
    events: tuple[str, ...] = field(default_factory=tuple)

    def url(self, world: dict) -> str:
        kwargs, _ = self.request(world)
        return reverse(self.name, kwargs=kwargs)

    def payload(self, world: dict) -> dict:
        _, data = self.request(world)
        return data


def _matter(world) -> Matter:
    return world["matter"]


def _plan_step(world, key: str):
    from app.workflow.models import MatterPlanStep

    return MatterPlanStep.objects.get(matter=world["planned"], template_step_key=key)


def _plan_revision(matter) -> str:
    from app.workflow.plan import plan_revision, plan_steps_of

    return plan_revision(plan_steps_of(matter))


#: «Kontrolli jõustumist» (docs/adr/0188) has no business write left on a page:
#: «Kontrollitud» and «Sulge…» are retired, and since 2026-11-02 «Lükka edasi»
#: and «Märgi loetuks» are the reader's own state (registered below as C).


WRITE_ROUTES: tuple[WriteRoute, ...] = (
    WriteRoute(
        name="matters:matter_create",
        label="Uus teema",
        request=lambda w: ({}, {"title": "Loata loodud teema"}),
        probe=lambda w: Matter.objects.filter(title="Loata loodud teema").count(),
    ),
    WriteRoute(
        name="matters:intake",
        label="Saabunud materjali registreerimine",
        request=lambda w: ({}, {"title": "Loata saabunud teema"}),
        probe=lambda w: Matter.objects.filter(title="Loata saabunud teema").count(),
    ),
    WriteRoute(
        name="matters:update_field",
        label="Vastutaja muutmine",
        request=lambda w: (
            {"pk": w["matter"].pk, "field": "owner"},
            {"owner": str(w["other_specialist"].pk)},
        ),
        probe=lambda w: (
            _matter(w).__class__.objects.values_list("owner_id", flat=True).get(pk=w["matter"].pk)
        ),
    ),
    WriteRoute(
        name="matters:response_deadline",
        label="Arvamuse tähtaja määramine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {"tegevus": "muuda", "response_deadline": "31.12.2030"},
        ),
        probe=lambda w: Matter.objects.values_list("response_deadline", flat=True).get(
            pk=w["matter"].pk
        ),
    ),
    WriteRoute(
        name="matters:update_field",
        label="Hetkeseisu muutmine",
        request=lambda w: (
            {"pk": w["matter"].pk, "field": "stage"},
            {"stage": str(w["stage"].pk)},
        ),
        probe=lambda w: Matter.objects.values_list("stage_id", flat=True).get(pk=w["matter"].pk),
    ),
    # `matters:update_field` with `field="visibility"` stood here. The ordinary
    # Teema UI no longer asks who may see a Matter, and `visibility` is out of
    # `FIELD_SERVICES`, so that route answers 404 to everybody — which would make
    # this row assert the gate using a refusal the gate has nothing to do with
    # (docs/adr/0096 §3).
    WriteRoute(
        name="matters:matter_delete",
        label="Teema kustutamine",
        request=lambda w: ({"pk": w["matter"].pk}, {}),
        # `all_objects`, because the whole point of a refusal here is that the
        # row is still *live* — read through the default manager a successful
        # deletion and a refused one would both raise `DoesNotExist` and look
        # identical (app/matters/deletion.py).
        probe=lambda w: Matter.all_objects.values_list("deleted_at", flat=True).get(
            pk=w["matter"].pk
        ),
        events=(ChangeEventType.MATTER_DELETED,),
    ),
    WriteRoute(
        name="matters:set_action",
        label="Järgmiseks määramine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {
                "text": "Loata määratud tegevus",
                "kind": ActionKind.DO,
                "target_date": (timezone.localdate() + timedelta(days=7)).strftime("%d.%m.%Y"),
            },
        ),
        probe=lambda w: w["matter"].next_actions.count(),
    ),
    WriteRoute(
        name="matters:review_action",
        label="Järgmiseks ülevaatamine",
        request=lambda w: (
            {"pk": w["monitored"].pk, "action_id": w["review_action"].pk},
            {"next_review_date": (timezone.localdate() + timedelta(days=14)).strftime("%d.%m.%Y")},
        ),
        probe=lambda w: (
            w["review_action"]
            .__class__.objects.values_list("target_date", flat=True)
            .get(pk=w["review_action"].pk)
        ),
    ),
    WriteRoute(
        name="matters:bulk_handover",
        label="Teemade üleandmine korraga",
        request=lambda w: (
            {},
            {"owner": str(w["author"].pk), "teemad": [str(w["unowned"].pk)]},
        ),
        probe=lambda w: (
            w["unowned"]
            .__class__.objects.values_list("owner_id", flat=True)
            .get(pk=w["unowned"].pk)
        ),
    ),
    WriteRoute(
        name="matters:bulk_review",
        label="«Saada vastutajale» korraga",
        request=lambda w: ({}, {"teemad": [str(w["matter"].pk)]}),
        probe=lambda w: w["matter"].personal_reminders.count(),
    ),
    WriteRoute(
        name="matters:assign_owner",
        label="Vastutaja määramine registrist",
        request=lambda w: ({"pk": w["unowned"].pk}, {"owner": str(w["author"].pk)}),
        probe=lambda w: (
            w["unowned"]
            .__class__.objects.values_list("owner_id", flat=True)
            .get(pk=w["unowned"].pk)
        ),
    ),
    # -- the Teema workspace --------------------------------------------------
    #
    # Seven routes where `matters:compose` was one (the composer itself was
    # retired with ENG-050A2). Each is a separate door onto a different
    # canonical record, so each has to be fired at separately: a boundary that
    # covered the old composer would have said nothing about six of these
    # (docs/adr/0075 §2).
    WriteRoute(
        name="matters:complete_current_action",
        label="Praeguse tegevuse lõpetamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {"action_id": str(w["action"].pk), "body": "<p>Loata tulemus.</p>"},
        ),
        probe=lambda w: (
            w["matter"].entries.count(),
            w["action"].__class__.objects.values_list("status", flat=True).get(pk=w["action"].pk),
        ),
    ),
    # `+ Märge` (`matters:add_note`) was here until INV-04 removed the route:
    # no page had posted to it since 2026-10-07. Its rules are asserted on
    # `workspace.add_procedural_development` (tests/marge.py); a POST to its old
    # address resolves to nothing (tests/test_hidden_write_routes.py).
    # Correcting an entry that is already filed. In the matrix and not in
    # `CLASSIFIED_ELSEWHERE`, because it is an ordinary business write on
    # business content — the only thing unusual about it is that a *closed*
    # Matter permits it, which is a question about the Matter and not about who
    # the actor is (tests/test_entry_correction.py).
    WriteRoute(
        name="matters:edit_entry",
        label="Sissekande parandamine",
        request=lambda w: (
            {"pk": w["matter"].pk, "entry_id": w["entry"].pk},
            {"body": "<p>Loata parandus.</p>", "revision": ""},
        ),
        probe=lambda w: (
            w["entry"].__class__.objects.values_list("body", "edit_count").get(pk=w["entry"].pk),
            w["entry"].revisions.count(),
        ),
        events=(ChangeEventType.ENTRY_EDITED,),
    ),
    WriteRoute(
        name="matters:add_engagement_compact",
        label="Kaasamise lisamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {"kind": "SURVEY", "audience": "Loata kaasamine"},
        ),
        probe=lambda w: w["matter"].engagements.count(),
    ),
    WriteRoute(
        name="matters:add_engagement_evidence",
        label="Faili lisamine pooleliolevale kaasamisele",
        request=lambda w: (
            {"pk": w["matter"].pk, "engagement_id": w["waiting_engagement"].pk},
            {},
        ),
        files=lambda: {"attachments": _pdf("loata-kaasamise-fail.pdf")},
        probe=lambda w: DocumentLink.objects.filter(engagement=w["waiting_engagement"]).count(),
        events=(ChangeEventType.EVIDENCE_VERSION_ADDED,),
    ),
    WriteRoute(
        name="matters:complete_engagement_feedback",
        label="Kaasamise lõpetamine",
        request=lambda w: (
            {"pk": w["matter"].pk, "engagement_id": w["waiting_engagement"].pk},
            {"feedback_received": "Loata tagasiside", "revision": ""},
        ),
        # The wait's own state, not a row count: completing one creates nothing,
        # so a probe that counted engagements would be satisfied by a refusal
        # *and* by a successful completion (docs/adr/0086 §6).
        probe=lambda w: (
            w["waiting_engagement"]
            .__class__.objects.values_list("feedback_closed_at", "feedback_received")
            .get(pk=w["waiting_engagement"].pk)
        ),
        events=(ChangeEventType.ENGAGEMENT_FEEDBACK_CLOSED,),
    ),
    WriteRoute(
        name="matters:open_engagement_wait",
        label="Tagasiside ootuse avamine",
        request=lambda w: (
            {"pk": w["matter"].pk, "engagement_id": w["quiet_engagement"].pk},
            {"feedback_deadline": "1.12.2099", "revision": ""},
        ),
        # The column, not a row count: opening a wait creates nothing, so a probe
        # that counted engagements would be satisfied by a refusal *and* by a
        # successful save — the same reasoning the completion route above gives
        # (docs/adr/0091 §2).
        probe=lambda w: (
            w["quiet_engagement"]
            .__class__.objects.values_list("feedback_deadline", flat=True)
            .get(pk=w["quiet_engagement"].pk)
        ),
        events=(ChangeEventType.ENGAGEMENT_CHANGED,),
    ),
    WriteRoute(
        name="matters:add_response_deadline",
        label="Uue arvamuse tähtaja lisamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {"response_deadline_date": "1.12.2099"},
        ),
        probe=lambda w: (
            w["matter"]
            .__class__.objects.values_list("response_deadline", flat=True)
            .get(pk=w["matter"].pk)
        ),
        events=(ChangeEventType.MATTER_DATE_CHANGED,),
    ),
    WriteRoute(
        name="matters:add_important_date",
        label="Olulise tähtaja lisamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {
                "deadline_title": "Loata tähtaeg",
                "deadline_date": "1.12.2099",
                "deadline_precision": "EXACT",
            },
        ),
        probe=lambda w: w["matter"].important_dates.count(),
    ),
    WriteRoute(
        name="matters:add_effective_date",
        label="Jõustumise lisamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {"effective_title": "Loata jõustumine", "effective_on": "1.12.2099"},
        ),
        probe=lambda w: w["matter"].effective_dates.count(),
    ),
    WriteRoute(
        name="matters:add_work_victory",
        label="Töövõidu lisamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            # A day, because a new win needs one and the panel offers no
            # precision. The route is what this suite is about; the payload
            # only has to be a save that would otherwise succeed
            # (docs/adr/0079 §10, docs/adr/0097 §7).
            {
                "victory_change": "Loata töövõit",
                "victory_date": format_estonian_date(timezone.localdate()),
            },
        ),
        probe=lambda w: w["matter"].work_victories.count(),
    ),
    WriteRoute(
        name="matters:add_other",
        label="Muu materjali lisamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {
                "description": "Loata lisatud taustamaterjal",
                "occurred_on": "1.10.2026",
                "url": "https://example.ee/taust",
            },
        ),
        probe=lambda w: w["matter"].entries.count(),
    ),
    # `Kohtumine / arutelu` (docs/adr/0097, amendment of 2026-10-17).
    WriteRoute(
        name="matters:add_meeting",
        label="Kohtumise lisamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {
                "occurred_on": "1.10.2026",
                "summary": "Loata kohtumine ministeeriumiga",
            },
        ),
        probe=lambda w: w["matter"].entries.count(),
    ),
    # `Ülevaade / uudis`, in all four of its write routes. Three of them are
    # ordinary new business content; the fourth corrects an address the file
    # already holds, which a *closed* Matter permits — a question about the
    # Matter and not about who the actor is, exactly like `matters:edit_entry`
    # above (docs/adr/0081 §5).
    WriteRoute(
        name="matters:add_website_overview",
        label="Ülevaate / uudise plaani lisamine",
        request=lambda w: ({"pk": w["matter"].pk}, {}),
        probe=lambda w: w["matter"].website_overviews.count(),
    ),
    WriteRoute(
        name="matters:publish_website_overview",
        label="Ülevaate / uudise avaldamine",
        request=lambda w: (
            {"pk": w["matter"].pk, "overview_id": w["planned_overview"].pk},
            {"url": "https://koda.ee/uudised/loata-avaldatud", "published_on": "1.12.2026"},
        ),
        probe=lambda w: (
            w["planned_overview"]
            .__class__.objects.values_list("status", "url")
            .get(pk=w["planned_overview"].pk)
        ),
    ),
    WriteRoute(
        name="matters:cancel_website_overview",
        label="Ülevaate / uudise plaani tühistamine",
        request=lambda w: (
            {"pk": w["matter"].pk, "overview_id": w["planned_overview"].pk},
            {},
        ),
        probe=lambda w: (
            w["planned_overview"]
            .__class__.objects.values_list("status", flat=True)
            .get(pk=w["planned_overview"].pk)
        ),
    ),
    # `+ Kaasamine · Lisa tagasiside` — the one door for every position since
    # docs/adr/0170, which retired `Meile saadetud tagasiside`
    # (`matters:add_received_feedback`) and `Teiste arvamus`
    # (`matters:add_external_position`). Those two had their own rows here
    # because each accepted a shape the others did not; the shapes survived the
    # merge, so **each keeps its own row** on the one route — a forbidden actor
    # must be refused whichever kind of position they try to file. Every
    # payload is one an authorised writer would save (proved by
    # `test_every_feedback_row_is_a_real_write_for_a_writer`), so a refusal
    # here is the gate, not the form.
    #
    # 1. A reply to a waiting round — the no-script shape: no provenance
    #    stated, the round makes it RECEIVED (docs/adr/0170 §3).
    WriteRoute(
        name="matters:add_engagement_reply",
        label="Kaasamise tagasiside lisamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {
                "engagement": str(w["waiting_engagement"].pk),
                "summary": "Loata salvestatud tagasiside.",
            },
        ),
        probe=lambda w: w["matter"].external_positions.count(),
    ),
    # 2. Received feedback naming **no organisation at all** — the shape only
    #    «Saadeti Kojale» accepts (docs/adr/0101). A payload a forbidden actor
    #    could not have sent even with permission would make this row prove
    #    nothing.
    WriteRoute(
        name="matters:add_engagement_reply",
        label="Meile saadetud tagasiside lisamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {
                "provenance": ExternalPositionProvenance.RECEIVED.value,
                "summary": "Loata salvestatud tagasiside.",
            },
        ),
        probe=lambda w: w["matter"].external_positions.count(),
    ),
    # 3. A position published elsewhere, its link alone as the source
    #    (docs/adr/0084 §3) and its author named (docs/adr/0091 §3.3).
    WriteRoute(
        name="matters:add_engagement_reply",
        label="Välise seisukoha lisamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {
                "provenance": ExternalPositionProvenance.DISCOVERED.value,
                "organisation": str(w["organisation"].pk),
                "url": "https://example.org/loata-seisukoht",
            },
        ),
        probe=lambda w: w["matter"].external_positions.count(),
    ),
    # `Koja arvamus` — the Chamber's own opinion, recorded from the Teema page
    # through the service `Dokumendid` already posts to. It writes a canonical
    # SENT `Submission`, its recipients, its `Document` and its immutable
    # version, so a forbidden actor reaching it would be filing a letter this
    # office never sent (docs/adr/0091 §6).
    #
    # The probe counts submissions rather than documents: the document is the
    # evidence and the submission is the claim, and it is the claim that must not
    # appear.
    WriteRoute(
        name="matters:add_koda_opinion",
        label="Koja arvamuse registreerimine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {
                "recipients": [str(w["organisation"].pk)],
                "sent_on": format_estonian_date(timezone.localdate()),
                "title": "Loata registreeritud arvamus",
            },
        ),
        files=lambda: {"upload": _pdf("loata-arvamus.pdf")},
        probe=lambda w: w["matter"].submissions.count(),
    ),
    WriteRoute(
        name="matters:update_external_position",
        label="Välise seisukoha parandamine",
        request=lambda w: (
            {"pk": w["matter"].pk, "position_id": w["external_position"].pk},
            {
                "organisation": str(w["organisation"].pk),
                "url": "https://example.org/loata-parandatud",
                "position_precision": "EXACT",
                "revision": "",
            },
        ),
        probe=lambda w: (
            w["external_position"]
            .__class__.objects.values_list("url", flat=True)
            .get(pk=w["external_position"].pk)
        ),
    ),
    # `Menetluse areng`, in both of its write routes: the record, and the
    # correction to one. Both are ordinary new business content on an open
    # Matter — like a `Väline seisukoht` correction and unlike the overview's
    # link correction, a development correction is refused on a closed file,
    # because every field on the record is substantive (docs/adr/0084 §8).
    WriteRoute(
        name="matters:update_development",
        label="Menetluse arengu parandamine",
        request=lambda w: (
            {"pk": w["matter"].pk, "development_id": w["development"].pk},
            {
                "title": "Komisjon arutas eelnõu",
                "note": "",
                "occurred_on": "",
                "areng_precision": "EXACT",
                "revision": "",
            },
        ),
        probe=lambda w: (
            w["development"]
            .__class__.objects.values_list("title", flat=True)
            .get(pk=w["development"].pk)
        ),
    ),
    # `Muuda kulgu` — which phases this file's `Menetluse kulg` shows, and when.
    #
    # A business write like any other, and classified here for the same reason:
    # it stores a per-Matter row, it is refused on a closed file by
    # `lock_open_matter_for_business_write`, and a reader must not be able to
    # reach it. That it edits a *presentation* rather than an event changes who
    # may do it not at all.
    WriteRoute(
        name="matters:timeline_steps",
        label="Menetluse kulu muutmine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            # `kooskolastus` unticked — «take this phase off this file's rail»,
            # which is the write with the smallest payload the panel can make.
            {},
        ),
        probe=lambda w: sorted(
            MatterTimelineStep.objects.filter(matter=w["matter"]).values_list("phase_key", "hidden")
        ),
    ),
    # A click on one `Menetluse kulg` step: its date. The same row and the same
    # open-Matter lock as `Muuda kulgu`, one phase at a time (docs/adr/0100,
    # amendment of 2026-10-26).
    WriteRoute(
        name="matters:rail_step_date",
        label="Menetluse sammu kuupäev",
        request=lambda w: (
            {"pk": w["matter"].pk, "key": "valitsus"},
            {"kp_precision": "YEAR", "kp_year": "2030"},
        ),
        probe=lambda w: sorted(
            MatterTimelineStep.objects.filter(matter=w["matter"]).values_list(
                "phase_key", "occurs_on", "occurs_on_precision"
            )
        ),
    ),
    # `+ Lisa fail` — another paper supporting a step already on the file. New
    # business content on an open Matter like every other evidence capture, and
    # deliberately separate from the correction above: one changes what the row
    # says, the other adds a document to what it says, and an unauthorized caller
    # must be refused both (docs/adr/0084 §8).
    WriteRoute(
        name="matters:add_development_evidence",
        label="Faili lisamine märkele",
        request=lambda w: ({"pk": w["matter"].pk, "development_id": w["development"].pk}, {}),
        files=lambda: {"attachments": _pdf("loata-menetluse-toend.pdf")},
        probe=lambda w: DocumentLink.objects.filter(
            procedural_development=w["development"]
        ).count(),
    ),
    # `+ Lisa fail` on a recorded `Väline seisukoht` — the act the position did
    # not have until QA-021: files arrived only with the capture, so a position
    # paper that turned up a week later had nowhere to go. New business content
    # on an open Matter like every other evidence capture, and an unauthorized
    # caller must be refused it (docs/adr/0103 §2).
    WriteRoute(
        name="matters:add_external_position_evidence",
        label="Faili lisamine seisukohale",
        request=lambda w: ({"pk": w["matter"].pk, "position_id": w["external_position"].pk}, {}),
        files=lambda: {"attachments": _pdf("loata-seisukoha-toend.pdf")},
        probe=lambda w: DocumentLink.objects.filter(
            external_position=w["external_position"]
        ).count(),
    ),
    # `Muuda` on a recorded `Koja arvamus` — the four facts the chronology row
    # prints. It corrects what the file says about a send rather than the send,
    # and it is deliberately **not** gated on the Matter being open: correcting
    # a recorded send on a closed file is what `withdraw_submission` already
    # does. What it is gated on is business-write authorization, which is what
    # this matrix asserts (docs/adr/0103 §1).
    WriteRoute(
        name="matters:update_sent_opinion",
        label="Koja arvamuse andmete parandamine",
        request=lambda w: (
            {"pk": w["matter"].pk, "submission_id": w["sent_submission"].pk},
            {
                "sent_on": "14.05.2026",
                "kind": "FORMAL_OPINION",
                "summary": "Loata parandus",
                "recipients": [str(w["organisation"].pk)],
                "revision": "",
            },
        ),
        probe=lambda w: (
            w["sent_submission"]
            .__class__.objects.values_list("summary", flat=True)
            .get(pk=w["sent_submission"].pk)
        ),
    ),
    # `Kustuta` on a user-created block of `Teema käik`. One route for eight
    # record families, so one entry here: what a forbidden actor must not be
    # able to do is take a record off somebody else's file, and the family they
    # aim it at changes nothing about that (OWNER-04, docs/adr/0102 §5).
    WriteRoute(
        name="matters:remove_record",
        label="Kirje eemaldamine teema käigust",
        request=lambda w: (
            {
                "pk": w["matter"].pk,
                "kind": "marge",
                "record_id": w["development"].pk,
            },
            {"revision": ""},
        ),
        probe=lambda w: (
            w["development"]
            .__class__.objects.filter(pk=w["development"].pk, removed_at__isnull=True)
            .count()
        ),
    ),
    # `Menetluse link`, in both of its write routes. Adding one is ordinary new
    # business content on an open Matter; correcting one is allowed on a closed
    # file as well, exactly like the overview's link correction below and for
    # the same reason — closure has never meant that an address recorded
    # wrongly must stay wrong (docs/adr/0089 §6).
    # There is deliberately no `matters:add_procedural_link` entry. The route
    # is gone with the launcher chip it served: `Menetluse link` is a fact about
    # the Matter and is recorded through `matters:matter_edit`, which is in this
    # matrix a few entries above (docs/adr/0097 §5). Correcting one is still its
    # own route and is below.
    WriteRoute(
        name="matters:correct_procedural_link",
        label="Menetluse lingi parandamine",
        request=lambda w: (
            {"pk": w["matter"].pk, "link_id": w["procedural_link"].pk},
            {
                "kind": "RIIGIKOGU",
                "url": "https://riigikogu.ee/loata-parandatud",
                "label": "",
                "revision": "",
            },
        ),
        probe=lambda w: (
            w["procedural_link"]
            .__class__.objects.values_list("url", flat=True)
            .get(pk=w["procedural_link"].pk)
        ),
        events=(ChangeEventType.PROCEDURAL_LINK_CORRECTED,),
    ),
    WriteRoute(
        name="matters:correct_website_overview",
        label="Ülevaate / uudise lingi parandamine",
        request=lambda w: (
            {"pk": w["matter"].pk, "overview_id": w["published_overview"].pk},
            {
                "url": "https://koda.ee/uudised/loata-parandatud",
                "published_on": "1.12.2026",
                "revision": "",
            },
        ),
        probe=lambda w: (
            w["published_overview"]
            .__class__.objects.values_list("url", "published_on")
            .get(pk=w["published_overview"].pk)
        ),
        events=(ChangeEventType.WEBSITE_OVERVIEW_LINK_CORRECTED,),
    ),
    # `Lõpeta teema`, restored by docs/adr/0131's amendment of 2026-10-25.
    WriteRoute(
        name="matters:close_from_workspace",
        label="Teema lõpetamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {"disposition": "MONITORING_STOPPED", "explanation": "Loata lõpetamine"},
        ),
        probe=lambda w: Matter.objects.values_list("is_open", "disposition").get(pk=w["matter"].pk),
        events=(ChangeEventType.MATTER_CLOSED,),
    ),
    WriteRoute(
        name="matters:save_note",
        label="Isikliku märkme salvestamine",
        request=lambda w: ({"pk": w["matter"].pk}, {"note-body": "Loata märge"}),
        probe=lambda w: w["matter"].personal_notes.count(),
    ),
    WriteRoute(
        name="matters:closure_hold_release",
        label="Ootel sulgemise vabastamine (TL-02)",
        request=lambda w: ({"pk": w["matter"].pk}, {"kinnitus": "0" * 16}),
        probe=lambda w: Matter.objects.values_list("is_open", flat=True).get(pk=w["matter"].pk),
    ),
    WriteRoute(
        name="matters:reopen",
        label="Teema taasavamine",
        request=lambda w: ({"pk": w["closed"].pk}, {}),
        probe=lambda w: Matter.objects.values_list("is_open", flat=True).get(pk=w["closed"].pk),
    ),
    WriteRoute(
        name="matters:update_summary",
        label="Lühikokkuvõtte salvestamine",
        request=lambda w: ({"pk": w["matter"].pk}, {"brief_summary": "Loata kokkuvõte"}),
        probe=lambda w: Matter.objects.values_list("brief_summary", flat=True).get(
            pk=w["matter"].pk
        ),
    ),
    WriteRoute(
        name="intelligence:add_important_date",
        label="Olulise tähtaja lisamine",
        request=lambda w: (
            {"matter_id": w["matter"].pk},
            {"title": "Loata tähtaeg", "precision": "YEAR", "year": "2030"},
        ),
        probe=lambda w: w["matter"].important_dates.count(),
    ),
    WriteRoute(
        name="submissions:register_sent",
        label="Saatmise registreerimine",
        request=lambda w: (
            {"matter_id": w["matter"].pk},
            {
                # Prefixed, because Dokumendid renders three forms carrying a
                # `title` and one `id_title` for all of them is an ambiguous
                # label (app/submissions/forms.py).
                "saadetud-document": str(w["sent_submission"].final_version.document_id),
                "saadetud-title": "Loata registreeritud arvamus",
                "saadetud-kind": "FORMAL_OPINION",
            },
        ),
        probe=lambda w: w["matter"].submissions.count(),
    ),
    WriteRoute(
        name="submissions:mark_sent",
        label="Arvamuse saadetuks märkimine",
        request=lambda w: ({"pk": w["submission"].pk}, {"channel": "EIS"}),
        probe=lambda w: (
            w["submission"]
            .__class__.objects.values_list("status", flat=True)
            .get(pk=w["submission"].pk)
        ),
    ),
    WriteRoute(
        name="submissions:metadata",
        label="Arvamuse märksõnad ja seosed",
        # A `Tag` built here rather than taken from the world, because the
        # fixture carries none and a payload naming nothing would leave this
        # route unable to write even for an allowed actor — which is the one
        # thing this matrix must not accept as a refusal.
        request=lambda w: (
            {"pk": w["submission"].pk},
            {"tags": [str(w["tag"].pk)], "website_overviews": [str(w["planned_overview"].pk)]},
        ),
        probe=lambda w: (
            w["submission"].tag_assignments.count() + w["submission"].website_overview_links.count()
        ),
        events=(
            ChangeEventType.SUBMISSION_TAG_ASSIGNED,
            ChangeEventType.SUBMISSION_OVERVIEW_LINKED,
        ),
    ),
    WriteRoute(
        name="submissions:withdraw",
        label="Arvamuse tagasivõtmine",
        request=lambda w: ({"pk": w["sent_submission"].pk}, {"reason": "Loata"}),
        probe=lambda w: (
            w["sent_submission"]
            .__class__.objects.values_list("status", flat=True)
            .get(pk=w["sent_submission"].pk)
        ),
    ),
    WriteRoute(
        # r104 J-05: the audited «Registreeriti ekslikult» correction.
        name="submissions:void_registration",
        label="Arvamuse ekslik registreerimine",
        request=lambda w: ({"pk": w["sent_submission"].pk}, {"reason": "Loata"}),
        probe=lambda w: (
            w["sent_submission"]
            .__class__.objects.values_list("status", flat=True)
            .get(pk=w["sent_submission"].pk)
        ),
    ),
    WriteRoute(
        name="matters:intake_stage",
        label="Uus teema: faili ettevalmistamine",
        request=lambda w: ({}, {}),
        files=lambda: {"files": _pdf("loata-ettevalmistatud.pdf")},
        probe=lambda w: MatterIntakeFile.objects.count(),
    ),
    WriteRoute(
        name="documents:upload_evidence",
        label="Tõendi üleslaadimine",
        request=lambda w: (
            {"matter_id": w["matter"].pk},
            {"role": DocumentRole.INCOMING_AUTHORITY},
        ),
        files=lambda: {"upload": _pdf("loata-toend.pdf")},
        probe=lambda w: w["matter"].documents.count(),
    ),
    WriteRoute(
        name="documents:change_role",
        label="Dokumendi liigi muutmine",
        request=lambda w: ({"pk": w["plain_document"].pk}, {"role": DocumentRole.OTHER}),
        probe=lambda w: (
            w["plain_document"]
            .__class__._base_manager.values_list("role", flat=True)
            .get(pk=w["plain_document"].pk)
        ),
        events=(ChangeEventType.DOCUMENT_ROLE_CHANGED,),
    ),
    # `Muuda` on a Dokumendid row — the display title only (docs/adr/0142).
    WriteRoute(
        name="documents:rename",
        label="Dokumendi pealkirja muutmine",
        request=lambda w: ({"pk": w["plain_document"].pk}, {"title": "Loata pealkiri"}),
        probe=lambda w: (
            w["plain_document"]
            .__class__._base_manager.values_list("title", flat=True)
            .get(pk=w["plain_document"].pk)
        ),
        events=(ChangeEventType.DOCUMENT_TITLE_CHANGED,),
    ),
    # -- `Soovitatud järgmisena` (docs/adr/0141) ----------------------------
    #
    # Fired at `planned`, which carries the background sequence and nothing
    # current, so each act has a real suggestion to start or dismiss.
    WriteRoute(
        name="matters:start_plan_step",
        label="Soovituse alustamine",
        request=lambda w: (
            {"pk": w["planned"].pk, "step_id": _plan_step(w, "read-material").pk},
            {},
        ),
        probe=lambda w: w["planned"].next_actions.filter(status=ActionStatus.OPEN).count(),
        events=(ChangeEventType.PLAN_STEP_ACTIVATED, ChangeEventType.NEXT_ACTION_SET),
    ),
    WriteRoute(
        name="matters:dismiss_plan_step",
        label="Soovituse eemaldamine",
        request=lambda w: (
            {"pk": w["planned"].pk, "step_id": _plan_step(w, "read-material").pk},
            {"revision": _plan_revision(w["planned"])},
        ),
        probe=lambda w: _plan_step(w, "read-material").state,
        events=(ChangeEventType.PLAN_STEP_SKIPPED,),
    ),
    # -- Planned actions (docs/adr/0143) ---------------------------------------
    #
    # Fired at `matter`, whose `action` is current, so `+ Määra` plans rather
    # than sets; `planned_action` is the row `Muuda` and `×` name.
    WriteRoute(
        name="matters:add_planned_action",
        label="Planeeritud tegevuse lisamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {
                "text": "Loata plaan",
                "target_date": (timezone.localdate() + timedelta(days=9)).strftime("%d.%m.%Y"),
            },
        ),
        probe=lambda w: w["matter"].next_actions.filter(status=ActionStatus.PLANNED).count(),
        events=(ChangeEventType.NEXT_ACTION_SET,),
    ),
    WriteRoute(
        name="matters:change_planned_action",
        label="Planeeritud tegevuse muutmine",
        request=lambda w: (
            {"pk": w["matter"].pk, "action_id": w["planned_action"].pk},
            {
                "text": "Loata muudatus",
                "target_date": (timezone.localdate() + timedelta(days=10)).strftime("%d.%m.%Y"),
            },
        ),
        probe=lambda w: (
            w["planned_action"]
            .__class__.objects.values_list("status", flat=True)
            .get(pk=w["planned_action"].pk)
        ),
        events=(ChangeEventType.NEXT_ACTION_SET,),
    ),
    # «Nihuta kuupäeva» (docs/adr/0143, amendment of 2026-10-26): the same
    # canonical edit as the route above, so the same gate and the same event.
    WriteRoute(
        name="matters:shift_action_date",
        label="Tegevuse kuupäeva nihutamine",
        request=lambda w: (
            {"pk": w["matter"].pk, "action_id": w["planned_action"].pk},
            {
                "nihe": "paev",
                "kuupaev": w["planned_action"].target_date.isoformat(),
                "tagasi": "/minu-asjad/",
            },
        ),
        probe=lambda w: (
            w["planned_action"]
            .__class__.objects.values_list("status", flat=True)
            .get(pk=w["planned_action"].pk)
        ),
        events=(ChangeEventType.NEXT_ACTION_SET,),
    ),
    WriteRoute(
        name="matters:complete_planned_action",
        label="Planeeritud tegevuse lõpetamine",
        request=lambda w: (
            {"pk": w["matter"].pk, "action_id": w["planned_action"].pk},
            {"body": "Loata tehtud"},
        ),
        probe=lambda w: (
            w["planned_action"]
            .__class__.objects.values_list("status", flat=True)
            .get(pk=w["planned_action"].pk)
        ),
        events=(ChangeEventType.NEXT_ACTION_COMPLETED,),
    ),
    WriteRoute(
        name="matters:cancel_planned_action",
        label="Planeeritud tegevuse eemaldamine",
        request=lambda w: ({"pk": w["matter"].pk, "action_id": w["planned_action"].pk}, {}),
        probe=lambda w: (
            w["planned_action"]
            .__class__.objects.values_list("status", flat=True)
            .get(pk=w["planned_action"].pk)
        ),
        events=(ChangeEventType.NEXT_ACTION_CANCELLED,),
    ),
    # `Arvamuse järelkontroll` — what a check found, and its day (docs/adr/0146).
    WriteRoute(
        name="matters:check_follow_up",
        label="Järelkontrolli tulemus",
        request=lambda w: (
            {"pk": w["follow_up_matter"].pk, "action_id": w["follow_up_check"].pk},
            {"outcome": "RESPONSE_RECEIVED", "body": "Loata vastus"},
        ),
        probe=lambda w: (
            w["follow_up_check"]
            .__class__.objects.values_list("status", "follow_up_outcome")
            .get(pk=w["follow_up_check"].pk)
        ),
        events=(ChangeEventType.NEXT_ACTION_COMPLETED,),
    ),
    WriteRoute(
        name="matters:reschedule_follow_up",
        label="Järelkontrolli kuupäeva muutmine",
        request=lambda w: (
            {"pk": w["follow_up_matter"].pk, "action_id": w["follow_up_check"].pk},
            {"target_date": (timezone.localdate() + timedelta(days=12)).strftime("%d.%m.%Y")},
        ),
        probe=lambda w: (
            w["follow_up_check"]
            .__class__.objects.values_list("target_date", flat=True)
            .get(pk=w["follow_up_check"].pk)
        ),
        events=(ChangeEventType.NEXT_ACTION_RESCHEDULED,),
    ),
    # «Planeeri järelkontroll» — a check a closure ended, planned again on the
    # reopened Teema (owner decision D9, docs/adr/0146 §8 amended).
    WriteRoute(
        name="matters:restart_follow_up",
        label="Järelkontrolli uuesti planeerimine",
        request=lambda w: (
            {"pk": w["restart_matter"].pk, "follow_up_id": w["restart_follow_up"].pk},
            {"target_date": (timezone.localdate() + timedelta(days=14)).strftime("%d.%m.%Y")},
        ),
        probe=lambda w: (
            w["restart_follow_up"]
            .__class__.objects.values_list("state", flat=True)
            .get(pk=w["restart_follow_up"].pk)
        ),
        events=(ChangeEventType.NEXT_ACTION_SET,),
    ),
    WriteRoute(
        name="documents:remove",
        label="Dokumendi eemaldamine",
        request=lambda w: ({"pk": w["plain_document"].pk}, {}),
        probe=lambda w: (
            w["plain_document"]
            .__class__._base_manager.values_list("removed_at", flat=True)
            .get(pk=w["plain_document"].pk)
        ),
        events=(ChangeEventType.DOCUMENT_REMOVED,),
    ),
    WriteRoute(
        name="matters:add_working_document",
        label="Töödokumendi lisamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {"title": "Loata töödokument", "web_url": "https://example.invalid/a"},
        ),
        # A working document is a `Document` with a role, not its own table.
        probe=lambda w: w["matter"].documents.filter(role=DocumentRole.WORKING_DOCUMENT).count(),
    ),
    # «Muud tööd» (docs/adr/0290): a page, its years, its rows and its related Teemad.
    WriteRoute(
        name="other_work:create",
        label="Uus töö",
        request=lambda w: ({}, {"title": "Loata töö"}),
        probe=lambda w: Matter.with_other_work.filter(title="Loata töö").count(),
    ),
    WriteRoute(
        name="other_work:edit",
        label="Töö muutmine",
        request=lambda w: ({"pk": w["work"].pk}, {"title": "Loata nimi"}),
        probe=lambda w: Matter.with_other_work.get(pk=w["work"].pk).title,
        events=(ChangeEventType.MATTER_TITLE_CHANGED,),
    ),
    WriteRoute(
        name="other_work:end",
        label="Töö lõpetamine",
        request=lambda w: ({"pk": w["work"].pk}, {}),
        probe=lambda w: Matter.with_other_work.get(pk=w["work"].pk).is_open,
        events=(ChangeEventType.MATTER_CLOSED,),
    ),
    WriteRoute(
        name="other_work:relate",
        label="Töö seotud teema lisamine",
        request=lambda w: (
            {"pk": w["work"].pk},
            {"seo_teemaga_valitud": [str(w["matter"].pk)]},
        ),
        probe=lambda w: MatterRelation.objects.count(),
        events=(ChangeEventType.MATTER_RELATION_ADDED,),
    ),
    WriteRoute(
        name="other_work:unrelate",
        label="Töö seotud teema eemaldamine",
        request=lambda w: ({"pk": w["work"].pk, "other_id": w["matter"].pk}, {}),
        probe=lambda w: MatterRelation.objects.count(),
        events=(ChangeEventType.MATTER_RELATION_REMOVED,),
    ),
    WriteRoute(
        name="other_work:year_edit",
        label="Töö aasta muutmine",
        request=lambda w: (
            {"pk": w["work"].pk, "year_id": w["work_year"].pk},
            {"label": "2031"},
        ),
        probe=lambda w: list(w["work"].other_work_years.values_list("label")),
        events=(ChangeEventType.OTHER_WORK_YEAR_CHANGED,),
    ),
    WriteRoute(
        name="other_work:year_remove",
        label="Töö aasta kustutamine",
        request=lambda w: ({"pk": w["work"].pk, "year_id": w["work_year"].pk}, {}),
        probe=lambda w: w["work"].other_work_years.count(),
        events=(ChangeEventType.OTHER_WORK_YEAR_REMOVED,),
    ),
    WriteRoute(
        name="other_work:row_add",
        label="Töö rea lisamine",
        request=lambda w: ({"pk": w["work"].pk}, {"lisa": "koik", "text": "Loata rida"}),
        probe=lambda w: w["work"].other_work_rows.count(),
        events=(ChangeEventType.OTHER_WORK_ROW_ADDED,),
    ),
    WriteRoute(
        name="other_work:row_edit",
        label="Töö rea muutmine",
        request=lambda w: (
            {"pk": w["work"].pk, "row_id": w["work_row"].pk},
            {"text": "Loata muudetud rida"},
        ),
        probe=lambda w: list(w["work"].other_work_rows.values_list("text")),
        events=(ChangeEventType.OTHER_WORK_ROW_CHANGED,),
    ),
    WriteRoute(
        name="other_work:row_remove",
        label="Töö rea kustutamine",
        request=lambda w: ({"pk": w["work"].pk, "row_id": w["work_row"].pk}, {}),
        probe=lambda w: w["work"].other_work_rows.count(),
        events=(ChangeEventType.OTHER_WORK_ROW_REMOVED,),
    ),
    # Last, so that the routes above meet an ended page in the closed-Teema matrix
    # (tests/test_secres_b_closed_matter_boundary.py).
    WriteRoute(
        name="other_work:reopen",
        label="Töö avamine uuesti",
        request=lambda w: ({"pk": w["ended_work"].pk}, {}),
        probe=lambda w: Matter.with_other_work.get(pk=w["ended_work"].pk).is_open,
        events=(ChangeEventType.MATTER_REOPENED,),
    ),
    WriteRoute(
        name="other_work:delete",
        label="Töö kustutamine",
        request=lambda w: ({"pk": w["work"].pk}, {}),
        probe=lambda w: Matter.all_objects.values_list("deleted_at", flat=True).get(
            pk=w["work"].pk
        ),
        events=(ChangeEventType.MATTER_DELETED,),
    ),
    # Seotud materjalid (docs/adr/0062). Six decisions, one gate.
    WriteRoute(
        name="related_materials:link",
        label="Seotud teema lisamine",
        request=lambda w: ({"pk": w["matter"].pk}, {"teema": str(w["monitored"].pk)}),
        probe=lambda w: MatterRelation.objects.count(),
        events=(ChangeEventType.MATTER_RELATION_ADDED,),
    ),
    WriteRoute(
        name="related_materials:unlink",
        label="Seotud teema eemaldamine",
        request=lambda w: ({"pk": w["matter"].pk}, {"teema": str(w["monitored"].pk)}),
        probe=lambda w: MatterRelation.objects.count(),
        events=(ChangeEventType.MATTER_RELATION_REMOVED,),
    ),
    WriteRoute(
        name="related_materials:add_background",
        label="Taustmaterjali lisamine",
        request=lambda w: (
            {"pk": w["monitored"].pk},
            {"liik": "arvamus", "kandidaat": str(w["sent_submission"].pk)},
        ),
        probe=lambda w: MatterBackgroundMaterial.objects.count(),
        events=(ChangeEventType.BACKGROUND_MATERIAL_ADDED,),
    ),
    WriteRoute(
        name="related_materials:remove_background",
        label="Taustmaterjali eemaldamine",
        request=lambda w: (
            {"pk": w["monitored"].pk},
            {"liik": "arvamus", "kandidaat": str(w["sent_submission"].pk)},
        ),
        probe=lambda w: MatterBackgroundMaterial.objects.count(),
        events=(ChangeEventType.BACKGROUND_MATERIAL_REMOVED,),
    ),
    WriteRoute(
        name="related_materials:dismiss",
        label="Soovituse peitmine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {"liik": "teema", "kandidaat": str(w["monitored"].pk)},
        ),
        probe=lambda w: RelatedSuggestionDismissal.objects.count(),
    ),
    WriteRoute(
        name="related_materials:restore",
        label="Soovituse taastamine",
        request=lambda w: (
            {"pk": w["matter"].pk},
            {"liik": "teema", "kandidaat": str(w["monitored"].pk)},
        ),
        probe=lambda w: RelatedSuggestionDismissal.objects.count(),
    ),
    # «Saatja ja valdkond» (ADR 0215): confirming a proposal writes the Teema's
    # senders and Valdkonnad through the audited setters.
    WriteRoute(
        name="reporting:classification_decide",
        label="Saatja ja valdkonna kinnitamine",
        # What the row's form sends: its proposed Valdkond comes checked. A
        # confirmation that writes nothing is refused (QA26-DATA-02).
        request=lambda w: (
            {"pk": w["suggestion"].pk},
            {"otsus": "kinnita", "valdkond": "maksud-ja-toll"},
        ),
        probe=lambda w: _suggestion_state(w),
        events=(ChangeEventType.MATTER_POLICY_AREAS_CHANGED,),
    ),
    WriteRoute(
        name="reporting:classification_accept_page",
        label="Saatja ja valdkonna kinnitamine lehe kaupa",
        request=lambda w: ({}, {"ettepanek": str(w["suggestion"].pk)}),
        probe=lambda w: _suggestion_state(w),
        events=(ChangeEventType.MATTER_POLICY_AREAS_CHANGED,),
    ),
    # Ootab otsust (ADR 0283): the same decisions, one row or the ticked ones.
    WriteRoute(
        name="haldus:waiting_row",
        label="Ootab otsust: vastus",
        request=lambda w: (
            {"kind": "valdkond", "pk": w["suggestion"].pk},
            {"otsus": "jah", "nahtud": _waiting_token(w)},
        ),
        probe=lambda w: _suggestion_state(w),
        events=(ChangeEventType.MATTER_POLICY_AREAS_CHANGED,),
    ),
    WriteRoute(
        name="haldus:waiting_confirm",
        label="Ootab otsust: Kinnita valitud",
        request=lambda w: (
            {"kind": "valdkond"},
            {"rida": f"{w['suggestion'].pk}:{_waiting_token(w)}"},
        ),
        probe=lambda w: _suggestion_state(w),
        events=(ChangeEventType.MATTER_POLICY_AREAS_CHANGED,),
    ),
    # Ajaloolised kirjad (ADR 0216): a decision on a Postipoiss letter — here
    # «Jäta taustaks», which needs no Teema and still records its person.
    WriteRoute(
        name="haldus:letters_decide",
        label="Ajaloolise kirja otsus",
        request=lambda w: ({"pk": w["letter_pairing"].pk}, {"otsus": "taust"}),
        probe=lambda w: _letter_pairing_state(w),
    ),
    # «Uued dokumendid registrites» (ADR 0217): adding a finding records a
    # `Menetluse areng` on the Teema through `+ Märge`'s use case.
    WriteRoute(
        name="register_watch:decide",
        label="Registrist leitud dokumendi lisamine",
        request=lambda w: ({"pk": w["finding"].pk}, {"otsus": "lisa"}),
        probe=lambda w: _finding_state(w),
        events=(ChangeEventType.PROCEDURAL_DEVELOPMENT_RECORDED,),
    ),
    # «Otsingusõnad» (ADR 0217 §7): the words a Teema is searched by in a register.
    WriteRoute(
        name="register_watch:phrase",
        label="Registri otsingusõnade muutmine",
        request=lambda w: ({"pk": w["matter"].pk}, {"allikas": "ADR_RAM", "sonad": "kindlustus"}),
        probe=lambda w: _phrase_state(w),
    ),
)


def _waiting_token(world):
    """What the row showed: an answer to anything else is refused as changed meanwhile."""
    from app.haldus.waiting import KINDS

    kind = next(kind for kind in KINDS if kind.key == "valdkond")
    row = kind.find(world["matter"].owner, world["suggestion"].pk)
    return row.token if row else ""


def _letter_pairing_state(world):
    from app.legacy_import.postipoiss_models import PostipoissPairing

    row = PostipoissPairing.objects.get(pk=world["letter_pairing"].pk)
    return (row.state, row.decided_by_id, row.matter_id)


def _suggestion_state(world):
    from app.reporting.models import ClassificationSuggestion

    row = ClassificationSuggestion.objects.get(pk=world["suggestion"].pk)
    return (row.status, sorted(row.matter.policy_areas.values_list("key", flat=True)))


def _phrase_state(world):
    from app.register_watch.models import WatchTarget

    return sorted(
        WatchTarget.objects.filter(matter=world["matter"]).values_list("identifier", "active")
    )


def _finding_state(world):
    from app.matters.models import MatterProceduralDevelopment
    from app.register_watch.models import WatchFinding

    row = WatchFinding.objects.get(pk=world["finding"].pk)
    return (row.status, MatterProceduralDevelopment.objects.filter(matter=row.matter).count())


def _pdf(filename: str):
    from django.core.files.uploadedfile import SimpleUploadedFile

    return SimpleUploadedFile(filename, b"%PDF-1.4\nsyntethic", content_type="application/pdf")


# ---------------------------------------------------------------------------
# The world every route is fired at
# ---------------------------------------------------------------------------


def _build_world():
    from app.documents.services import add_evidence_version
    from app.matters.closure_services import close_matter
    from app.matters.engagement_services import add_engagement
    from app.matters.enums import EngagementKind
    from app.matters.external_position_services import record_external_position
    from app.matters.matter_create_services import create_matter
    from app.matters.procedural_development_services import record_procedural_development
    from app.matters.procedural_link_services import record_procedural_link
    from app.matters.website_overview_services import (
        plan_website_overview,
        publish_website_overview,
    )

    author = factories.UserFactory()
    organisation = factories.OrganisationFactory()
    # Explicit references in a range the allocator will not reach: `create_matter`
    # below allocates from 2026_1 upwards and the factory's own sequence starts
    # there too, so the two collide on the uniqueness constraint.
    matter = factories.MatterFactory(
        owner=author, title="Tavaline avatud teema", reference_year=2099, reference_number=901
    )
    # One reviewed `Õigusakt`, so the file is read against a procedure and
    # `matters:timeline_steps` has phases to hide. A route whose form offers no
    # fields writes nothing whoever posts to it, and a refusal assertion over a
    # write that could not happen is coverage that is not there.
    matter.legal_instruments.set([LegalInstrumentType.objects.get(key="seadus")])
    other = factories.UserFactory()

    # Dated, because the database refuses a DO/DEADLINE without one — the same
    # constraint that keeps a "deadline" with no date out of the register.
    action = factories.NextActionFactory(
        matter=matter,
        responsible=author,
        target_date=timezone.localdate() + timedelta(days=3),
    )
    # Its own Matter: only one action may be open on a Matter at a time, and
    # both of these have to be open for their routes to be reachable at all.
    monitored = factories.MatterFactory(
        owner=author, title="Jälgitav teema", reference_year=2099, reference_number=902
    )
    review_action = factories.NextActionFactory(
        matter=monitored,
        responsible=author,
        kind=ActionKind.MONITOR,
        date_semantics=DateSemantics.REVIEW_ON,
        target_date=timezone.localdate(),
    )

    closed = create_matter(title="Suletud teema", actor=author, owner=author)
    close_matter(matter=closed, actor=author, disposition="COMPLETED")

    # An entry already in the chronology, for the correction route: `Muuda`
    # changes a record that exists rather than creating one, so a world without
    # one would have nothing for a forbidden actor to be refused *on*.
    entry = factories.EntryFactory(matter=matter, author=author, body="<p>Algne sõnastus.</p>")

    # An `Ülevaade / uudis` in each of the two states the write routes act on:
    # one still owed, for the publish and cancel routes, and one already
    # published, for the correction route — which, like `matters:edit_entry`,
    # changes a record that exists rather than creating one.
    # A `Väline seisukoht` already on the file, for the correction route:
    # `Muuda` changes a record that exists rather than creating one, so a world
    # without one would have nothing for a forbidden actor to be refused *on*.
    external_position = record_external_position(
        matter=matter,
        organisation=organisation,
        url="https://example.org/olemasolev-seisukoht",
        actor=author,
    )

    # A `Menetluse areng` already on the file, for the correction route: `Muuda`
    # changes a record that exists rather than creating one, so a world without
    # one would have nothing for a forbidden actor to be refused *on* — and the
    # refusal would be indistinguishable from a 404 for a row that is not there.
    development = record_procedural_development(
        matter=matter,
        title="Ministeerium saatis uue eelnõu versiooni",
        note="Versioon ei arvesta meie varasemat ettepanekut.",
        actor=author,
    )

    # A consultation round still waiting for answers, for the completion route:
    # `Lõpeta kaasamine` ends a wait that exists rather than creating one, so a
    # world without one would have nothing for a forbidden actor to be refused
    # *on* — and the refusal would be indistinguishable from the service's own
    # «this round is not waiting» (docs/adr/0086 §6).
    waiting_engagement = add_engagement(
        matter=matter,
        kind=EngagementKind.SURVEY,
        title="Ootel kaasamine",
        feedback_deadline=timezone.localdate() + timedelta(days=7),
        actor=author,
    )

    # And a round nobody is waiting on, for `Ootan tagasisidet`: opening a wait
    # refuses a round that already has one, so firing at `waiting_engagement`
    # would produce a refusal that is the service's state rule rather than the
    # boundary this file measures (docs/adr/0091 §2).
    quiet_engagement = add_engagement(
        matter=matter,
        kind=EngagementKind.SURVEY,
        title="Ootuseta kaasamine",
        actor=author,
    )

    # One recorded `Menetluse link`, for the correction route: correcting one
    # changes a row that exists, so a world without one would have nothing for a
    # forbidden actor to be refused *on* — and the refusal would be
    # indistinguishable from a 404 on a link that was never there.
    procedural_link = record_procedural_link(
        matter=matter,
        kind="EIS",
        url="https://eelnoud.valitsus.ee/olemasolev-toimik",
        actor=author,
    )

    planned_overview = plan_website_overview(matter=matter, actor=author)
    published_overview = publish_website_overview(
        overview=plan_website_overview(matter=matter, actor=author),
        url="https://koda.ee/uudised/olemasolev",
        published_on=timezone.localdate(),
        actor=author,
    )

    submission = factories.SubmissionFactory(matter=matter, title="Mustand")
    document = factories.DocumentFactory(matter=matter)
    version = add_evidence_version(
        document=document,
        content=b"%PDF-1.4\nlopp",
        original_filename="lopp.pdf",
        mime_type="application/pdf",
    )
    sent_submission = factories.SubmissionFactory(
        matter=matter,
        title="Saadetud",
        status=SubmissionStatus.SENT,
        sent_at=timezone.now(),
        final_version=version,
    )
    # An ordinary file no opinion stands on, for `Muuda liiki` and `Eemalda`
    # (docs/adr/0120 §5): on the letter above both would be the service's own
    # refusal rather than the boundary this file measures.
    plain_document = factories.DocumentFactory(matter=matter, role=DocumentRole.MEMBER_FEEDBACK)
    add_evidence_version(
        document=plain_document,
        content=b"%PDF-1.4\ntavaline",
        original_filename="tavaline.pdf",
        mime_type="application/pdf",
    )

    # Its own Matter, and unowned: the register's «Määra ▾» exists only on a row
    # that has nobody, and firing at an owned one would prove nothing.
    unowned = factories.MatterFactory(
        owner=None, title="Vastutajata teema", reference_year=2099, reference_number=911
    )

    # A Matter carrying the background sequence behind `Soovitatud järgmisena`
    # and nothing current (docs/adr/0141).
    from app.workflow.plan import seed_standard_plan

    planned = factories.MatterFactory(
        owner=author, title="Soovitusega teema", reference_year=2099, reference_number=912
    )
    seed_standard_plan(matter=planned, actor=author)

    # A dated future action beside `action`, for `Muuda` and `×` (docs/adr/0143).
    from app.workflow.services import add_planned_action

    planned_action = add_planned_action(
        matter=matter,
        text="Planeeritud tegevus",
        target_date=timezone.localdate() + timedelta(days=21),
        actor=author,
    )

    # A sent opinion and the check its send scheduled, on a Matter of their own
    # (docs/adr/0146).
    from tests.follow_ups import active_check, mark_sent

    follow_up_matter = factories.MatterFactory(
        owner=author, title="Järelkontrolliga teema", reference_year=2099, reference_number=913
    )
    follow_up_check = active_check(mark_sent(follow_up_matter, author, [organisation]))

    # The same, closed with its check and reopened: the check the closure
    # cancelled waits to be planned again by a person (owner decision D9).
    from app.matters.closure_services import close_matter, reopen_matter

    restart_matter = factories.MatterFactory(
        owner=author, title="Taasavatud teema", reference_year=2099, reference_number=914
    )
    restart_check = active_check(mark_sent(restart_matter, author, [organisation]))
    close_matter(
        matter=restart_matter, disposition="COMPLETED", actor=author, follow_ups_confirmed=True
    )
    reopen_matter(matter=restart_matter, actor=author)
    restart_follow_up = restart_check.follow_up

    # «Kontrolli jõustumist» (docs/adr/0188): a commencement today, on a Matter
    # of its own, and the open on-the-day prompt the generator owes for it. (The
    # seven-day stage is no longer generated — owner decision D1, ADR 0198.)
    from app.notifications.models import CommencementReminder
    from app.notifications.services import reconcile_commencement_reminders

    reminder_matter = factories.MatterFactory(
        owner=author, title="Jõustumisega teema", reference_year=2099, reference_number=915
    )
    commencement_day = timezone.localdate()
    commencement = factories.EffectiveDateFactory(
        matter=reminder_matter, date_value=commencement_day, period_end=commencement_day
    )
    reconcile_commencement_reminders()
    reminder = CommencementReminder.objects.get(effective_date=commencement)

    from app.other_work.services import add_row, add_year, create_work, end_work

    work = create_work(title="Tavaline muu töö", owner=author, actor=author)
    work_row = add_row(work=work, year=None, happened_on=None, text="Rida", actor=author)
    work_year = add_year(work=work, label="2030", actor=author)
    ended_work = create_work(title="Lõpetatud muu töö", owner=author, actor=author)
    end_work(work=ended_work, actor=author)
    return {
        "work": work,
        "work_row": work_row,
        "work_year": work_year,
        "ended_work": ended_work,
        "reminder": reminder,
        "matter": matter,
        "planned": planned,
        "planned_action": planned_action,
        "follow_up_matter": follow_up_matter,
        "follow_up_check": follow_up_check,
        "restart_matter": restart_matter,
        "restart_follow_up": restart_follow_up,
        "entry": entry,
        "waiting_engagement": waiting_engagement,
        "quiet_engagement": quiet_engagement,
        "external_position": external_position,
        "development": development,
        "procedural_link": procedural_link,
        "planned_overview": planned_overview,
        "published_overview": published_overview,
        "unowned": unowned,
        "closed": closed,
        "author": author,
        "other_specialist": other,
        "action": action,
        "monitored": monitored,
        "review_action": review_action,
        "submission": submission,
        "sent_submission": sent_submission,
        "plain_document": plain_document,
        "organisation": organisation,
        "stage": factories.StageFactory(),
        # A governed keyword for `submissions:metadata`. The route classifies an
        # opinion rather than creating taxonomy, so a world with no `Tag` would
        # have nothing for it to write and its refusal would prove nothing.
        "tag": factories.TagFactory(),
        "suggestion": _suggestion(matter),
        "letter_pairing": _letter_pairing(),
        "finding": _finding(matter),
    }


def _letter_pairing():
    from app.legacy_import.postipoiss_models import PostipoissLetter, PostipoissPairing

    letter = PostipoissLetter.objects.create(
        kirja_id="V2014-0072", year=2014, title="Arvamus", package_sha256="0" * 64
    )
    return PostipoissPairing.objects.create(letter=letter, tier="F")


def _finding(matter):
    from app.register_watch.models import WatchFinding, WatchTarget

    target = WatchTarget.objects.create(
        matter=matter, source="HTM_REGISTER", identifier="973 SE", label="973 SE", origin="TITLE"
    )
    return WatchFinding.objects.create(
        target=target, matter=matter, external_id="doc:1", title="Muudatusettepanekud"
    )


def _suggestion(matter):
    from app.reporting.models import ClassificationSuggestion

    return ClassificationSuggestion.objects.create(
        matter=matter, policy_area_keys=["maksud-ja-toll"], confidence="h", source="test"
    )


def _post(client, route: WriteRoute, world: dict):
    data = dict(route.payload(world))
    if route.files is not None:
        data.update(route.files())
    return client.post(route.url(world), data)


@pytest.fixture
def world(db):
    """A fresh world per test, for the tests that write to it."""
    return _build_world()


@pytest.fixture(scope="class")
def _unchanged_world(django_db_setup, django_db_blocker):
    from tests.conftest import built_once

    with built_once(django_db_blocker, _build_world) as built:
        yield built


@pytest.fixture
def unchanged_world(db, _unchanged_world):
    """One world for the forbidden-actor matrices, built once (ENG-136).

    Those tests assert that nothing changed — a refused write leaves the state
    and the audit trail exactly as they were — so one world serves all of them.
    Even a write that slipped through would be rolled back with the test's own
    savepoint before the next test runs; the assertion inside the test is what
    catches it. The authorised-actor matrix writes, and keeps `world`.
    """
    return _unchanged_world


class TestRefusedWrites:
    """The forbidden-actor matrices, over one world built for the class (ENG-136).

    A class rather than the module, so the shared world is gone before the
    writing tests below build worlds of their own: the two cannot coexist,
    because every world files the same human references.
    """

    # ---------------------------------------------------------------------------
    # The matrix
    # ---------------------------------------------------------------------------

    @pytest.mark.parametrize("route", WRITE_ROUTES, ids=lambda r: f"{r.name}:{r.label}")
    @pytest.mark.parametrize("actor_name", sorted(FORBIDDEN))
    def test_a_forbidden_actor_cannot_execute_a_business_write(
        self, client, unchanged_world, route, actor_name
    ):
        """Refused, and nothing moved.

        The state assertion is the one that matters. A route that answered 404 and
        wrote anyway would satisfy a status check and fail the product, and that is
        exactly the shape a decorator applied to the wrong line would produce.
        """
        factory, expected = FORBIDDEN[actor_name]
        actor = factory()
        client.force_login(actor)
        before = route.probe(unchanged_world)

        response = _post(client, route, unchanged_world)

        assert response.status_code == expected, (
            f"{actor_name} was not refused by {route.name} ({route.label}): {response.status_code}"
        )
        assert route.probe(unchanged_world) == before, (
            f"{actor_name} changed state through {route.name}"
        )

    @pytest.mark.parametrize("route", WRITE_ROUTES, ids=lambda r: f"{r.name}:{r.label}")
    @pytest.mark.parametrize("actor_name", sorted(FORBIDDEN))
    def test_a_refused_write_records_no_business_history(
        self, client, unchanged_world, route, actor_name
    ):
        """No `ChangeEvent` may claim a refused action happened.

        An audit trail that records work nobody was allowed to do is worse than one
        that records nothing: somebody reading it later cannot tell the difference
        between a change and an attempt.
        """
        factory, _ = FORBIDDEN[actor_name]
        actor = factory()
        client.force_login(actor)
        before = ChangeEvent.objects.count()

        _post(client, route, unchanged_world)

        assert ChangeEvent.objects.count() == before
        assert not ChangeEvent.objects.filter(actor=actor).exists()


@pytest.mark.parametrize("route", WRITE_ROUTES, ids=lambda r: f"{r.name}:{r.label}")
@pytest.mark.parametrize("actor_name", sorted(ALLOWED))
def test_an_authorized_actor_is_not_refused_by_the_write_gate(client, world, route, actor_name):
    """The other half: the boundary must not have closed the product.

    One route per test, on a fresh world. Fired in a loop against a shared one
    they poison each other — restricting a Matter's visibility, or closing it,
    changes what the *next* route is allowed to touch, and the 404 that follows
    is `visible_to` doing its job rather than the write gate doing the wrong
    one. Two different refusals wearing the same status code is precisely the
    confusion this file exists to keep apart (§4).

    Asserted as "not refused by *this* gate" rather than "succeeded", because a
    route may still answer 400 for a payload this matrix did not tailor to it.
    404 is the one answer that would mean the actor was turned away for who they
    are, and no business writer may ever see it here.
    """
    actor = ALLOWED[actor_name]()
    client.force_login(actor)

    response = _post(client, route, world)

    assert response.status_code != 404, f"{actor_name} was refused by {route.name} ({route.label})"


FEEDBACK_ROWS = tuple(r for r in WRITE_ROUTES if r.name == "matters:add_engagement_reply")


@pytest.mark.parametrize("route", FEEDBACK_ROWS, ids=lambda r: r.label)
def test_every_feedback_row_is_a_real_write_for_a_writer(client, world, route):
    """The one-door rows carry payloads the form accepts (docs/adr/0170).

    The matrix above may only claim a refusal of a *write* if the same post,
    sent by somebody allowed to make it, writes. Otherwise a 404 for the
    forbidden actor and a 400 for everybody would look alike from here.
    """
    client.force_login(ALLOWED["SPECIALIST"]())
    before = route.probe(world)

    response = _post(client, route, world)

    assert response.status_code == 200, route.label
    assert route.probe(world) == before + 1, route.label


def test_an_anonymous_write_is_sent_to_sign_in_rather_than_hidden(client, world):
    """`login_required` stays outermost.

    A 404 here would be wrong in the other direction: somebody whose session has
    simply expired should be asked to sign in, not told the application has no
    such page.
    """
    route = WRITE_ROUTES[2]

    response = _post(client, route, world)

    assert response.status_code == 302
    assert "/konto/" in response["Location"]


def test_a_non_writer_learns_nothing_from_the_verb_they_use(client, world):
    """The same 404 for GET as for POST.

    `@business_write_required` sits outside `@require_http_methods` so a reader
    probing a POST-only route gets the same answer as for anything else that
    does not exist. A 405 would confirm the endpoint.
    """
    client.force_login(_reader())
    url = reverse("matters:set_action", kwargs={"pk": world["matter"].pk})

    assert client.get(url).status_code == 404
    assert client.post(url, {}).status_code == 404


# ---------------------------------------------------------------------------
# Break-glass reads more; it does not write
# ---------------------------------------------------------------------------


def test_break_glass_does_not_turn_a_technical_actor_into_an_author(client, world):
    """Seeing restricted material and authoring business data are different.

    A break-glass grant exists so somebody can *read* what an incident requires.
    If it also handed out authorship, the audited emergency read would become an
    unaudited promotion (master specification 5.2).
    """
    from app.accounts.models import BreakGlassGrant

    administrator = _administrator()
    restricted = factories.MatterFactory(
        owner=world["author"],
        visibility=Visibility.RESTRICTED,
        title="Piiratud teema",
        reference_year=2099,
        reference_number=903,
    )
    BreakGlassGrant.objects.create(
        user=administrator,
        granted_by=world["author"],
        reason="Intsidendi uurimine",
        starts_at=timezone.now() - timedelta(minutes=5),
        expires_at=timezone.now() + timedelta(hours=2),
    )
    client.force_login(administrator)

    # The grant is real: the restricted Matter is now readable.
    assert (
        client.get(reverse("matters:matter_detail", kwargs={"pk": restricted.pk})).status_code
        == 200
    )

    # And it authorizes nothing at all on the write side.
    response = client.post(
        reverse("matters:update_field", kwargs={"pk": restricted.pk, "field": "owner"}),
        {"owner": str(administrator.pk)},
    )

    assert response.status_code == 404
    restricted.refresh_from_db()
    assert restricted.owner_id == world["author"].pk


# ---------------------------------------------------------------------------
# Completeness — no unexplained POST write
# ---------------------------------------------------------------------------

#: Mutating routes deliberately outside the business-write boundary, each with
#: the reason it is outside. Anything not here and not in `WRITE_ROUTES` fails
#: the guard below, which is what stops a future mutation arriving unguarded.
CLASSIFIED_ELSEWHERE: dict[str, str] = {
    # C — a person's own private data, keyed on `request.user` and reachable by
    # nobody else. Not business content and not subject to the business-write
    # role: a READER may keep their own notes, and there is no signature
    # anywhere in the call chain that could write somebody else's row
    # (app/matters/person_work.py, tests/test_person_workspace.py).
    "matters:save_scratchpad": "C: the signed-in person's own notepad",
    # C — the recipient's own read receipt on «Uus asi». Not business content:
    # nothing about the Matter changes, and the only row it can touch is one
    # whose `recipient` is `request.user` — the lookup carries that, so there is
    # no id in the URL that reaches somebody else's queue. A READER who has been
    # handed a file may acknowledge having seen it, exactly as they may keep
    # their own notes; the Matter behind it still goes through
    # `get_visible_matter` (app/matters/view_support.py, docs/adr/0051,
    # tests/test_new_assignment_notices.py).
    "matters:open_assignment_notice": "C: the recipient's own read receipt",
    # C — remembered blocks (docs/adr/0194): which informational accordions the
    # signed-in person keeps open. Presentation state keyed on `request.user`,
    # bounded by a registry of keys, with no parameter that names anybody else.
    "accounts:save_disclosure": "C: the signed-in person's own block states",
    "accounts:save_chart_view": "C: the signed-in person's own chart views (ADR 0262)",
    # C — «Minu statistika töölaud» (docs/adr/0281): which blocks the signed-in person
    # keeps, their names, places, widths and views, and the board's period. No
    # parameter names a person; another person's tile is a 404. No business service,
    # no `ChangeEvent` (tests/test_statistics_board.py). `board_remove` reads nothing from
    # the form, so the walk below does not name it; the same file covers it.
    "reporting:board_add": "C: a tile on the signed-in person's own board",
    "reporting:board_rename": "C: the signed-in person's own tile",
    "reporting:board_resize": "C: the signed-in person's own tile",
    "reporting:board_move": "C: the signed-in person's own tile",
    "reporting:board_tile_period": "C: the signed-in person's own tile",
    "reporting:board_view": "C: the signed-in person's own tile",
    "reporting:board_period": "C: the period of the signed-in person's own board",
    "reporting:board_row_size": "C: the row length of the signed-in person's own board",
    "reporting:board_hide_suggestion": "C: a suggestion the signed-in person put away",
    "accounts:reset_disclosures": "C: resets the signed-in person's own block states",
    # C — «Tagasiside» (docs/adr/0263): comments about the app itself, left on
    # any page by any signed-in persona. Not business content: nothing about a
    # Teema changes, a comment only names the page it was left on. Status and
    # edits are the author's own (or a verified administrator's / the
    # department head's), checked in app/feedback/access.py.
    "feedback:create": "C: a signed-in person's comment about the app (ADR 0263)",
    "feedback:set_status": "C: closes or reopens an app comment; author, head or admin",
    "feedback:edit": "C: the author's own open app comment",
    "feedback:delete": "C: the author's own open app comment",
    # C — «Praegu avatud ka: …» (docs/adr/0266): an open Teema page says so, in a
    # cache entry that expires by itself. Anybody who may open the Teema; no
    # business record and no `ChangeEvent` (tests/test_also_open.py).
    "matters:also_open": "C: the signed-in person's own open page",
    # C — a failing register's warning (docs/adr/0278, 28.12.2026): the signed-in person
    # has seen it on this Teema, and it is gone for them. Anybody who may open the Teema;
    # no business record and no `ChangeEvent`.
    "matters:register_note_seen": "C: the signed-in person's own seen mark on a warning",
    # C — «Minu vaated» (docs/adr/0222): the signed-in person's own named Teemad
    # views — a name and a canonical register query, never business content.
    # Saved for `request.user`; renamed and removed only as the sender's own
    # (another person's id is a 404). No business service, no `ChangeEvent`
    # (tests/test_saved_register_views.py).
    "matters:save_view": "C: the signed-in person's own named register view",
    "matters:rename_view": "C: renames the signed-in person's own register view",
    "matters:remove_view": "C: removes the signed-in person's own register view",
    # C — the landing page (docs/adr/0221): where `/` opens for the signed-in
    # person. A key from a fixed allowlist keyed on `request.user`, checked
    # against what that person may open; no parameter names anybody else.
    "accounts:save_landing_page": "C: the signed-in person's own landing page",
    # C — personal deadline notifications (docs/adr/0198): the recipient's own
    # read and hidden stamps, and their own notification preferences. Rows are
    # resolved by `recipient=request.user`, so another person's id is a 404;
    # no business service is called and no Matter changes. Gated like a
    # remembered block: a READER may keep their own presentation state
    # (tests/test_deadline_notifications.py).
    "notifications:read": "C: the recipient's own read stamp on a deadline notice",
    # The reader's own read and postponed state on a commencement prompt (ADR
    # 0188 amendment 2026-11-02): not an answer, the reminder stays open for
    # everybody else, no `ChangeEvent`.
    # Resolved within the reader's own inbox population, so a colleague's
    # prompt is a 404 (tests/test_commencement_reminders.py).
    "notifications:reminder_read": "C: the reader's own read state on a commencement prompt",
    "notifications:defer": "C: the reader's own postponement of a commencement prompt",
    # UI-01 (2026-11-06): the same personal stamps undone, «Uus asi» read and
    # unread from the bell's panel (the receipt `acknowledge_assignment_notice`
    # writes), and «Märgi kõik loetuks» over the reader's own populations up to
    # a boundary. All resolve by the session's user; none takes a person
    # parameter, calls a business service or writes a `ChangeEvent`
    # (tests/test_ui01_notification_state.py).
    "notifications:unread": "C: the recipient's own read stamp on a deadline notice, undone",
    "notifications:reminder_unread": "C: the reader's own commencement receipt, undone",
    "notifications:assignment_read": "C: the recipient's own «Uus asi» receipt",
    "notifications:assignment_unread": "C: the recipient's own «Uus asi» receipt, undone",
    "notifications:mark_all_read": "C: the reader's own read stamps, all at once up to a boundary",
    # «Lisa meeldetuletus» (owner, 2026-11-16): the signed-in person's own
    # reminder on a Teema they may see — set, read, unread, removed. Resolved by
    # ``recipient=request.user`` (another person's is a 404); no business
    # service, no `ChangeEvent` (tests/test_personal_reminders.py).
    "notifications:personal_create": "C: the signed-in person's own reminder on a visible Teema",
    "notifications:personal_read": "C: the recipient's own read stamp on their reminder",
    "notifications:personal_unread": "C: the recipient's own reminder read stamp, undone",
    "notifications:register_read": "C: the owner's own read stamp on a register notice",
    "notifications:register_unread": "C: the owner's own register notice read stamp, undone",
    # «Registri kontroll ebaõnnestus» (ADR 0278): an administrator's own stamp, resolved by
    # ``recipient=request.user`` and none for anybody else (tests/test_register_coverage.py).
    "notifications:register_alert_read": "C: the administrator's own stamp on a register alert",
    "notifications:register_alert_unread": "C: the administrator's own alert stamp, undone",
    # «Uued eelnõud registrites» (ADR 0218 §7): the same personal stamps on the
    # sweep's notice, resolved by ``recipient=request.user``.
    "notifications:candidates_read": "C: the recipient's own read stamp on a new-topics notice",
    "notifications:candidates_unread": "C: the recipient's own new-topics notice stamp, undone",
    "notifications:personal_change": "C: the recipient's own reminder, another day or note",
    "notifications:personal_remove": "C: removes the recipient's own reminder",
    "notifications:settings": "C: the signed-in person's own notification preferences",
    "notifications:reset_settings": "C: resets the signed-in person's own preferences",
    # D — authentication and session control. Not business content, and two of
    # them must work for somebody who has no role at all yet.
    "accounts:dev_login": "D: synthetic sign-in, development only",
    "accounts:sign_out": "D: ends a session",
    "accounts:shared_gate": "D: shared-gate password",
    "accounts:act_as": "D: persona selection; its own eligibility rules",
    # D — the MCP authorization server's two browser forms (docs/adr/0185). They
    # write only the colleague's own OAuth state — an authorization code, a
    # confirmed personal authenticator — never business content, and each is
    # gated by the gate, an operator's grant, the account's own e-mail address
    # and a current authenticator code or that account's one-time link — never
    # by a persona (tests/test_mcp_access_authorize.py,
    # tests/test_mcp_access_enrolment.py, tests/test_mcp_access_consent_identity.py).
    "mcp_access:authorize": "D: OAuth consent for an AI client; grant + personal code",
    "mcp_access:enrol": "D: confirms the person's own MCP authenticator",
    # B — since docs/adr/0234 the approval page saves the change it shows, through
    # the operation's canonical service. Stricter than business write:
    # `may_write` is `may_write_business_content` *and* an ACTIVE, write-enabled
    # grant of this persona's own, and the grant's personal code is asked on top
    # (tests/test_mcp_write_approval.py, tests/test_mcp_write_commit.py).
    "mcp_writes:approve": (
        "B: saves the person's own AI-prepared change; gate + own persona + may_write "
        "(business write + write-enabled grant) + personal code"
    ),
    # B — stricter than business write, and already stricter. DEPARTMENT_HEAD is
    # a subset of the business writers, so `may_review_work_victory` implies the
    # business-write rule and cannot be satisfied by a READER or ADMINISTRATOR.
    "intelligence:confirm_work_victory": "B: department head only",
    "intelligence:reject_work_victory": "B: department head only",
    # «Uued eelnõud» (ADR 0218 §4, §6): gated by `business_write_required` and
    # the page's own audience; a candidate is no Teema's record, and «Seo»
    # writes on a Teema only through `add_matter_procedural_link` on one the
    # person may see (tests/test_new_topics.py).
    "register_watch:candidate_decide": "A: gated; candidates belong to no Teema",
    "register_watch:candidate_audience": "B: department head only",
    # «Märgi kõik loetuks» (owner, 2026-11-22): «Märgi loetuks» for every document still
    # waiting on one Teema, each through `watch.dismiss` (tests/test_monitooring.py).
    "register_watch:dismiss_all": "A: gated; sibling of register_watch:decide",
    # «Lisa teemale» / «Märgi loetuks» on a Government agenda item tied to a Teema
    # (ADR 0219, amendment 2026-11-22): `Menetluse areng` through `+ Märge`'s use case.
    "register_watch:agenda_decide": "A: gated; sibling of register_watch:decide",
    # Monitooring → Riigikogu and the Teema's Riigikogu section (ADR 0224, 0225, 0228):
    # gated by `business_write_required`; a Teema is written only through
    # `add_important_date` (informational kinds) or a `WatchTarget` link on a Teema the
    # person may see, and a reminder is the person's own (tests/test_riigikogu_views.py).
    "register_watch:riigikogu_decide": "A: gated; sibling of register_watch:decide",
    "register_watch:riigikogu_link": "A: gated; links a bill to a visible Teema",
    "register_watch:riigikogu_unlink": "A: gated; ends a bill link on a visible Teema",
    "register_watch:riigikogu_victory": "A: gated; proposes a work-victory candidate",
    # The Teema's «AI» tab (ADR 0255, amendment 16.12.2026): «Kinnita» / «Jäta
    # kõrvale» on a switched-on helper's finding of a visible Teema, gated by
    # `business_write_required`; the Teema is written only through the helpers'
    # own accept services, as the person (tests/test_teema_ai_tab.py).
    "matters:matter_ai_decide": "A: gated; decides an AI finding of a visible Teema",
    # The same for a helper that brings its own section (ADR 0264): the helper's
    # registered function takes the decision (tests/test_ai_helper_outcomes_core.py).
    "matters:matter_ai_decide_key": "A: gated; decides an AI finding of a visible Teema",
    # E — migration and reconciliation tooling, governed by their own explicit
    # administrator/reviewer checks rather than by business authorship.
    "legacy_import:opinion_archive_link": "E: archive reconciliation, reviewer-gated",
    "legacy_import:review_decide": "E: historical review queue, administrator-gated",
    # A — covered by the matrix through a sibling route on the same view or the
    # same guard, and awkward to fire blind (they need a specific child object
    # or an upload bound to one).
    "matters:matter_edit": "A: gated; exercised by tests/test_matters.py",
    # A — gated by the same `business_write_required`, and it writes nothing:
    # it answers what `add_website_overview` would record for an address, so
    # there is no change for the matrix's probe to find
    # (tests/test_followup_ux_round.py).
    "matters:preview_website_overview": "A: gated; read-only preview of add_website_overview",
    # A — same guard and same view module as `matters:intake_stage`, which is
    # in the matrix above and is fired at by every forbidden actor. This one
    # cannot be fired blind: it needs a staging session and a file inside it
    # that belong to the caller, and with anything else it answers 404 to
    # *everybody* — which is the fail-closed behaviour, and is why an authorized
    # actor would fail the "not refused by the gate" half of the matrix. Its
    # cross-user refusal is proved directly, with a real session and a real
    # file, in tests/test_intake_staging.py.
    "matters:intake_remove": "A: gated; sibling of matters:intake_stage",
    "matters:update_engagement": "A: gated; sibling of matters:add_engagement_compact",
    "intelligence:edit_important_date": "A: gated; sibling of add_important_date",
    "intelligence:cancel_important_date": "A: gated; sibling of add_important_date",
    "intelligence:edit_effective_date": "A: gated; sibling of add_important_date",
    "intelligence:cancel_effective_date": "A: gated; sibling of add_important_date",
    "intelligence:edit_work_victory": "A: gated; sibling of add_important_date",
    "submissions:attach_evidence": "A: gated; needs a bound evidence version",
    "documents:add_version": "A: gated; needs an existing document",
    # F — a read that travels by POST. `Sarnased teemad` answers the half-filled
    # `Uus teema` form, and a GET put that form — the private `Märkmed` among it
    # — into the address and every log that records one (docs/adr/0108,
    # ENG-026). It writes nothing: `tests/test_similar_matters.py` counts every
    # statement it runs. Anybody who may read Matters may ask it, exactly as
    # before, and what it answers is scoped by `visible_to`.
    "related_materials:draft_suggestions": "F: a read sent by POST; writes nothing",
    # F — «Majanduspoliitika ülevaade» (docs/adr/0199 §3): the draft is the
    # posted form, so composing and downloading travel by POST to keep the
    # reader's explanations out of addresses and logs. Both write nothing
    # (`tests/test_report_builder_composer.py` compares `ChangeEvent` and every
    # `updated_at`) and 404 for anybody `may_read_business_content` refuses.
    "reporting:report_preview": "F: a read sent by POST; recomposes the posted draft",
    "reporting:report_export": "F: a read sent by POST; writes the DOCX, nothing stored",
    # F — the Teemad selection bar's «Laadi Excel» (UI cleanup item 16, KO
    # 16.12.2026): the ticked ids travel by POST because a long list does not
    # fit an address. The same table export as its GET, narrowed to those ids
    # and scoped by `visible_to`; it writes only its `EXPORT_GENERATED` audit
    # row, exactly as the GET does.
    "matters:export_table": "F: a read sent by POST; the ticked rows' table file",
    # D — personal sign-in and the signed-in person's own credentials
    # (docs/adr/0145). Not business content; every one of them 404s outside
    # `AUTH_MODE=local_password`, and the ones behind sign-in act only on
    # `request.user` (tests/test_local_auth_production_safety.py,
    # tests/test_local_auth_sign_in.py).
    "accounts:sign_in": "D: personal sign-in, local_password only",
    "accounts:sign_in_second_factor": "D: second factor of a pending sign-in",
    "accounts:activate": "D: one-time activation link; sets the holder's own password",
    "accounts:forgot_password": "D: reset request; same answer for every address",
    "accounts:reset_password": "D: one-time reset link; sets the holder's own password",
    "accounts:change_password": "D: the signed-in person's own password",
    "accounts:security_enrol": "D: the signed-in person's own authenticator",
    "accounts:security_recovery_codes": "D: the signed-in person's own recovery codes",
    "accounts:security_remove": "D: the signed-in person's own second factor",
    "accounts:reauthenticate": "D: re-proving the signed-in person's identity",
    # G — account administration (docs/adr/0145). Stricter than business write
    # and orthogonal to it: `may_administer_accounts` (local_password, a
    # second-factor session, `accounts.manage`) in front, and the actor's own
    # authority checked again by `app.accounts.administration`
    # (tests/test_local_auth_admin_views.py, tests/test_local_auth_lifecycle.py).
    "account_admin:create": "G: account administration, may_administer_accounts",
    "account_admin:detail": "G: account administration, may_administer_accounts",
    "account_admin:deactivate": "G: account administration, may_administer_accounts",
    "account_admin:change_email": "G: account administration, delegation only",
    # H — reference data (docs/adr/0187). Not business authorship: these write
    # the institution catalogue and the tag vocabulary, never a Teema, behind
    # `reference.manage` (`reference_actor`; 404 for everybody else) and the
    # services' own stale-page, duplicate and baseline refusals. Every one is
    # fired by every refused caller in tests/test_reference_data_views.py.
    "reference_data:organisation_create": "H: reference data, reference.manage",
    "reference_data:organisation_rename": "H: reference data, reference.manage",
    "reference_data:organisation_alias_add": "H: reference data, reference.manage",
    "reference_data:organisation_alias_remove": "H: reference data, reference.manage",
    "reference_data:tag_create": "H: reference data, reference.manage",
    "reference_data:tag_edit": "H: reference data, reference.manage",
    "reference_data:tag_alias_add": "H: reference data, reference.manage",
    "reference_data:tag_alias_remove": "H: reference data, reference.manage",
    "reference_data:tag_merge": "H: reference data, reference.manage",
    "reference_data:tag_status": "H: reference data, reference.manage",
    # D — the verified administrator session under the shared gate
    # (docs/adr/0186): the person's own password, code and authenticator, never
    # business content (tests/test_admin_session.py).
    "haldus:sign_in": "D: administrator step-up, the person's own password",
    "haldus:sign_in_code": "D: administrator step-up, the person's own code",
    "haldus:enrol": "D: administrator step-up, the person's own authenticator",
    "haldus:reauthenticate": "D: administrator step-up, fresh proof",
    "haldus:sign_out": "D: ends the administrator session",
    # I — the Lovable sync's report-only check (docs/adr/0192): records only its
    # own findings, never a Teema, behind `may_open_system` (404 for everybody
    # else; tests/test_lovable_sync.py).
    "haldus:lovable_check": "I: Lovable sync check, report-only, may_open_system",
    # I — Andmete sünkroonimine (LS-C): the same report-only check, and requests
    # the host runner executes; none writes a Teema from the web. Behind
    # `may_open_system` (404 for everybody else), CSRF, a fresh proof for the
    # sync, the decision and the import, and an audit row each
    # (tests/test_ls_c_data_sync.py).
    "haldus:data_sync_check": "I: Lovable sync check, report-only, may_open_system",
    # Tests of who may: tests/test_version_update_page.py (docs/adr/0275).
    "haldus:version_update": "I: records an update request for the host, may_open_accounts",
    "haldus:version_update_cancel": "I: calls that request off, may_open_accounts",
    # tests/test_version_publishing.py (docs/adr/0280).
    "haldus:version_publish": "I: records a publishing request for the host, may_open_accounts",
    "haldus:version_withdraw": "I: records its withdrawal for the host, may_open_accounts",
    "haldus:data_sync_now": "I: records a sync request for the host, may_open_system",
    "haldus:data_sync_resolve": "I: one pending field's decision via resolve_field, visible only",
    "haldus:data_sync_release_hold": (
        "I: TL-02 release of a held Lovable closure, may_open_system, verified "
        "administrator actor, fresh proof, digest-bound"
    ),
    "haldus:data_sync_names": (
        "I: pins a Lovable owner name to a person (LovableOwnerAlias), may_open_system, "
        "verified administrator actor, fresh proof, audited; writes no Teema"
    ),
    "haldus:data_sync_onenote_verify": "I: records a capture check for the host, may_open_system",
    "haldus:data_sync_onenote_import": "I: records a verified import for the host, may_open_system",
    "haldus:onenote_holds": (
        "I: one held OneNote item's audited decision, may_open_system, visible only"
    ),
    # I — AI abilised (docs/adr/0255): the helpers' switches and «Käivita kohe», behind
    # `may_open_system` and a verified administrator actor (404 for everybody else), each
    # switch change logged; neither writes a Teema (tests/test_ai_helpers_switches.py).
    "haldus:ai_helpers_save": "I: one AI helper's switch and scope, may_open_system, logged",
    "haldus:ai_helpers_run": "I: runs one switched-on helper now (≤5), may_open_system",
    # I — Tarkvara versioonid (docs/adr/0256): the assessment's one switch and a request
    # for a fresh assessment, which the host runs; behind `may_open_system` and a
    # verified administrator actor (404 for everybody else); neither writes a Teema
    # (tests/test_software_assessment.py).
    "haldus:software_assessment": "I: the software assessment's switch, may_open_system",
    "haldus:software_assessment_request": "I: records an assessment request for the host",
    # I — Viirusekontroll (docs/adr/0270): the background check's switch, and the decision on a
    # locked or unchecked file; both write their own tables and the access trail, neither a Teema
    # (tests/test_file_scan.py).
    "haldus:file_scan_switch": "I: the virus check's switch, may_open_system",
    # I — Eksport (docs/adr/0268 §10): a request for the host's job, and deleting its files;
    # neither writes a Teema (tests/test_haldus_export.py).
    "haldus:export": "I: records a request for a full export, may_open_accounts",
    "haldus:export_delete": "I: deletes a finished export's files, may_open_accounts",
    "haldus:file_scan_decide": "I: keeps or lifts the lock on a scanned file, may_open_system",
    "haldus:ai_helpers_survey_match_decide": (
        "I: confirms one AI survey match: fills a Kaasamine's «Küsimustiku link» through"
        "update_engagement, audited as the person, never over a set link; may_open_system"
    ),
    "haldus:ai_helpers_koda_said_decide": (
        "I: confirms or dismisses one AI «mida koda ütles» line on its own table;"
        "writes no Teema, may_open_system"
    ),
    "haldus:ai_helpers_valdkond_decide": (
        "I: confirms one AI Valdkond proposal through set_policy_areas/change_track, "
        "audited, may_open_system"
    ),
    # I — «Küsi andmetelt» (docs/adr/0260): a question and the answer card on the module's
    # own table; the tools it calls only read. 404 while the module is off or the person is
    # outside the audience set in Haldus (tests/test_stats_chat.py).
    "stats_chat:ask_post": "I: stores a question and its answer on its own table; reads only",
    "stats_chat:feedback": "I: the asker's useful/wrong mark on their own question",
    "stats_chat:admin_save": "I: who may ask and the limits, may_open_system, logged",
}


def _post_capable_routes() -> dict[str, str]:
    """Every application URL whose view can be reached with POST."""
    import inspect

    found: dict[str, str] = {}

    def walk(resolver, namespace=""):
        for pattern in resolver.url_patterns:
            if hasattr(pattern, "url_patterns"):
                walk(pattern, pattern.namespace or namespace)
                continue
            callback = pattern.callback
            module = getattr(inspect.unwrap(callback), "__module__", "")
            if not module.startswith("app."):
                continue
            try:
                source = inspect.getsource(inspect.unwrap(callback))
            except (OSError, TypeError):  # pragma: no cover - defensive
                continue
            if not re.search(r'"POST"|\brequest\.POST\b|\brequest\.FILES\b', source):
                continue
            if pattern.name:
                found[f"{namespace}:{pattern.name}" if namespace else pattern.name] = module
        return found

    return walk(get_resolver())


def test_every_mutating_route_is_classified():
    """No POST-capable application route may be unaccounted for.

    This is the assertion that makes the rest of the file a boundary rather than
    a list. A new mutating view is either in `WRITE_ROUTES` — and therefore
    fired at by every forbidden actor — or named in `CLASSIFIED_ELSEWHERE` with
    the reason it sits outside. There is no third option that passes.
    """
    covered = {route.name for route in WRITE_ROUTES} | set(CLASSIFIED_ELSEWHERE)

    unexplained = {
        name: module for name, module in _post_capable_routes().items() if name not in covered
    }

    assert not unexplained, (
        "these routes accept POST and are neither in the business-write matrix "
        f"nor classified out of it: {unexplained}"
    )


def test_the_classification_list_does_not_rot():
    """A name in the exemption list that no longer routes anywhere is a lie."""
    live = set(_post_capable_routes())

    stale = sorted(name for name in CLASSIFIED_ELSEWHERE if name not in live)

    assert not stale, f"classified routes that no longer exist: {stale}"
    # The same for the matrix: a retired door left in `WRITE_ROUTES` would be
    # "refused" by a 404 that has nothing to do with the write gate.
    gone = sorted({route.name for route in WRITE_ROUTES} - live)
    assert not gone, f"matrix routes that no longer exist: {gone}"


# ---------------------------------------------------------------------------
# The reader is still a reader
# ---------------------------------------------------------------------------


def test_a_reader_can_still_read_everything_they_could_before(client, world):
    """AUTH-002 must not be closed by locking the role out of the application.

    READER is a real role with a real job: read the register, open a file,
    search, look at the dashboard. If this PR had made those 404 too it would
    have "fixed" the finding by deleting the feature.
    """
    client.force_login(_reader())

    for name, kwargs in (
        ("matters:matter_list", {}),
        ("matters:department", {}),
        ("matters:matter_detail", {"pk": world["matter"].pk}),
        ("matters:matter_documents", {"pk": world["matter"].pk}),
        ("matters:matter_position", {"pk": world["matter"].pk}),
        ("search:search", {}),
        ("intelligence:important_dates", {}),
        ("reporting:overview", {}),
    ):
        # Followed: `matters:matter_position` is a compatibility redirect onto
        # Dokumendid since the per-Matter Arvamused page was retired, and what
        # this asserts is that a READER still arrives (docs/adr/0061).
        response = client.get(reverse(name, kwargs=kwargs), follow=True)
        assert response.status_code == 200, f"{name} refused a reader: {response.status_code}"


def test_an_administrator_keeps_its_technical_reach(client, world):
    """ADMINISTRATOR is narrowed on authorship, not on administration.

    The role exists to run the system. This change says only that running the
    system is not the same as writing the department's legal-policy record.
    """
    administrator = _administrator()
    client.force_login(administrator)

    assert client.get(reverse("matters:matter_list")).status_code == 200
    assert administrator.is_staff is True


# ---------------------------------------------------------------------------
# The stricter action keeps its stricter rule
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("actor_factory", "expected"),
    [
        (lambda: factories.DepartmentHeadFactory(), 302),
        (lambda: factories.UserFactory(), 403),
        (_administrator, 404),
        (_reader, 403),
    ],
    ids=["DEPARTMENT_HEAD", "SPECIALIST", "ADMINISTRATOR", "READER"],
)
def test_confirming_a_work_victory_stays_department_head_only(
    client, world, actor_factory, expected
):
    """Class B, unchanged.

    `may_review_work_victory` already refuses everybody outside the head role,
    and because DEPARTMENT_HEAD is a subset of the business writers it cannot be
    satisfied by an actor this PR would otherwise have had to stop. It keeps its
    403: a specialist who may write and may see the record is being told about a
    decision boundary inside their own work, which is a different message from
    "this route does not exist for you".

    Since docs/adr/0181 an administrator without a grant may not see the Matter
    at all, so for it the route does not exist: 404, not 403.
    """
    record = factories.WorkVictoryFactory(matter=world["matter"])
    client.force_login(actor_factory())

    response = client.post(
        reverse(
            "intelligence:confirm_work_victory",
            kwargs={"matter_id": world["matter"].pk, "pk": record.pk},
        )
    )

    assert response.status_code == expected
    record.refresh_from_db()
    if expected != 302:
        assert record.status != "CONFIRMED"


def test_a_specialist_may_still_do_ordinary_next_action_work(client, world):
    """The positive case for the family AUTH-002 was reproduced against."""
    client.force_login(world["author"])

    response = client.post(
        reverse("matters:set_action", kwargs={"pk": world["matter"].pk}),
        {
            # The world's Matter already has an open step, so this is `Muuda`
            # on it, naming the step as the real form does.
            "action_id": str(world["action"].pk),
            "text": "Koosta arvamus",
            "kind": ActionKind.DO,
            "target_date": (timezone.localdate() + timedelta(days=7)).strftime("%d.%m.%Y"),
        },
    )

    assert response.status_code == 200
    assert (
        world["matter"]
        .next_actions.filter(text="Koosta arvamus", status=ActionStatus.OPEN)
        .exists()
    )
