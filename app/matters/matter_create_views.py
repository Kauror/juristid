"""Creating a Teema: «Uus teema», and reading its files while the form is
still open.

Out of `app/matters/views.py`, which was split by page. Shared helpers come
from `app/matters/view_support.py`, never from `views.py`. The routes in
`urls.py` name this file; `views.py` does not carry these names any more.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.text import Truncator
from django.views.decorators.http import require_http_methods

from app.core.decorators import business_write_required
from app.core.errors import DomainError
from app.documents import pending as pending_uploads
from app.documents.enums import ExtractionState
from app.documents.file_door import UnpackingBudget
from app.documents.pending import human_size
from app.documents.uploads import check_upload_batch
from app.matters import duplicate_intake, intake_staging
from app.matters.enums import MatterDataClass
from app.matters.initiative import names_koda_proposal
from app.matters.intake import (
    MAX_INTAKE_FILES,
    TOO_MANY_INTAKE_FILES,
    CreateFormAlreadySubmitted,
    create_from_form,
)
from app.matters.intake_suggestions import (
    CurrentValues,
    analyse_intake,
    create_form_suggestions_offered,
    prefill_controls,
    prefill_initial,
)
from app.matters.matter_create_forms import MatterCreateForm
from app.matters.models import Matter
from app.matters.view_support import _answer_repeated_create
from app.related_materials.views import LINK_ON_CREATE_CHOSEN_FIELD, LINK_ON_CREATE_FIELD
from app.workflow.stage_guidance import stage_guidance_payload

# ---------------------------------------------------------------------------
# Creating a Teema
# ---------------------------------------------------------------------------


#: `TWO_FIRST_STEPS_REFUSAL` stood here, and is retired with the question that
#: needed it.
#:
#: `Uus teema` used to offer two ways to give a Matter its first step — a
#: free-text `Järgmiseks` panel and a `Koostan arvamuse` date — and a Matter has
#: one open `NextAction`, so only one of the two could become it. Dropping either
#: silently would have left somebody who answered both with one of their two
#: facts missing and nothing said about it, so the save was refused and named the
#: choice (docs/adr/0091 §1.3).
#:
#: `Järgmiseks` is off the creation page altogether and `Arvamuse tähtaeg` is the
#: one date it asks, so there is no second answer left to collide with and
#: nothing for the sentence to say (docs/adr/0094 §5, §6). The rule underneath is
#: untouched and still enforced where it always was, in the database:
#: `workflow_one_open_action_per_matter`.


def _may_create_test_data(request: HttpRequest) -> bool:
    """Whether `Uus teema` offers «Testandmed» (owner's decision of 2026-11-30, docs/adr/0241).

    The owner works through the shared gate's personas, so the choice is the
    department head's (`department.view_management`, the persona the owner uses for
    the department's own work) and a verified administrator's. Never a
    specialist's or a reader's: ADR 0067 took the box off the lawyers' daily
    page because there it could only be ticked by mistake, and that stands.
    Which records may be TEST is unchanged (`validate_test_classification`:
    natively created only).
    """
    from app.accounts import admin_session
    from app.accounts.enums import Capability
    from app.core.authorization import has_capability

    return has_capability(
        request.user, Capability.VIEW_DEPARTMENT_MANAGEMENT
    ) or admin_session.may_administer_accounts(request)


@login_required
@business_write_required
@require_http_methods(["GET", "POST"])
def matter_create(request: HttpRequest) -> HttpResponse:
    """Create a Matter, with the files it arrived with.

    A matter arrives as a title, a document and a person, so all three are
    captured in one step. The files are read and validated *before* anything is
    written: one rejected attachment must not leave a Matter behind carrying the
    other three, which is the failure mode the intake surface already avoids
    (Stage-2E.1 brief 23).

    **A refusal keeps the files.** It did not, and that was the reported defect:
    a browser cannot put a file back into a file input, so every answer that
    re-rendered this form came back with the file area empty. Somebody who chose
    a file, was told about a valdkond they had ticked without naming, corrected
    it and pressed the button again filed a Matter with no documents — having
    been told about neither the loss nor its consequence. The bytes had reached
    the server and been validated by then; they were dropped because the answer
    was a page rather than a redirect.

    So the validated uploads are held for the length of the refusal, the
    re-rendered form carries the keys naming them, and the next attempt resumes
    them. They are unioned with anything chosen again, in the order they were
    first offered, and they go through `intake.attach_form_upload` exactly as they
    would have the first time (app/documents/pending.py).

    **And the files are read before the Teema exists.** Where the browser can
    upload, choosing a file stages it (`intake_stage`), the worker reads it
    behind the same scan gate as every other file, and what the rules find
    appears on this form while it is still being filled in. What arrives here
    is then a session identifier rather than bytes: `promote_intake_files`
    turns each staged file into one Document with one immutable version, inside
    this transaction, from the exact bytes the browser sent
    (app/matters/intake_staging.py, docs/adr/0064).

    Three paths into the same place, and they compose. Staged files first, then
    what a refusal is holding, then anything chosen again — the order somebody
    offered them in. With scripting off the first is simply empty and the page
    behaves exactly as it did before. The one overlap that is not a choice — a
    file staged into this form's session *and* still in its input, because the
    save was pressed while the upload was in flight — is filed once
    (`intake_staging.without_staged_copies`).
    """
    # «Uus teema» from «Uued eelnõud» (docs/adr/0218 §4): the candidate fills
    # what the registers say — title, sender ministry, when it appeared — as
    # the form's starting values, never as a decision. It is carried through
    # the form and closed only when this save succeeds.
    from app.register_watch import candidates as topic_candidates

    from_candidate = topic_candidates.for_create(
        request.user, (request.POST if request.method == "POST" else request.GET).get("kandidaat")
    )
    form = MatterCreateForm(
        request.POST or None,
        viewer=request.user,
        initial=topic_candidates.create_initial(from_candidate) if from_candidate else None,
        # «Testandmed» for a verified administrator only (docs/adr/0241,
        # owner 2026-11-30; the form's `data_class`).
        offer_test_data=_may_create_test_data(request),
    )
    # **No second form for the first step, and no second date.**
    #
    # Two blocks used to be bound conditionally here: a free-text `Järgmiseks`
    # panel and a `Koostan arvamuse` date box, each with its own prefix, each
    # bound only when somebody had answered it — because an unconditionally bound
    # optional form prints "See lahter on nõutav." under controls nobody touched,
    # which reads as "this is mandatory after all" (specification 3.8).
    #
    # Neither is on the page. `Järgmiseks` is answered where a lawyer changes a
    # plan, in the Teema composer, and the first step now comes from
    # `Arvamuse tähtaeg` — `MatterCreateForm.response_deadline`, a field on the
    # form above, so there is nothing extra to bind and nothing that can refuse
    # on its own (docs/adr/0094 §5, §6).
    #
    # Which also closes the collision the two blocks had with each other: a
    # Matter has one open step, so answering both had to be a refusal. One
    # question cannot disagree with itself.
    # **No `Menetluse link` here** (owner's decision of 2026-10-12, docs/adr/0130
    # amendment). A lawyer does not need to answer it while filing a Teema; the
    # link is added and corrected on the Teema page, where it always could be,
    # and every stored link is untouched. A forged `menetlus-url=` binds to
    # nothing on this page.
    uploads: list[Any] = []
    upload_refusals: tuple[str, ...] = ()
    # What an earlier refusal is holding, and which of it this attempt still
    # wants. A key the session is not holding — a stale form, a second tab, a
    # swept object — is simply not there; it is never a reason to refuse a save
    # somebody can otherwise complete (app/documents/pending.py).
    held_keys: list[str] = []
    chosen: list[Any] = []
    # The staging this attempt names, if it is this person's and still open.
    # Somebody else's, an expired one and one a Matter has already consumed all
    # read as absent, and absent is "no staged files" (app/matters/intake_staging.py,
    # task §23) — unless the form still shows staged rows: those are lost
    # files, and the save is refused naming them (FUNA-01, below).
    intake_session = (
        _requested_intake_session(request, request.POST) if request.method == "POST" else None
    )
    if request.method == "POST":
        asked = [key for key in request.POST.getlist("pending") if key]
        # Described first, so the keys carried forward are the ones this session
        # is genuinely holding and a stale form does not keep re-offering a file
        # that is no longer there.
        held_keys = [item.key for item in pending_uploads.describe(request.session, asked)]
        resumed = pending_uploads.resume(request.session, held_keys)
        chosen, upload_refusals = _read_new_matter_files(request)
        # Held first, then chosen: the order somebody offered them in. A file
        # picked again after a refusal is a second file and is filed as one —
        # the preview lists both, so nothing is deduplicated behind their back.
        uploads = [*resumed, *chosen]
        # Held and new together are one save, so they meet the aggregate
        # upload policy together: the request boundary counted only what this
        # request carried (docs/adr/0182). Sizes only; nothing is read.
        try:
            check_upload_batch([upload.size for upload in uploads])
        except DomainError as error:
            upload_refusals = (*upload_refusals, str(error))

        # **No save may silently lose a file the form still shows** (FUNA-01).
        # A staged row whose staging expired (the 12-hour grace) or was swept,
        # and a held file whose bytes are gone, used to be skipped: the Teema
        # was filed without them under an unqualified «Teema … on loodud». Now
        # the save is refused, naming each file, with everything typed kept.
        # Not for a form already saved: its replay is answered with its Teema
        # (`create_from_form`), and the first save released what it held.
        lost_files = ""
        referenced = intake_staging.referenced_staged_files(request.POST)
        if (referenced or asked) and intake_staging.spent_token(
            owner=request.user, session_id=request.POST.get("intake")
        ) is None:
            lost_staged = intake_staging.lost_staged_files(
                owner=request.user, session=intake_session, referenced=referenced
            )
            lost_held = pending_uploads.unavailable(request.session, asked)
            if lost_staged or lost_held:
                lost_files = intake_staging.lost_files_message(
                    [*lost_staged, *(name for _key, name in lost_held if name)],
                    unnamed=sum(1 for _key, name in lost_held if not name),
                )
                # Not offered again: a held file whose bytes are gone would
                # refuse the corrected save as well.
                gone = {key for key, _name in lost_held}
                held_keys = [key for key in held_keys if key not in gone]
                resumed = pending_uploads.resume(request.session, held_keys)
                uploads = [*resumed, *chosen]

        valid = form.is_valid()
        refused = bool(upload_refusals) or bool(lost_files) or not valid
        # `Arvamuse tähtaeg` is a field on `form`, so a badly typed date is
        # already counted above and comes back in its own box. There is no
        # separate next-step form left to validate (docs/adr/0094 §5).

        if refused:
            if lost_files:
                # Above the form, `role="alert"`, like every other refused save.
                form.add_error(None, lost_files)
            # One message per refused file. The messages block renders each as
            # its own paragraph, so four chosen files with three problems reads
            # as three named problems rather than as one unnamed one (QA-02).
            hold_refusals: list[str] = []
            # Everything that passed validation survives the refusal, including
            # the good half of a batch whose other half was rejected. Files
            # already held stay held — `resume` reads without consuming — so
            # only what arrived on this request has to be added. Unless the
            # volume is full: then nothing is held and the person is told
            # (docs/adr/0177).
            newly_held = pending_uploads.hold(
                request.session,
                _not_already_staged(chosen, intake_session),
                refusals=hold_refusals,
            )
            for refusal in [*upload_refusals, *hold_refusals]:
                messages.error(request, refusal)
            held_keys = [*held_keys, *(item.key for item in newly_held)]
            return render(
                request,
                "matters/matter_create.html",
                _create_context(
                    request,
                    form,
                    held_keys=held_keys,
                    # Always a token on the re-rendered form, so the corrected
                    # save is protected like the first one (ENG-074).
                    intake_session=intake_session
                    or intake_staging.open_session(owner=request.user),
                ),
                status=400,
            )

    if request.method == "POST" and form.is_valid():
        # **The save is one named use case** (HR-13): the form token, the
        # recent-duplicate check, the Teema with its files, the sent proposal,
        # the note, the links and the candidate, in that order and in one
        # transaction (`app.matters.intake.create_from_form`). What stays here
        # is the request's: what was posted, and what a refusal shows.
        try:
            created = create_from_form(
                actor=request.user,
                data=form.cleaned_data,
                data_class=form.data_class,
                # The form's one-time token (ENG-074) and the earlier tokens
                # a Back-restored page names (docs/adr/0166 §2).
                form_token=request.POST.get("intake"),
                earlier_tokens=request.POST.getlist(duplicate_intake.EARLIER_FIELD),
                confirmed=bool(request.POST.get(duplicate_intake.CONFIRM_FIELD)),
                intake_session=intake_session,
                # The display title typed on each staged row
                # (templates/matters/partials/intake_files.html).
                staged_titles=intake_staging.referenced_staged_files(request.POST),
                resumed=resumed,
                chosen=chosen,
                # `Sarnased teemad → Seo uue teemaga` and `Seo olemasoleva
                # teemaga`: one list of targets (docs/adr/0150 §3).
                link_targets=[
                    *request.POST.getlist(LINK_ON_CREATE_FIELD),
                    *request.POST.getlist(LINK_ON_CREATE_CHOSEN_FIELD),
                ],
                from_candidate=from_candidate,
            )
        except CreateFormAlreadySubmitted as replay:
            return _answer_repeated_create(request, replay.session)
        except DomainError as error:
            # An ambiguous typed sender or addressee, or any other rule the
            # services refuse. The transaction is already rolled back by the
            # time this runs, so nothing — least of all a newly created
            # institution — survives the refusal (§6).
            #
            # The files do, though, and they have to: this is the refusal
            # somebody is most likely to hit twice while they work out which
            # institution the catalogue means, and it is no more a reason to
            # take their attachment away than a mistyped valdkond is.
            # The just-filed duplicate is answered by its own block, with the
            # Teema it found and «Loo siiski uus», not as a form error.
            recent = getattr(error, "existing", None)
            if recent is None:
                form.add_error(None, str(error))
            hold_refusals = []
            newly_held = pending_uploads.hold(
                request.session,
                _not_already_staged(chosen, intake_session),
                refusals=hold_refusals,
            )
            for refusal in hold_refusals:
                messages.error(request, refusal)
            context = _create_context(
                request,
                form,
                held_keys=[*held_keys, *(item.key for item in newly_held)],
                # Always a token on the re-rendered form, so the corrected
                # save is protected like the first one (ENG-074). A refused
                # duplicate rolled its claim back, so its token is still open
                # and «Loo siiski uus» files under it exactly once.
                intake_session=intake_session or intake_staging.open_session(owner=request.user),
            )
            context["recent_duplicate"] = recent
            context["recent_duplicate_confirm_field"] = duplicate_intake.CONFIRM_FIELD
            return render(request, "matters/matter_create.html", context, status=400)

        # The save survived, so the hold is over. Released after the commit
        # rather than inside it: deleting the held bytes is not part of the
        # business operation, and a delete that failed must not take a written
        # Matter with it.
        pending_uploads.release(request.session, held_keys)
        # And the staging is over. After the commit for the same reason: the
        # Teema is written, its evidence is written, and a storage backend
        # having a bad minute must not take either with it. Anything left
        # behind is the sweeper's (`consume_session`).
        if intake_session is not None:
            intake_staging.consume_session(intake_session)

        matter = created.matter
        count = created.files
        if form.cleaned_data.get("koda_sent"):
            messages.success(
                request,
                f"Teema „{Truncator(matter.title).chars(160)}” on loodud ja saadetud "
                "Koja arvamus on salvestatud.",
            )
        elif count:
            messages.success(
                request,
                f"Teema „{Truncator(matter.title).chars(160)}” on loodud koos {count} failiga.",
            )
        else:
            messages.success(request, f"Teema „{Truncator(matter.title).chars(160)}” on loodud.")
        # Straight into the file: creation is the start of work, not the end.
        return redirect("matters:matter_detail", pk=matter.pk)

    # GET only. Every POST above returns: refused ones answer 400 from the
    # branch that holds their files, and a successful one redirects. A refusal
    # answering 200 used to make the three refusals on this page
    # indistinguishable to anything reading the status rather than the HTML.
    #
    # Each rendered form carries its own session: the staging for its files and
    # its one-time submission token (ENG-074, `intake_staging.open_session`).
    return render(
        request,
        "matters/matter_create.html",
        _create_context(
            request,
            form,
            intake_session=intake_staging.open_session(owner=request.user),
        ),
        status=200,
    )


def _sent_proposal_offered(form: Any, *, has_files: bool) -> bool:
    """Whether «Märgi saadetud Koja arvamuseks» applies to the form as it stands:
    `Õigusakt` «Koja ettepanek või pöördumine» and at least one file."""
    if not has_files or not form.is_bound:
        return False
    chosen = form.cleaned_data.get("legal_instruments") if hasattr(form, "cleaned_data") else None
    return names_koda_proposal(chosen or [])


def _create_context(
    request: HttpRequest,
    form: Any,
    *,
    # **Keyword-only, all of them, and that is the point.**
    #
    # `Uus teema` grew two optional blocks in one round — `Koostan arvamuse` from
    # docs/adr/0091 and `Menetluse link` from docs/adr/0089 — and while they were
    # positional the merge that brought them together handed each block the
    # other's form. Both were `Any`, so nothing complained; what a person saw was
    # a refused save with everything they had typed gone from the page. Neither
    # block is on the page now (docs/adr/0130, amendment of 2026-10-12), and what
    # is left stays keyword-only, because the reason was never the count.
    held_keys: list[str] | None = None,
    intake_session: Any = None,
) -> dict[str, Any]:
    held_files = pending_uploads.describe(request.session, held_keys or [])
    intake = _intake_context(intake_session, answered=CurrentValues.answered_on(form))
    from app.register_watch import candidates as topic_candidates

    return {
        # «Uus teema» from «Uued eelnõud» (docs/adr/0218 §4): carried as a
        # hidden field so a refused save still closes the candidate.
        "from_candidate": topic_candidates.for_create(
            request.user,
            (request.POST if request.method == "POST" else request.GET).get("kandidaat"),
        ),
        # `Õigusakt -> Hetkeseis` guidance, for the page's script: which stages
        # stay normal for which instrument. Presentation only — nothing on the
        # write path reads it (app/workflow/stage_guidance.py, docs/adr/0130).
        # With the conservative prefill, which is this page's alone (docs/adr/0130,
        # amendment of 2026-10-09, «a stage chosen from the instrument»).
        # `Pealkiri` is read too, except on a refused save that already held one:
        # whatever that page left empty, the lawyer left empty (amendment of
        # 2026-12-24).
        "stage_guidance": stage_guidance_payload(
            prefill=True,
            from_title=not (form.is_bound and str(form.data.get("title", "")).strip()),
        ),
        # The form's own answers, so a refused save's redisplay does not propose
        # a sender over one the person has already given. On a GET the form is
        # unbound and `answered_on` is empty, which is what it was before
        # (R2-03, `app.matters.intake_suggestions.analysis.CurrentValues`).
        **intake,
        "form": form,
        # «Märgi saadetud Koja arvamuseks» drawn open by the server too — on a
        # refused save that comes back holding the instrument and files — so a
        # page whose script has not run yet does not hide what was answered. The
        # script decides it from then on (`bindSentProposal`).
        "sent_proposal_offered": _sent_proposal_offered(
            form, has_files=bool(held_files or intake.get("intake_files"))
        ),
        # The files a refusal is holding, described for the page: the same
        # filename and size the browser's own preview shows, plus the key the
        # next attempt carries them back on. Empty on every GET, so a fresh form
        # never offers somebody an attachment they abandoned an hour ago
        # (app/documents/pending.py).
        "held_files": held_files,
        # `action_form` and `opinion_action_form` were here, and both are gone with
        # the blocks they drew. `Järgmiseks` is not a question `Uus teema` asks any
        # more, and `Arvamuse tähtaeg` is a field on `form` — so the page has one
        # form for the Teema and one for the link, and nothing on it can be handed
        # somebody else's (docs/adr/0094 §5, §6).
        # `secondary_fields` is gone with the disclosure it fed. The template
        # named the primary fields and looped this tuple for the rest, which was
        # the right shape while the rest were hidden behind "+ Täpsusta teema
        # andmeid". Nothing on the page is hidden now, so every field is placed
        # by name — and a field added to the form later has to be placed
        # deliberately rather than appearing in a panel nobody opened
        # (Uus teema redesign §3).
        "today": timezone.localdate(),
        # `quick_dates` was here, for the `Millal?` chip row inside `Järgmiseks`.
        # There is no such row on this page: the one date it asks is typed, and
        # `Täna` / `Homme` / `+1 nädal` / `+2 nädalat` belong to the composer,
        # which still gets them from `quick_date_choices` in Europe/Tallinn
        # (docs/adr/0094 §6, ADR 0052 §4).
        # Which offered suggestions the person had explicitly chosen, handed
        # back untouched so a save refused for some *other* reason does not also
        # forget their decisions.
        #
        # **Echoed, never interpreted.** The server does not read this, does not
        # validate it against the analysis and does not store it: whether a
        # suggestion is in use is a fact about an unsaved form, and the browser
        # is the only thing that knows it. Deriving it here from «does the field
        # equal the suggestion» is exactly the guess this exists to avoid — a
        # person may have typed the same words by hand
        # (docs/adr/0064 amended 2026-09-12, static/js/app.js).
        "suggestion_state": _echoed_suggestion_state(request),
        # The related Matters a refused save was carrying, handed back so the
        # choice survives the refusal (docs/adr/0150 §3): the ones chosen by
        # hand as rows of the list they were chosen into, the ticked
        # suggestions as the values the cards' re-read posts back. Both are
        # re-resolved through what this reader may open — nothing invisible is
        # echoed — and both are empty on every GET.
        **_echoed_related_choices(request),
        "nav_active": "teemad",
    }


def _echoed_related_choices(request: HttpRequest) -> dict[str, Any]:
    if request.method != "POST":
        return {"related_chosen": [], "similar_ticked": []}

    def visible(name: str) -> list[Matter]:
        wanted: list[uuid.UUID] = []
        for value in request.POST.getlist(name)[:50]:
            try:
                pk = uuid.UUID(str(value))
            except ValueError:
                continue
            if pk not in wanted:
                wanted.append(pk)
        found = {
            item.pk: item
            for item in Matter.objects.visible_to(request.user).filter(
                pk__in=wanted, data_class=MatterDataClass.REAL
            )
        }
        return [found[pk] for pk in wanted if pk in found]

    return {
        "related_chosen": visible(LINK_ON_CREATE_CHOSEN_FIELD),
        "similar_ticked": [str(item.pk) for item in visible(LINK_ON_CREATE_FIELD)],
    }


#: Long enough for five fields of chosen values and their baselines, short
#: enough that a hand-made POST cannot make the next render enormous. Over the
#: limit the page comes back with no remembered choices, which is the behaviour
#: before this existed and costs a click.
SUGGESTION_STATE_LIMIT = 4000


def _echoed_suggestion_state(request: HttpRequest) -> str:
    """The browser's own unsaved selection state, on its way back to it."""
    if request.method != "POST":
        return ""
    value = request.POST.get("suggestion_state", "")
    return value if len(value) <= SUGGESTION_STATE_LIMIT else ""


# ---------------------------------------------------------------------------
# Uus teema: reading the files while the form is still open
# ---------------------------------------------------------------------------
#
# Three small routes and one fragment. Selecting a file on `Uus teema` uploads
# it before the Teema exists, the extraction worker reads it through exactly the
# parsers and the scan gate every other file goes through, and what the rules
# find appears on the form the person is still filling in (docs/adr/0064).
#
# What none of them do is create business data. No Matter, no Document, no
# version, no audit event, no search row, no Organisation. The only thing that
# exists after any of them is one person's staging session, which expires.


#: How each staged file's reading state reads on the page, and which tone it
#: takes. Words a person filing a Teema can act on, never the stored state:
#: PENDING, PROCESSING and «Teksti eraldamine ei kohaldu» are how the extraction
#: system talks to an operator, and on this surface they are noise at best
#: (task §5, `app.documents.preview` is the operator-facing vocabulary).
INTAKE_STATE_LABELS: dict[str, tuple[str, str]] = {
    ExtractionState.PENDING: ("Loen faili…", "waiting"),
    ExtractionState.PROCESSING: ("Loen faili…", "waiting"),
    ExtractionState.DONE: ("Loetud", "ok"),
    ExtractionState.FAILED: ("Ei saanud lugeda", "warn"),
    ExtractionState.NOT_APPLICABLE: ("Sisu ei loeta", "quiet"),
}


def _intake_context(
    session: Any, *, errors: Sequence[str] = (), answered: CurrentValues | None = None
) -> dict[str, Any]:
    """Everything the intake fragment renders, decided here rather than there.

    One read of the staged files answers all three questions the page asks —
    what is on the form, whether anything is still being read, and what the
    rules found — so the template judges nothing and a poll costs one pass.

    **The analysis runs only once something has been read.** While every file is
    still PENDING there is provably nothing to suggest, and running the analyser
    anyway would load the organisation catalogue and the policy vocabulary on
    every poll to produce an empty answer.
    """
    # Whether this page may say anything at all about what is *in* the files.
    #
    # Read once and consulted three times below, because the withdrawal has to
    # be one decision: a panel suppressed while the prefill markers still
    # rendered would be exactly the "invisible automatic form mutation behind a
    # hidden UI" the product decision forbids, and a reading state printed with
    # nothing to report at the end of it is a spinner that promises something
    # that is never coming (docs/adr/0091).
    offered = create_form_suggestions_offered()

    files = intake_staging.live_files(session) if session is not None else []
    rows = []
    for staged in files:
        label, tone = INTAKE_STATE_LABELS.get(staged.extraction_state, ("Loen faili…", "waiting"))
        rows.append(
            {
                "id": staged.pk,
                "filename": staged.original_filename,
                "size": human_size(staged.size_bytes),
                # «Loen faili…» / «Loetud» describe a reading whose result this
                # page no longer shows. With suggestions withdrawn the staged
                # row says what the browser's own preview and the held-file list
                # say — a name, a size and a way to drop it — because that is
                # all that is true about it here (task §1, §6).
                "label": label if offered else "",
                "tone": tone if offered else "quiet",
            }
        )

    if not files:
        state = "empty"
    elif offered and any(staged.is_reading for staged in files):
        state = "reading"
    else:
        # Never `reading` with the suggestions withdrawn, and that is what stops
        # the poll rather than a second switch in the browser: `schedule()` asks
        # again only while the panel says `reading`, so a page that never says
        # it stages its files, renders their rows once and then leaves the
        # network alone (static/js/app.js).
        state = "ready"

    assisted = None
    prefill: list[tuple[str, str]] = []
    if offered and any(staged.extraction_state == ExtractionState.DONE for staged in files):
        assisted = analyse_intake(session)
        # The same pre-fill decision `Muuda teemat` makes, asked here so that
        # the two surfaces cannot drift apart about which confidence may fill a
        # control. What differs is only who applies it: there the GET renders it
        # into an unbound form, here the browser writes it into a live one and
        # only where the person has not (task §10, §11).
        #
        # **And the analysis the panel renders is the unannotated one.** That is
        # the whole of the difference and it is deliberate. `prefill_initial`
        # marks the candidates it chose so the edit page can print «vormil
        # eeltäidetud» beside exactly those — true there, because that page
        # filled the control itself. Here the server proposes and the *browser*
        # decides, and it declines wherever somebody has already typed. Printing
        # «vormil eeltäidetud» over a box holding a person's own value would be
        # the page stating something it cannot know, and it would take away the
        # «Kasuta» they would need to change their mind.
        #
        # So every candidate is offered, and the button says what happened: it
        # is bound to the live control, so one the browser filled reads as
        # chosen and one it declined reads as available (static/js/app.js,
        # `bindSuggestionUse`).
        # `allow_title=True`, and only here. On `Uus teema` the browser can
        # see what no saved record can — whether the person has typed in the
        # Pealkiri box — so a strong formal title may fill an empty untouched
        # one, and may never touch anything else
        # (app/matters/intake_suggestions/prefill.py, task §12).
        #
        # `answered` is what the *bound* form already says, and it is empty on
        # every GET and every poll. The browser is the right judge of a live
        # control it can see somebody typing into; it is not the judge of a page
        # that has just been re-rendered, because its own record of what has
        # been touched went with the old document. A refused save used to come
        # back proposing a sender over the one the person had typed and
        # committed through `+`, and the next save then persisted both (R2-03).
        _initial, decided = prefill_initial(
            assisted,
            base={},
            current=answered or CurrentValues(),
            allow_title=True,
        )
        prefill = prefill_controls(decided)

    unreadable = ""
    if offered and files and not any(staged.is_reading for staged in files) and assisted is None:
        # Every file finished and none of them produced text. Said as one calm
        # sentence rather than as a per-file error: what a person needs to know
        # is that the automatic help is not coming and that nothing is lost
        # (task §21).
        unreadable = "Faili sisu ei õnnestunud automaatselt lugeda."

    return {
        "intake_session": session,
        "intake_files": rows,
        "intake_state": state,
        "intake_prefill": prefill,
        # Every refused file, one line each. A tuple rather than one joined
        # sentence, because the panel prints them as separate lines and the
        # create form hands each to `messages.error` on its own (QA-02).
        "intake_errors": tuple(errors),
        "intake_unreadable": unreadable,
        "assisted": assisted,
        # The template renders the reading's own furniture — the stalled and
        # abandoned sentences, the «Jätka ilma automaatse lugemiseta» button —
        # on every visit and lets CSS decide which is on screen. With the
        # reading withdrawn none of those states is reachable, so the markup
        # for them is not rendered either: a page that cannot stall must not
        # carry a sentence about stalling (`intake_panel.html`).
        "intake_suggestions_offered": offered,
    }


def _intake_fragment(
    request: HttpRequest, session: Any, *, errors: Sequence[str] = (), status: int = 200
) -> HttpResponse:
    return render(
        request,
        "matters/partials/intake_region.html",
        _intake_context(session, errors=errors),
        status=status,
    )


def _requested_intake_session(request: HttpRequest, source: Any) -> Any:
    """The staging session this request names, if it is this person's and open.

    Fail-closed in one place. Somebody else's session, an expired one and one a
    Matter has already consumed all read as absent, and the caller answers 404 —
    the refusal this application gives for a record somebody may not touch, so
    that a guessed identifier learns nothing, not even whether it named a row
    (`app.core.decorators`, task §23).
    """
    return intake_staging.get_session(
        owner=request.user, session_id=(source.get("intake") or "").strip()
    )


@login_required
@business_write_required
@require_http_methods(["POST"])
def intake_stage(request: HttpRequest) -> HttpResponse:
    """Keep the files somebody just chose, so the extractor may read them.

    The same validator the save path uses, on the same bytes: `read_upload`
    checks the size, the extension allowlist and the content signature, and a
    file that fails it is refused here exactly as it would be at `Loo teema`.
    Nothing is parsed in this request — the worker does that, behind the scan
    gate, in its own process (docs/adr/0014, docs/adr/0064).
    """
    session = _requested_intake_session(request, request.POST)
    # The staging quotas, asked first with the sizes the request declared, so
    # a request that cannot fit is answered before its files are read and
    # validated. `stage_uploads` asks again under its lock with the bytes that
    # arrived, and that answer is the one that decides (docs/adr/0177).
    declared = sum(handle.size or 0 for handle in request.FILES.getlist("files") if handle)
    over_quota = intake_staging.quota_refusal(
        owner=request.user, session=session, incoming_bytes=declared
    )
    if over_quota:
        return _intake_fragment(request, session, errors=(over_quota,))
    accepted, refusals = _read_new_matter_files(request)
    # A form left open past the grace: what it staged has expired, and the
    # answer below replaces its file list with a fresh session's. Said, so the
    # expired rows do not leave the page without a word (FUNA-01). A notice,
    # not a refusal: the file chosen now is taken.
    expired = (
        intake_staging.expired_files(
            owner=request.user, session_id=(request.POST.get("intake") or "").strip()
        )
        if session is None
        else []
    )
    notices = (intake_staging.lost_files_message(expired, refused_save=False),) if expired else ()
    if not accepted and session is None:
        # Nothing to keep and nothing to keep it in. Answered rather than
        # refused, so the page can show why the file was not taken.
        return _intake_fragment(
            request, None, errors=notices + refusals, status=400 if refusals else 200
        )

    result = intake_staging.stage_uploads(owner=request.user, uploads=accepted, session=session)
    # Both, when there are both: the files this request could not read, and
    # whatever the staging service then refused — a limit on how many may be
    # held at once is a different problem from a file that is not a PDF, and a
    # person holding one of each has to be told about both.
    return _intake_fragment(
        request,
        result.session,
        errors=notices + refusals + ((result.refusal,) if result.refusal else ()),
        status=400 if refusals else 200,
    )


@login_required
@business_write_required
@require_http_methods(["GET"])
def intake_status(request: HttpRequest) -> HttpResponse:
    """Where the reading has got to, and what has been found so far.

    A read, and small: the staged rows and whatever the rules have to say. It
    carries no file bytes and re-reads none — the point of polling this rather
    than anything else is that it costs a couple of indexed queries whatever
    the files weigh (task §22, §37).
    """
    session = _requested_intake_session(request, request.GET)
    if session is None:
        raise Http404
    return _intake_fragment(request, session)


@login_required
@business_write_required
@require_http_methods(["POST"])
def intake_remove(request: HttpRequest) -> HttpResponse:
    """Take one staged file back off the form.

    Answered with the same fragment as everything else here, so the list, the
    suggestions and what `Loo teema` would promote are recomputed together and
    cannot disagree. A file removed while it was being read stops contributing
    immediately: the analysis reads the live set (task §17).
    """
    session = _requested_intake_session(request, request.POST)
    if session is None:
        raise Http404
    if not intake_staging.remove_file(session=session, file_id=(request.POST.get("fail") or "")):
        raise Http404
    return _intake_fragment(request, session)


def _not_already_staged(chosen: list[Any], intake_session: Any) -> list[Any]:
    """What a refused save should hold: the chosen files not already staged.

    Staged files survive a refusal in their session, so holding a copy of one
    as well would put it on the re-rendered form twice and file it twice on
    the next press (`intake_staging.without_staged_copies`).
    """
    if intake_session is None:
        return chosen
    return intake_staging.without_staged_copies(chosen, intake_staging.live_files(intake_session))


def _read_new_matter_files(request: HttpRequest) -> tuple[list[Any], tuple[str, ...]]:
    """Read and validate every attachment before a single row is written.

    Reading is what validates: `read_upload` enforces the size, the MIME type
    and the signature rules the rest of the system already relies on. Doing all
    of it up front is the whole point — a Matter created with three of four
    files, and an error message about the fourth, is worse than no Matter.

    Returns what passed *and* **every** refusal, each naming the file it is
    about. It used to return the first one only, and unnamed: somebody who chose
    four files, two of them unusable, saw one file in the list and one line of
    red that did not say which file it meant — so they could not tell that a
    second one had been dropped, and found out about it one save at a time. That
    is precisely the failure this function reads everything up front to prevent,
    and stopping at the first refusal reintroduced it by a different door
    (adversarial QA 2026-09-12, QA-02).

    The good half of a batch still survives. The caller still refuses the save;
    what changes is that the person is told about all of what they have to
    replace, at once.

    Only the first :data:`MAX_INTAKE_FILES` are opened, and their ZIPs share one
    unpacking budget: what one press may cost does not grow with what it carries.
    Every file past that count is refused by name, unopened.
    """
    from app.documents.uploads import read_upload

    budget = UnpackingBudget()
    accepted: list[Any] = []
    refusals: list[str] = []
    chosen = [handle for handle in request.FILES.getlist("files") if handle]
    for handle in chosen[:MAX_INTAKE_FILES]:
        try:
            accepted.append(read_upload(handle, budget))
        except DomainError as error:
            # The filename first, because a refusal that does not name its file
            # is unactionable the moment there is more than one. An em dash
            # rather than a colon: the reason is already a sentence of its own.
            refusals.append(f"{handle.name} — {error}")
    refusals.extend(
        f"{handle.name} — {TOO_MANY_INTAKE_FILES}" for handle in chosen[MAX_INTAKE_FILES:]
    )
    return accepted, tuple(refusals)
