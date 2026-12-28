from django.urls import path
from django.views.generic import RedirectView

from app.matters import (
    action_views,
    department_views,
    engagement_views,
    export_views,
    external_position_views,
    handover_views,
    matter_create_views,
    matter_edit_views,
    my_dates_views,
    my_work_views,
    preview_views,
    rail_and_note_views,
    record_add_views,
    register_views,
    row_menu_views,
    saved_view_views,
    timeline_views,
    views,
    week_views,
)
from app.reporting import board_views

urlpatterns = [
    # The department page. One route where there were two: `/ulevaade/` and
    # `/osakonna-too/` answered the same question — «kus osakond seisab» — and
    # printed several of the same numbers twice (docs/adr/0049).
    path("osakond/", department_views.department, name="department"),
    # What changed in the department's work over a window — the head's, beside
    # Tehtud's outputs (docs/adr/0159).
    path(
        "osakond/muudatused/",
        department_views.department_changes,
        name="department_changes",
    ),
    # Both old addresses, permanently, with their query strings. Every bookmark,
    # every pasted link and every `?vaade=`, `?periood=` or custom date range
    # somebody saved still opens the page it described: `?vaade=valdkonniti` is
    # a scope of the new route, and the Tehtud period parameters are read there
    # unchanged. One hop each — they redirect to the canonical route rather than
    # to each other.
    path(
        "ulevaade/",
        RedirectView.as_view(pattern_name="matters:department", permanent=True, query_string=True),
        name="overview_legacy",
    ),
    path(
        "osakonna-too/",
        RedirectView.as_view(pattern_name="matters:department", permanent=True, query_string=True),
        name="department_work",
    ),
    path("minu-asjad/", my_work_views.my_work, name="my_work"),
    # The signed-in person's own figures (docs/adr/0223); self only, no person in the path.
    # «Minu statistika» is the person's board (docs/adr/0281 §17); a figure on it opens
    # its chart and records.
    path("minu-asjad/statistika/", board_views.show, name="my_board"),
    path("minu-asjad/statistika/arvud/", my_work_views.my_statistics, name="my_statistics"),
    # The address the page had until the v2 rebuild renamed the surface.
    # A permanent redirect rather than a second view: every bookmark, every
    # message somebody pasted and every historical link still lands on the
    # page, and the route name did not change, so nothing in the codebase had
    # to be rewritten to keep pointing at it (03-BACKEND §4).
    path(
        "minu-too/",
        RedirectView.as_view(pattern_name="matters:my_work", permanent=True, query_string=True),
        name="my_work_legacy",
    ),
    # The signed-in person's own dates; self only, no person in the path.
    # The rows behind one figure of «Selle nädala ülevaade» (r97): a preset held
    # in the query string, never saved.
    path("minu-asjad/nadal/", week_views.my_week_records, name="my_week_records"),
    path("minu-asjad/tahtajad/", my_dates_views.my_deadlines, name="my_deadlines"),
    path("minu-asjad/joustumised/", my_dates_views.my_effective_dates, name="my_effective_dates"),
    # One person's desk. Keyed on the id and never on a display name: a name
    # changes and is not unique, and a URL that carried one would break the day
    # somebody married (03-BACKEND §4).
    path("inimesed/<uuid:pk>/asjad/", my_work_views.person_work, name="person_work"),
    # The scratchpad's autosave. `request.user` only — there is deliberately no
    # subject in this path (03-BACKEND §2).
    path("minu-asjad/markmed/", my_work_views.save_scratchpad, name="save_scratchpad"),
    # Opening a newly assigned Teema *from* «Uus asi». Keyed on the notice and
    # never on the Matter, because the notice is the thing being acknowledged
    # and it is the recipient's own: the view looks it up by
    # `(id, recipient=request.user)`, so there is no id in this path that would
    # let one person clear another's queue. A POST, so an ordinary GET of the
    # Matter — by any route, in any workflow — cannot mark it read
    # (docs/adr/0051).
    path(
        "minu-asjad/uus/<uuid:notice_id>/ava/",
        my_work_views.open_assignment_notice,
        name="open_assignment_notice",
    ),
    path("saabunud/", my_work_views.inbox, name="inbox"),
    path("saabunud/lisa/", my_work_views.intake, name="intake"),
    path("teemad/", register_views.matter_list, name="matter_list"),
    # «Minu vaated» (docs/adr/0222): a person's own named Teemad views. Three
    # POSTs about the sender's own rows only; each redirects back into Teemad.
    path("teemad/vaated/", saved_view_views.save_view, name="save_view"),
    path("teemad/vaated/<uuid:pk>/nimi/", saved_view_views.rename_view, name="rename_view"),
    path("teemad/vaated/<uuid:pk>/eemalda/", saved_view_views.remove_view, name="remove_view"),
    # The register as Excel (owner's brief of 2026-11-02): the table as shown,
    # and every supported field. Reads; app/matters/export_views.py.
    # «Anna üle»: hand the register's current Teemad to one colleague (owner, 2026-12-14).
    path("teemad/anna-ule/", handover_views.bulk_handover, name="bulk_handover"),
    path("teemad/vaata-ule/", handover_views.bulk_review, name="bulk_review"),
    path("teemad/eksport/tabel.xlsx", export_views.export_table, name="export_table"),
    path("teemad/eksport/koik.xlsx", export_views.export_full, name="export_full"),
    path("teemad/uus/", matter_create_views.matter_create, name="matter_create"),
    # Reading the files a Teema is being created from, before it exists.
    #
    # Under `teemad/uus/` because that is the only surface they belong to and
    # the only one that may reach them. Each is behind `business_write_required`
    # and scoped to the session's owner, so a staged file is unreachable by
    # anybody but the person who chose it (app/matters/intake_staging.py,
    # docs/adr/0064).
    path("teemad/uus/failid/", matter_create_views.intake_stage, name="intake_stage"),
    path("teemad/uus/failid/olek/", matter_create_views.intake_status, name="intake_status"),
    path("teemad/uus/failid/eemalda/", matter_create_views.intake_remove, name="intake_remove"),
    # The searchable institution control on Tapsem otsing. A fragment route
    # because it swaps one field; the register itself deliberately does not
    # have one (app/matters/register_views.py, `_wants_fragment`).
    path("teemad/asutused/", register_views.organisation_choices, name="organisation_choices"),
    # Assigning an owner from a register row. Its own route because it returns
    # the reader to the list rather than to a Matter page: the whole point of
    # the control is that triaging four unassigned files does not cost four
    # round trips through four Matters (design handoff 2d).
    path("teemad/<uuid:pk>/vastutaja/", register_views.assign_owner, name="assign_owner"),
    path("teemad/<uuid:pk>/", views.matter_detail, name="matter_detail"),
    # «Eelvaade» (UX-006): the read-only fragment the register's preview drawer
    # loads beside the list, so the list's address, filters, page and scroll
    # stay where they were (app/matters/preview.py).
    path("teemad/<uuid:pk>/eelvaade/", preview_views.matter_preview, name="matter_preview"),
    # `Arvamused` on one Matter. No longer a tab — the Matter has exactly two —
    # but still a destination, reached from the position block and the sent-
    # opinion strip on the main view. It is where a formal Submission is
    # drafted, given its exact evidence, sent and withdrawn: acts that carry
    # recipients, a channel and a reference, and that are not the routine
    # capture the composer exists for (Teema redesign §3, §17, §20).
    path("teemad/<uuid:pk>/seisukoht/", views.matter_position, name="matter_position"),
    path("teemad/<uuid:pk>/dokumendid/", views.matter_documents, name="matter_documents"),
    # «Registritest» (owner, 2026-11-21): the register watch on one Teema.
    path("teemad/<uuid:pk>/registrid/", views.matter_registers, name="matter_registers"),
    path("teemad/<uuid:pk>/registri-teade/", views.register_note_seen, name="register_note_seen"),
    # «AI» (owner, 16.12.2026): the switched-on AI helpers' findings on one Teema.
    path("teemad/<uuid:pk>/ai/", views.matter_ai, name="matter_ai"),
    path(
        "teemad/<uuid:pk>/ai/<str:helper>/otsus/",
        views.matter_ai_decide_key,
        name="matter_ai_decide_key",
    ),
    path(
        "teemad/<uuid:pk>/ai/<str:helper>/<uuid:finding>/",
        views.matter_ai_decide,
        name="matter_ai_decide",
    ),
    # `Muuda teemat`. A full page rather than a fragment: it edits the whole
    # record in one transaction, so a partial swap would be describing something
    # the save does not do (app/matters/matter_edit_views.py, `matter_edit`).
    path("teemad/<uuid:pk>/muuda/", matter_edit_views.matter_edit, name="matter_edit"),
    # The same edit page with what the documents say beside it. Its own route
    # and GET-only: it computes and shows, and the form on it posts to
    # `matter_edit` like the plain one, so there is one write path
    # (app/matters/intake_suggestions, docs/adr/0060).
    path(
        "teemad/<uuid:pk>/muuda/dokumendist/",
        matter_edit_views.matter_edit_assisted,
        name="matter_edit_assisted",
    ),
    # `Kustuta teema`. Its own route, GET to ask and POST to act — a deletion
    # that a link could perform would be one a crawler, a prefetch or a pasted
    # address could perform, and this is the one operation in the product that
    # cannot be undone. The GET writes nothing; the POST goes through
    # `app.matters.deletion`, which refuses in full or removes in full
    # (docs/adr/0096 §4.3).
    #
    # Under the Matter rather than behind a `haldus/` prefix: it is an ordinary
    # operation a lawyer performs on their own file, reached from
    # `TEEMA TOIMINGUD` on the Teema page.
    path("teemad/<uuid:pk>/kustuta/", matter_edit_views.matter_delete, name="matter_delete"),
    # Why a Teema cannot be deleted, loaded when «Muuda teemat»'s danger zone is
    # opened, so the edit page does not walk the deletion plan (PERF-08).
    path(
        "teemad/<uuid:pk>/kustutamise-pohjused/",
        matter_edit_views.matter_deletion_reasons,
        name="matter_deletion_reasons",
    ),
    # -- the Teema workspace ------------------------------------------------
    #
    # One route per write intention. The single `sissekanne/` endpoint below is
    # what these replace on the page: it accepted a note, a next step, a
    # deadline, a commencement, a win, a consultation and a closure in one POST,
    # so what a save *meant* depended on which boxes happened to carry a value.
    # Seven addresses say seven things (docs/adr/0075 §2).
    #
    # `praegune/` is the one the page is built around: saving the result of the
    # current task is what completes it, and there is no second endpoint that
    # completes one without a result.
    path(
        "teemad/<uuid:pk>/praegune/",
        action_views.complete_current_action,
        name="complete_current_action",
    ),
    # `Soovitatud järgmisena` (docs/adr/0141): start the suggestion, or dismiss
    # it. The only two acts left on the background sequence; a step's id only
    # ever beside its Matter's.
    path(
        "teemad/<uuid:pk>/soovitus/<uuid:step_id>/alusta/",
        record_add_views.start_plan_step,
        name="start_plan_step",
    ),
    path(
        "teemad/<uuid:pk>/soovitus/<uuid:step_id>/eemalda/",
        record_add_views.dismiss_plan_step,
        name="dismiss_plan_step",
    ),
    path(
        "teemad/<uuid:pk>/lisa/kaasamine/",
        record_add_views.add_engagement_compact,
        name="add_engagement_compact",
    ),
    # `+ Kaasamine · Lisa tagasiside` — what came back from an open round, as
    # the canonical received-feedback record tied to it (docs/adr/0142).
    path(
        "teemad/<uuid:pk>/lisa/kaasamise-tagasiside/",
        record_add_views.add_engagement_reply,
        name="add_engagement_reply",
    ),
    path(
        "teemad/<uuid:pk>/lisa/tahtaeg/",
        record_add_views.add_important_date,
        name="add_important_date",
    ),
    path(
        "teemad/<uuid:pk>/lisa/joustumine/",
        record_add_views.add_effective_date,
        name="add_effective_date",
    ),
    path(
        "teemad/<uuid:pk>/lisa/toovoit/", record_add_views.add_work_victory, name="add_work_victory"
    ),
    # `+ Lisa · Muu` (docs/adr/0097, amendment of 2026-10-15).
    path("teemad/<uuid:pk>/lisa/muu/", record_add_views.add_other, name="add_other"),
    # `+ Koja arvamus / kohtumine · Kohtumine / arutelu` (docs/adr/0097,
    # amendment of 2026-10-17).
    path("teemad/<uuid:pk>/lisa/kohtumine/", record_add_views.add_meeting, name="add_meeting"),
    # `+ Ülevaade / uudis`, and the three things that happen to one afterwards.
    #
    # **The paths keep their `koduleht` spelling**, and deliberately. docs/adr/
    # 0085 renamed what a lawyer reads; these are HTMX endpoints that no reader
    # sees, every reference to them goes through `reverse()`, and renaming a
    # route is how a bookmark, a test and a template stop agreeing about one
    # name for no gain to anybody (docs/adr/0085 §5).
    #
    # `lisa/koduleht/` is the launcher's eighth operation and records either the
    # intention or, when both boxes are filled, a page that is already up. The
    # other three are addressed *under the record*, because
    # the thing being published, dropped or corrected is that record and the
    # route says so — the Matter stays in the path so the view can prove the two
    # belong together before it reads either (`edit_entry`, which is addressed
    # the same way and for the same reason).
    #
    # `link/` is deliberately not under `lisa/`: it is a correction to an address
    # already on the file, it takes no closed-Matter lock, and a route that
    # spelled it as an addition would be the one place somebody later moved the
    # guard to (docs/adr/0081 §5).
    path(
        "teemad/<uuid:pk>/lisa/koduleht/",
        record_add_views.add_website_overview,
        name="add_website_overview",
    ),
    # What the pasted address is, before the save: its kind and its koda.ee
    # title (docs/adr/0142, amendment of 2026-10-07). Writes nothing.
    path(
        "teemad/<uuid:pk>/lisa/koduleht/eelvaade/",
        record_add_views.preview_website_overview,
        name="preview_website_overview",
    ),
    # `+ Lisa → Arvamuse tähtaeg`: a new request for an opinion, on a Matter
    # whose earlier request is answered or that never had one.
    path(
        "teemad/<uuid:pk>/lisa/arvamuse-tahtaeg/",
        record_add_views.add_response_deadline,
        name="add_response_deadline",
    ),
    path(
        "teemad/<uuid:pk>/kodulehe-ulevaade/<uuid:overview_id>/avalda/",
        record_add_views.publish_website_overview_view,
        name="publish_website_overview",
    ),
    path(
        "teemad/<uuid:pk>/kodulehe-ulevaade/<uuid:overview_id>/tuhista/",
        record_add_views.cancel_website_overview_view,
        name="cancel_website_overview",
    ),
    path(
        "teemad/<uuid:pk>/kodulehe-ulevaade/<uuid:overview_id>/link/",
        record_add_views.correct_website_overview_view,
        name="correct_website_overview",
    ),
    # `+ Väline seisukoht`, and the correction to one. Under `lisa/` because it
    # is new business content on the Matter, and the correction under the record
    # because the thing being corrected is that record — the same pair, spelled
    # the same way and for the same reasons, as `kaasamine/` below
    # (app/matters/external_position_views.py, `update_external_position_view`).
    #
    # Removal is the shared `kirje/<liik>/<id>/eemalda/` route above rather than
    # one per record type. This said there was deliberately no delete route at
    # all — that a mistaken position is corrected, because what the file
    # recorded and who recorded it is part of the file (docs/adr/0084 §8) —
    # which is right about a position somebody really held and wrong about one
    # attributed to a body that never stated it (OWNER-04, docs/adr/0102).
    # `teemad/<pk>/lisa/valine-seisukoht/` (`add_external_position`) and
    # `teemad/<pk>/lisa/tagasiside/` (`add_received_feedback`) are retired: every
    # position is recorded through `+ Kaasamine · Lisa tagasiside`
    # (`add_engagement_reply`), which states its provenance explicitly
    # (docs/adr/0091 amendment of 2026-10-15). A stale tab's POST is a 404.
    # `+ Lisa fail` on a recorded `Väline seisukoht` — another paper supporting
    # a position the file already holds. The pair `Menetluse areng` has had
    # since docs/adr/0091 §5.4; a position had only the capture, so a position
    # paper that arrived a week later had nowhere to go (QA-021).
    path(
        "teemad/<uuid:pk>/valine-seisukoht/<uuid:position_id>/lisa-fail/",
        external_position_views.add_external_position_evidence_view,
        name="add_external_position_evidence",
    ),
    path(
        "teemad/<uuid:pk>/valine-seisukoht/<uuid:position_id>/muuda/",
        external_position_views.update_external_position_view,
        name="update_external_position",
    ),
    # `+ Koja arvamus` — the Chamber's own opinion, recorded where the work is.
    # It writes a `Submission` through the service `Dokumendid` already posts to;
    # this is a second door, not a second record (docs/adr/0091 §6).
    path(
        "teemad/<uuid:pk>/lisa/koja-arvamus/",
        external_position_views.add_koda_opinion,
        name="add_koda_opinion",
    ),
    # There is deliberately **no `lisa/menetluse-areng/` route**. `+ Menetluse
    # areng` is retired as a user-facing concept and its ordinary function was
    # `+ Märge` (`add_note`, itself gone since INV-04) — so the second address that
    # created the same record is gone rather than left reachable behind no
    # button. A withdrawn control whose endpoint still answers is a withdrawn
    # control in the templates only (docs/adr/0096 §7).
    #
    # `MatterProceduralDevelopment` itself is untouched: the two routes below
    # still correct one and still attach evidence to one, and every stored row
    # reads exactly as it did.
    # `Muuda` on a filed `Menetluse areng`, under the record rather than under
    # the Teema, and spelled the way `update_external_position` and
    # `update_engagement` are — one address for the form and the save, GET
    # opening the box in the chronology row and POST writing it. There is no
    # state between them, so a second route would only be a second place for the
    # authorization to be written out (app/matters/rail_and_note_views.py,
    # `update_development_view`).
    #
    # The Matter stays in the path even though the development's own id is
    # unique, so the view can prove the child belongs to it before it reads
    # either — and so the correction is spelled as what it is: a change to a
    # record on this file.
    #
    # Deliberately **not** under `lisa/`: it is a correction to something already
    # on the file, and a route that spelled it as an addition would be the one
    # place somebody later moved the closed-Matter guard to (docs/adr/0089 §6).
    #
    # Removal has a route of its own, below, shared by every removable family
    # rather than added per record type. It used to say here that there was
    # deliberately no delete route at all — that a mistaken development is
    # corrected, because what the file recorded and who recorded it is part of
    # the file (docs/adr/0084 §8). That is right about a record of something
    # that *happened* and wrong about a row filed on the wrong Teema, which is
    # not history at all: correcting it leaves a sentence nobody wrote, dated a
    # day nobody chose (OWNER-04, docs/adr/0102).
    path(
        "teemad/<uuid:pk>/menetluse-areng/<uuid:development_id>/muuda/",
        rail_and_note_views.update_development_view,
        name="update_development",
    ),
    # `Muuda` on a recorded `Koja arvamus`, from its own chronology row.
    #
    # `Arvamus välja` was the one row on `Teema käik` with no correction route
    # at all, on the record where a wrong date or recipient matters most
    # (QA-023). Under `matters/` rather than `submissions/` because the surface
    # it serves is the Teema page's chronology, and it answers with that row —
    # the send workflow's own routes still land on `Dokumendid`.
    #
    # It takes **no** open-Matter lock, which is the existing contract:
    # `withdraw_submission` corrects a recorded send on a closed file, and
    # correcting what the file wrote down about a letter is not new business
    # content (docs/adr/0075 §12, docs/adr/0093 §3).
    path(
        "teemad/<uuid:pk>/koja-arvamus/<uuid:submission_id>/muuda/",
        external_position_views.update_sent_opinion_view,
        name="update_sent_opinion",
    ),
    # `Kustuta` on a user-created block of `Teema käik`.
    #
    # **One route for eight families**, keyed by the Estonian word the row
    # already uses — `marge`, `kaasamine`, `seisukoht`, `ulevaade`, `tahtaeg`,
    # `joustumine`, `toovoit`, `sissekanne`. The act is one act and the table
    # that differs is `app/matters/removal.py`'s, not this file's; eight nearly
    # identical routes would be eight places to forget the authorization.
    #
    # **POST only.** The confirmation is a disclosure in the row itself, so
    # there is nothing for a GET to render, and an address that removed a
    # record on GET would be one a prefetcher could fire.
    #
    # The Matter stays in the path for the reason the correction routes give:
    # the view proves the child belongs to it before it reads either.
    path(
        "teemad/<uuid:pk>/kirje/<str:kind>/<uuid:record_id>/eemalda/",
        rail_and_note_views.remove_record_view,
        name="remove_record",
    ),
    # `Muuda kulgu` — which phases this file's rail shows, and when each is
    # expected. One route, GET to open the panel and POST to save it, like every
    # other in-place correction on this page.
    #
    # Under the Teema rather than under a record, because what it edits is the
    # Matter's own rail: there is no child row to name until somebody has said
    # something, and the ordinary answer stores none at all
    # (`app/matters/models.py` `MatterTimelineStep`).
    path(
        "teemad/<uuid:pk>/menetluse-kulg/muuda/",
        rail_and_note_views.timeline_steps_view,
        name="timeline_steps",
    ),
    # A click on one rail step: when is it expected? The phase key, or
    # `samm:<id>` for an added step (`set_rail_step_date`).
    path(
        "teemad/<uuid:pk>/menetluse-kulg/kuupaev/<str:key>/",
        rail_and_note_views.rail_step_date_view,
        name="rail_step_date",
    ),
    # `+ Lisa fail` on a filed `Menetluse areng`: another paper supporting a step
    # the file already records, arriving after the step was written up. The route
    # keeps the domain's own word — the immutable store really does hold
    # evidence — while the control a lawyer presses says what they are doing,
    # which is attaching a file.
    #
    # **`lisa-` in the final segment, and not under the Teema's own `lisa/`.** It
    # is new business content, which is what `lisa/` says everywhere else on this
    # module — but it is new content on *this child record* rather than on the
    # Matter at large, so it is addressed the way the correction above is, with
    # the Matter in the path so the view can prove the development belongs to it
    # before it reads either. The word that differs between the two addresses is
    # the whole difference between the acts (app/matters/rail_and_note_views.py,
    # `add_development_evidence_view`).
    #
    # One address for the form and the save, like every other pair on this
    # module: there is no state between a GET that opens a picker and the POST
    # that sends it, so a second route would only be a second place for the
    # authorization to be written out.
    #
    # There is deliberately **no remove route**, on an open Matter or a closed
    # one. Evidence is additive and immutable: a file attached to the wrong step
    # is answered by attaching it to the right one, because what the file
    # recorded and who recorded it is part of the file (docs/adr/0084 §8).
    path(
        "teemad/<uuid:pk>/menetluse-areng/<uuid:development_id>/lisa-toend/",
        rail_and_note_views.add_development_evidence_view,
        name="add_development_evidence",
    ),
    # `+ Menetluse link`, and the correction to one. The same pair, spelled the
    # same way and for the same reasons, as the two directly above: the addition
    # is under `lisa/` because it is new business content on the Matter, and the
    # correction is under the record because the thing being corrected is that
    # record.
    #
    # The correction route is deliberately **not** under `lisa/`: it is a
    # correction to an address already on the file, it takes no closed-Matter
    # lock, and a route that spelled it as an addition would be the one place
    # somebody later moved the guard to (docs/adr/0081 §5, docs/adr/0089 §6).
    #
    # There is deliberately **no delete route**, on an open Matter or a closed
    # one: a mistaken link is corrected, because what the file recorded and who
    # recorded it is part of the file (docs/adr/0084 §8).
    # And no `lisa/menetluse-link/` route either. `Menetluse link` is a fact
    # about the Matter rather than something that happened to it, so it is
    # asked on `Uus teema` and corrected on `Muuda teemat` — both of which save
    # through those pages' own transactions — and the launcher chip that
    # created one is gone (docs/adr/0096 §6).
    path(
        "teemad/<uuid:pk>/menetluse-link/<uuid:link_id>/paranda/",
        external_position_views.correct_procedural_link_view,
        name="correct_procedural_link",
    ),
    # `Lõpeta teema` — retired by docs/adr/0131 §11 and restored at the same
    # address by its amendment of 2026-10-25: Koda can finish a file whatever
    # its `Hetkeseis`, through `close_matter` and nothing beside it.
    path(
        "teemad/<uuid:pk>/lisa/lopeta/",
        record_add_views.close_from_workspace,
        name="close_from_workspace",
    ),
    # `+ Järgmine tegevus` and `Muuda` both post here — one endpoint, because
    # setting a step and replacing one are the same canonical act and
    # `set_next_action_for_new_work` already supersedes whatever it replaces.
    # The route predates this round and is unchanged (brief §15).
    # HTMX surfaces
    #
    # No `sissekanne/` of its own. The superseded composer posted there; it was
    # retired with ENG-050A2 (docs/adr/0075 §11, amended), and only the
    # correction route below still lives under the entry.
    # `Muuda` on a filed Sissekanne. Under the entry rather than under the
    # Teema, because the thing being corrected is the entry and the route says
    # so; the Matter is still in the path so the view can prove the two belong
    # together before it reads either.
    #
    # One address for the form and the save. GET opens the box in the row, POST
    # writes it — there is no state between them, so a second route would only
    # be a second place for the authorization to be written out
    # (app/matters/timeline_views.py, `edit_entry_view`).
    path(
        "teemad/<uuid:pk>/sissekanne/<uuid:entry_id>/muuda/",
        timeline_views.edit_entry_view,
        name="edit_entry",
    ),
    path("teemad/<uuid:pk>/jargmiseks/", action_views.set_action, name="set_action"),
    # Planned future actions beside the current one (docs/adr/0143).
    path(
        "teemad/<uuid:pk>/planeeritud/",
        action_views.add_planned_action_view,
        name="add_planned_action",
    ),
    path(
        "teemad/<uuid:pk>/planeeritud/<uuid:action_id>/muuda/",
        action_views.change_planned_action_view,
        name="change_planned_action",
    ),
    # «Nihuta kuupäeva» — one internal task's day by a day, a week or a month,
    # current or planned, from Minu asjad and its calendar (docs/adr/0143,
    # amendment of 2026-10-26).
    path(
        "teemad/<uuid:pk>/tegevus/<uuid:action_id>/nihuta/",
        action_views.shift_action_date_view,
        name="shift_action_date",
    ),
    # The row menu's two forms, fetched the first time a Minu asjad row's `⋯`
    # opens instead of inlined in every row (PERF-04 / UX-16,
    # app/matters/row_menu_views.py). Reads only; the saves are the routes
    # above and `notifications:personal_create`.
    path(
        "teemad/<uuid:pk>/tegevus/<uuid:action_id>/nihuta/vorm/",
        row_menu_views.shift_form,
        name="shift_action_date_form",
    ),
    path(
        "teemad/<uuid:pk>/meeldetuletus/vorm/",
        row_menu_views.remind_form,
        name="row_remind_form",
    ),
    path(
        "teemad/<uuid:pk>/planeeritud/<uuid:action_id>/tehtud/",
        action_views.complete_planned_action_view,
        name="complete_planned_action",
    ),
    path(
        "teemad/<uuid:pk>/planeeritud/<uuid:action_id>/eemalda/",
        action_views.cancel_planned_action_view,
        name="cancel_planned_action",
    ),
    # `Arvamuse järelkontroll` — what a check found, and its day (docs/adr/0146).
    path(
        "teemad/<uuid:pk>/jarelkontroll/<uuid:action_id>/tehtud/",
        action_views.check_follow_up_view,
        name="check_follow_up",
    ),
    path(
        "teemad/<uuid:pk>/jarelkontroll/<uuid:action_id>/kuupaev/",
        action_views.reschedule_follow_up_view,
        name="reschedule_follow_up",
    ),
    # «Planeeri järelkontroll» — a check a closure ended, planned again on a
    # reopened Teema by a person (owner decision D9, docs/adr/0146 §8).
    path(
        "teemad/<uuid:pk>/jarelkontroll/uuesti/<uuid:follow_up_id>/",
        action_views.restart_follow_up_view,
        name="restart_follow_up",
    ),
    # `Muuda` on a filed Kaasamine, under the record rather than under the
    # Teema, and spelled the way `edit_entry` is — one address for the form and
    # the save, GET opening the box in the chronology row and POST writing it.
    # There is no state between them, so a second route would only be a second
    # place for the authorization to be written out
    # (app/matters/engagement_views.py, `update_engagement_view`).
    path(
        "teemad/<uuid:pk>/kaasamine/<uuid:engagement_id>/muuda/",
        engagement_views.update_engagement_view,
        name="update_engagement",
    ),
    # `Lõpeta kaasamine` on a round that is still waiting for answers. Its own
    # address rather than a flag on the correction route, because the two are
    # different acts on the same record: one rewrites what the round *was* and
    # this one decides it is over. POST only — there is no state to GET, since
    # the form is rendered inside the chronology row the answer swaps
    # (app/matters/engagement_views.py, `complete_engagement_feedback_view`).
    #
    # `Ootan tagasisidet` — the act that starts a round waiting, which
    # `+ Kaasamine` deliberately no longer asks about. Under the record rather
    # than under `lisa/`, because it changes a round that already exists
    # (docs/adr/0091 §2).
    path(
        "teemad/<uuid:pk>/kaasamine/<uuid:engagement_id>/ootus/",
        engagement_views.open_engagement_wait_view,
        name="open_engagement_wait",
    ),
    path(
        "teemad/<uuid:pk>/kaasamine/<uuid:engagement_id>/lopeta/",
        engagement_views.complete_engagement_feedback_view,
        name="complete_engagement_feedback",
    ),
    path(
        "teemad/<uuid:pk>/jargmiseks/<uuid:action_id>/vaadatud/",
        action_views.review_action,
        name="review_action",
    ),
    path("teemad/<uuid:pk>/vali/<str:field>/", matter_edit_views.update_field, name="update_field"),
    path(
        "teemad/<uuid:pk>/kaasamine/<uuid:engagement_id>/lisa-fail/",
        engagement_views.add_engagement_evidence_view,
        name="add_engagement_evidence",
    ),
    path(
        "teemad/<uuid:pk>/arvamuse-tahtaeg/",
        matter_edit_views.response_deadline_view,
        name="response_deadline",
    ),
    path(
        "teemad/<uuid:pk>/luhikokkuvote/", matter_edit_views.update_summary, name="update_summary"
    ),
    path("teemad/<uuid:pk>/markmed/", matter_edit_views.save_note, name="save_note"),
    path(
        "teemad/<uuid:pk>/dokumendid/toodokument/",
        matter_edit_views.add_working_document,
        name="add_working_document",
    ),
    path("teemad/<uuid:pk>/ajalugu/", timeline_views.timeline_page, name="timeline_page"),
    # `Kõik muudatused` — the technical change log behind `Teema käik`. Its own
    # page rather than a third tab: the Matter has two tabs deliberately, and an
    # audit log is looked up rather than navigated between (docs/adr/0092 §11,
    # matters/partials/tabs.html).
    path("teemad/<uuid:pk>/muudatused/", timeline_views.matter_changes, name="matter_changes"),
    # Full-page posts. `seisukoht/salvesta/` (`update_position`) is gone: no
    # page had posted to it since docs/adr/0061, and owner decision D9
    # (2026-10-17) retired it (tests/test_retired_write_doors.py).
    path("teemad/<uuid:pk>/taasava/", matter_edit_views.reopen, name="reopen"),
    # «Praegu avatud ka: …» (docs/adr/0266); app/accounts/middleware.py matches
    # this address to keep it out of the idle clocks.
    path("teemad/<uuid:pk>/kohal/", timeline_views.also_open, name="also_open"),
    path(
        "teemad/<uuid:pk>/ootel-sulgemine/",
        matter_edit_views.closure_hold_release,
        name="closure_hold_release",
    ),
]
