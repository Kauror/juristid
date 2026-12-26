"""The archive as a place you can look things up, not just a queue to work off.

The reconciliation queue asks one question — *whose letter is this?* — and shows
only what helps answer it. That leaves the archive itself unreachable: 767 real
letters that exist, are held, and cannot be found by anybody who wants to read
one. This is the surface that fixes that, and it is a different job:

* the queue is **ordered by what needs deciding**; this is ordered by date and
  searched by content, because the question here is "what did we write about
  X" rather than "what is still open";
* the queue shows **catalogue metadata only**; this serves the letters
  themselves, which is why its authorization is written separately
  (app/legacy_import/opinion_access.py);
* the queue's unit is a **proposal**; here it is the letter. Two paths holding
  identical bytes are one row, with its several occurrences listed on the
  detail page.

Under `/haldus/`, beside the queue, for the same reason the queue is: this is
migration work, and several hundred unfiled letters do not belong in a lawyer's
navigation (Stage-2H brief 62).

**Two boundaries meet on these pages, and they are not the same boundary.**
Whether somebody may open the archive at all is a question about the corpus,
answered by `may_read_archive`. What the page may then say about a *Matter* —
its title, its reference, a link to it — is the ordinary question every other
surface asks, answered by `Matter.objects.visible_to`. Reading the archive is
therefore never a route into a RESTRICTED register entry: the letters are
served, and the entries they are tied to are named only when the reader could
have opened them anyway (docs/adr/0028).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePath
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, HttpResponseBase
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_safe

from app.accounts import shared_gate
from app.audit.enums import SecurityEventType
from app.audit.services import record_security_event
from app.core.client_ip import client_ip
from app.core.errors import DomainError
from app.core.http import content_disposition, head_response, is_head
from app.documents import file_scan, inline
from app.documents.services import evidence_storage
from app.documents.uploads import EXTENSION_MIME_TYPES, SIGNED_CONTAINER_MIME_TYPE
from app.legacy_import import opinion_links
from app.legacy_import.letter_paragraphs import letter_paragraphs
from app.legacy_import.letter_reading import sniffed_type
from app.legacy_import.opinion_access import (
    may_manage_archive_links,
    may_open_opinion_queue,
    require_archive_link_reviewer,
    require_archive_reader,
)
from app.legacy_import.opinion_archive import OpinionMatchCandidate
from app.legacy_import.opinion_binary import OpinionArchiveBinary
from app.legacy_import.opinion_enums import ArchiveLinkBasis, OpinionCandidateState
from app.legacy_import.opinion_search import (
    PAGE_SIZE,
    ArchiveFilters,
    ArchiveQueryRefused,
    archive_counts,
    search_archive,
)

#: The filename an archive letter is served under. Deliberately not the name it
#: had in the ZIP: those carry recipients and subjects, several are mojibake
#: from a Windows-1257 zip entry, and a `Content-Disposition` is the wrong place
#: to find out. The SHA is what identifies the bytes anyway.
#: The suffix a served letter gets from its recorded type. The opinions archive
#: was PDFs only; Postipoiss letters are also Word files, and a .docx served
#: under a .pdf name opens as a broken PDF (docs/adr/0216).
_SUFFIX_BY_MIME = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/msword": ".doc",
    "application/rtf": ".rtf",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.oasis.opendocument.text": ".odt",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "application/pdf": ".pdf",
    SIGNED_CONTAINER_MIME_TYPE: ".asice",
}


def _suffix_by_bytes(binary: OpinionArchiveBinary) -> str:
    """The suffix of a file with neither a type nor a name that tells; no suffix
    when the bytes do not say either."""
    try:
        with evidence_storage().open(binary.storage_key, "rb") as handle:
            found = sniffed_type(handle.read())
    except FileNotFoundError:
        return ""
    return _SUFFIX_BY_MIME.get(found or "", "")


def _served_filename(binary: OpinionArchiveBinary) -> str:
    suffix = _SUFFIX_BY_MIME.get(binary.mime_type or "application/pdf")
    if suffix is None:
        # A type nobody recorded: the name the letter was filed under says it.
        name = (
            binary.postipoiss_files.order_by("pk").values_list("filename", flat=True).first() or ""
        )
        suffix = PurePath(name).suffix.lower()
        suffix = suffix if suffix in EXTENSION_MIME_TYPES else _suffix_by_bytes(binary)
    return f"arhiiv-{binary.sha256[:16]}{suffix}"


# ---------------------------------------------------------------------------
# What the page may say about a Matter
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MatterView:
    """One Matter as this reader may see it, or the fact that they may not.

    `matter` is ``None`` whenever the reader may not read it, rather than the
    template being trusted to check a flag beside a live object. A hidden Matter
    still reachable through the context is one ``{{ }}`` away from being
    rendered, and the mistake would look exactly like working code.
    """

    matter: Any = None

    @property
    def visible(self) -> bool:
        return self.matter is not None


@dataclass(frozen=True)
class LinkRow:
    link: Any
    view: MatterView
    may_withdraw: bool


@dataclass(frozen=True)
class CandidateRow:
    candidate: Any
    view: MatterView
    may_link: bool


@dataclass(frozen=True)
class LetterRecord:
    """Postipoiss's register entry for this file, as this reader may see it.

    Every archive letter in production is a Postipoiss letter with no archive
    occurrence, so this — not the occurrence table — is where the letter's own
    date, recipient, number and text live (docs/adr/0216). The pairing's Teema is
    a Matter like any other and goes through `MatterView`.
    """

    letter: Any
    pairing: Any
    paired: MatterView


@dataclass(frozen=True)
class SuggestionRow:
    """A Teema this letter may belong to, with why. Never filed by itself."""

    view: MatterView
    reasons: tuple[str, ...]
    may_link: bool


#: How much of a letter's text the page shows before the reader opens it all.
EXCERPT_CHARS = 700


def _letter_records(binary: Any) -> list[Any]:
    """The Postipoiss letters this file was filed under, oldest number first."""
    from app.legacy_import.postipoiss_models import PostipoissLetter

    return list(
        PostipoissLetter.objects.filter(files__binary=binary)
        .select_related("pairing", "pairing__matter", "pairing__suggested_matter")
        .order_by("year", "register_row", "kirja_id")
        .distinct()
    )


def _letter_text(letters: Any, text: Any) -> str:
    """The words of the letter, from whichever source holds them.

    Postipoiss read the file when the package was built, so its text is there
    even though the archive's own extraction never ran on these files. The
    archive's text wins where it exists: it is the one the search indexes.
    """
    if text is not None and text.has_body:
        return str(text.body)
    for letter in letters:
        if letter.body.strip():
            return str(letter.body)
    return ""


def _excerpt(body: str) -> str:
    collapsed = " ".join(body.split())
    if len(collapsed) <= EXCERPT_CHARS:
        return collapsed
    return collapsed[:EXCERPT_CHARS].rsplit(" ", 1)[0] + " …"


def _pairing_of(letter: Any) -> Any:
    from app.legacy_import.postipoiss_models import PostipoissPairing

    try:
        return letter.pairing
    except PostipoissPairing.DoesNotExist:
        return None


def _suggestions(
    user: Any,
    *,
    title: str,
    body: str,
    pairings: list[Any],
    taken: set[Any],
    can_manage_links: bool,
) -> list[SuggestionRow]:
    """Teemad this letter resembles: the Postipoiss proposal first, then the engine.

    The engine is the one `Uus teema` asks (`suggestions_for_draft`): the same
    weights, threshold and reasons, and a pool that starts from the reader's
    own visibility, so nothing here can name a Teema the reader may not open.
    The Postipoiss proposal is resolved against the same visibility query as
    every other Matter on the page. Teemad the letter is already filed under
    are not suggested again.
    """
    from app.related_materials import engine

    rows: list[SuggestionRow] = []
    seen = set(taken)
    proposed = [
        pairing
        for pairing in pairings
        if pairing.suggested_matter_id is not None and pairing.suggested_matter_id not in seen
    ]
    visible = _visible_matter_ids(user, [pairing.suggested_matter_id for pairing in proposed])
    for pairing in proposed:
        if pairing.suggested_matter_id not in visible or pairing.suggested_matter_id in seen:
            continue
        seen.add(pairing.suggested_matter_id)
        rows.append(
            SuggestionRow(
                view=MatterView(pairing.suggested_matter),
                reasons=(f"Postipoisi võrdlus pakkus: {pairing.get_tier_display().lower()}",),
                may_link=can_manage_links,
            )
        )

    profile = engine.build_draft_profile(title=title, summary=body[:2000])
    for suggestion in engine.suggestions_for_draft(profile, user):
        if suggestion.matter.pk in seen:
            continue
        seen.add(suggestion.matter.pk)
        rows.append(
            SuggestionRow(
                view=MatterView(suggestion.matter),
                reasons=suggestion.reasons,
                may_link=can_manage_links,
            )
        )
    return rows


def _visible_matter_ids(user: Any, matter_ids: Any) -> set[Any]:
    """Which of these Matters this reader may read. One query, never one per row.

    The obvious shape — asking `visible_to(...).filter(pk=...).exists()` inside
    the loop that renders links — is correct and costs a query per relationship
    on a page whose whole point is that one letter can concern several Matters.
    A single ``IN`` over the ids the page already has says the same thing once.
    """
    from app.matters.models import Matter

    wanted = {identifier for identifier in matter_ids if identifier is not None}
    if not wanted:
        return set()
    return set(Matter.objects.visible_to(user).filter(pk__in=wanted).values_list("pk", flat=True))


# ---------------------------------------------------------------------------
# Browsing
# ---------------------------------------------------------------------------


@require_safe
@login_required
def archive_browse(request: HttpRequest) -> HttpResponse:
    """Search and filter the held archive."""
    require_archive_reader(request.user)

    filters = ArchiveFilters(
        query=request.GET.get("q", "").strip(),
        year=request.GET.get("aasta", "").strip(),
        review_state=request.GET.get("olek", "").strip(),
        linked=request.GET.get("seotud", "").strip(),
        body=request.GET.get("sisu", "").strip(),
    )
    refusal = ""
    rows: Any = []
    total = 0
    try:
        found = search_archive(user=request.user, filters=filters)
        # The list shows neither the letters' whole texts nor their vectors.
        found = found.defer("body_text", "search_estonian", "search_simple")
        page = Paginator(found, PAGE_SIZE).get_page(request.GET.get("leht"))
        total = page.paginator.count
        rows = page
    except ArchiveQueryRefused as error:
        # An explicit refusal, never an empty result set. "No matches" and "we
        # did not run your query" look identical on a page and mean opposite
        # things about the corpus.
        refusal = str(error)
        page = None

    counts = archive_counts(request.user)
    return render(
        request,
        "legacy_import/opinion_archive_browse.html",
        {
            "rows": rows,
            "page": page,
            "total": total,
            "counts": counts,
            # The review workload is the unlinked remainder, so the page names
            # it rather than making somebody assemble it out of the filter row.
            # Subtracted from figures already counted under the same boundary —
            # no extra query, and no way for the shortcut to disagree with the
            # coverage strip above it.
            "unlinked_count": counts["total"] - counts["linked"],
            "filters": filters,
            "refusal": refusal,
            "states": OpinionCandidateState.choices,
            "years": _years(request.user),
            # Whether this corpus can currently be searched by what the letters
            # *say*. The Postipoiss letters' texts are read; an installation where
            # none is must not offer a body search the archive cannot do, or a
            # reader who found nothing would conclude the Chamber never wrote it
            # (Stage-2H.2, brief 35, 37).
            "body_search_available": counts["with_body"] > 0,
            # Offered by capability, not by assumption. A department head may
            # read the archive and may not work the candidate queue, and a
            # button that can only ever produce a 403 is worse than no button.
            "can_use_opinion_queue": may_open_opinion_queue(request.user),
            "can_manage_links": may_manage_archive_links(request.user),
            "shared_gate_mode": shared_gate.is_shared_gate(),
            "nav_active": "haldus",
        },
    )


def _years(user: Any) -> list[int]:
    """The years the corpus actually covers, for the filter."""
    rows = search_archive(user=user, filters=ArchiveFilters())
    years = (
        rows.filter(source_year__isnull=False)
        .order_by("-source_year")
        .values_list("source_year", flat=True)
        .distinct()
    )
    return [year for year in years if year is not None]


@require_safe
@login_required
def archive_detail(request: HttpRequest, pk: Any) -> HttpResponse:
    """One letter: where it was found, what is known, what it is tied to."""
    require_archive_reader(request.user)
    binary = get_object_or_404(
        OpinionArchiveBinary.objects.select_related("text", "search_document"), pk=pk
    )

    candidates = list(
        OpinionMatchCandidate.objects.filter(item__binary=binary)
        .select_related("matter", "decided_by", "superseded_by", "superseded_by__matter")
        .order_by("state", "-created_at")
    )
    links = opinion_links.links_for(binary)

    # Both populations resolved against one visibility query. The letter is the
    # archive's to serve; every Matter named beside it belongs to the register,
    # and the register's rule is the one that answers for it.
    visible = _visible_matter_ids(
        request.user,
        [link.matter_id for link in links] + [candidate.matter_id for candidate in candidates],
    )
    linked_matter_ids = {link.matter_id for link in links}
    can_manage_links = may_manage_archive_links(request.user)

    link_rows = [
        LinkRow(
            link=link,
            view=MatterView(link.matter if link.matter_id in visible else None),
            # Withdrawing names the Matter it withdrew, so it is offered only
            # where the Matter could have been named anyway. A relationship this
            # reader may not read is acknowledged and left alone.
            may_withdraw=(
                can_manage_links
                and link.basis == ArchiveLinkBasis.REVIEWED
                and link.matter_id in visible
            ),
        )
        for link in links
    ]

    live_candidates = [
        candidate for candidate in candidates if candidate.state != OpinionCandidateState.SUPERSEDED
    ]
    candidate_rows = [
        CandidateRow(
            candidate=candidate,
            view=MatterView(candidate.matter if candidate.matter_id in visible else None),
            # The one-click file. Only where there is something to file, where
            # this reviewer could have opened it themselves, and where it is not
            # filed already.
            may_link=(
                can_manage_links
                and candidate.matter_id is not None
                and candidate.matter_id in visible
                and candidate.matter_id not in linked_matter_ids
            ),
        )
        for candidate in live_candidates
    ]

    text = getattr(binary, "text", None)
    row = getattr(binary, "search_document", None)
    letters = _letter_records(binary)
    pairings = [pairing for pairing in map(_pairing_of, letters) if pairing is not None]
    paired_visible = _visible_matter_ids(request.user, [pairing.matter_id for pairing in pairings])
    letter_records = [
        LetterRecord(
            letter=letter,
            pairing=pairing,
            paired=MatterView(
                pairing.matter
                if pairing is not None and pairing.matter_id in paired_visible
                else None
            ),
        )
        for letter, pairing in ((letter, _pairing_of(letter)) for letter in letters)
    ]
    body = _letter_text(letters, text)
    paragraphs = letter_paragraphs(binary=binary, letters=letters, text=text)
    shown = " ".join(paragraphs)
    title = (row.title if row is not None else "") or next((letter.title for letter in letters), "")

    return render(
        request,
        "legacy_import/opinion_archive_detail.html",
        {
            "binary": binary,
            "text": text,
            "row": row,
            "letter_records": letter_records,
            "letter_body": shown,
            "letter_paragraphs": paragraphs,
            "letter_excerpt": _excerpt(shown),
            "letter_body_is_long": len(shown) > EXCERPT_CHARS,
            "suggestion_rows": _suggestions(
                request.user,
                title=title,
                body=body,
                pairings=pairings,
                taken=linked_matter_ids | {candidate.matter_id for candidate in live_candidates},
                can_manage_links=can_manage_links,
            ),
            "occurrences": opinion_links.occurrences_for(binary),
            "link_rows": link_rows,
            # How many relationships exist that this reader may not be told
            # about. The page has to be able to say "there is one, and not
            # here": rendering the empty state instead would tell somebody the
            # letter is unfiled while the projection records that it is not.
            "hidden_link_count": sum(1 for row in link_rows if not row.view.visible),
            "candidate_rows": candidate_rows,
            "hidden_candidate_count": sum(
                1
                for row in candidate_rows
                if row.candidate.matter_id is not None and not row.view.visible
            ),
            # Retired proposals are shown, not hidden. "We used to think this,
            # and here is what replaced it" is often the most useful sentence
            # on the page for somebody auditing the migration.
            "superseded": [
                candidate
                for candidate in candidates
                if candidate.state == OpinionCandidateState.SUPERSEDED
            ],
            "can_manage_links": can_manage_links,
            "shared_gate_mode": shared_gate.is_shared_gate(),
            "nav_active": "haldus",
        },
    )


@login_required
@require_http_methods(["POST"])
def archive_link(request: HttpRequest, pk: Any) -> HttpResponse:
    """Add or withdraw one archive-to-Matter relationship."""
    require_archive_link_reviewer(request.user)
    binary = get_object_or_404(OpinionArchiveBinary, pk=pk)
    action = request.POST.get("action", "")
    reference = request.POST.get("viide", "").strip()
    identifier = request.POST.get("teema", "").strip()

    # Two ways in, for two different callers. A person types a reference; the
    # withdraw button beside an existing link — and the one-click file beside a
    # candidate — post the Matter's id, because a register archive row may
    # legitimately have no reference at all and a link to one must still be
    # removable.
    #
    # Both resolve inside this reviewer's own visible population. Querying
    # `Matter` directly, as this did, turns the form into an oracle: type a
    # reference you are not entitled to and the confirmation message reads its
    # title back to you.
    from app.matters.models import Matter

    population = Matter.objects.visible_to(request.user)
    matter = (
        _matter_by_id(population, identifier)
        if identifier
        else _matter_by_reference(population, reference)
    )
    if matter is None:
        # One message for "there is no such Matter" and for "there is one you
        # may not read", echoing nothing but what was typed. Distinguishing them
        # would answer the question the boundary exists to refuse. Nothing is
        # created here either: an archive file naming something is not authority
        # to open a register entry for it.
        messages.error(
            request,
            f"Teemat viitega „{reference or identifier}“ ei leitud või ei ole see selles "
            "vaates saadaval. Seos saab osutada ainult olemasolevale nähtavale teemale.",
        )
        return redirect("legacy_import:opinion_archive_detail", pk=binary.pk)

    try:
        if action == "unlink":
            opinion_links.unlink_matter(binary=binary, matter=matter, actor=request.user)
            messages.success(request, _named(matter) + " seos on eemaldatud.")
        else:
            _, created = opinion_links.link_matter(
                binary=binary,
                matter=matter,
                basis=ArchiveLinkBasis.REVIEWED,
                actor=request.user,
                note=request.POST.get("markus", "").strip()[:2000],
            )
            messages.success(
                request,
                _named(matter)
                + (" seos on lisatud." if created else " seos oli juba olemas.")
                + " See ei loo arvamust.",
            )
    except DomainError as error:
        messages.error(request, str(error))

    return redirect("legacy_import:opinion_archive_detail", pk=binary.pk)


def _named(matter: Any) -> str:
    """How a Matter is named back to the reviewer.

    Its reference when it has one, and its title when it does not: archive rows
    imported without a register reference are exactly the ones a message saying
    "Teemaga  seos on lisatud" would leave unidentifiable.

    Only ever reached with a Matter that came out of the reviewer's own visible
    population, so naming it reveals nothing they could not already read.
    """
    return f"Teemaga {matter.display_reference or matter.title[:60]}"


def _matter_by_id(population: Any, identifier: str) -> Any:
    """Resolve a Matter id posted by the interface itself. Never creates."""
    import uuid

    try:
        parsed = uuid.UUID(identifier)
    except ValueError:
        return None
    return population.filter(pk=parsed).first()


def _matter_by_reference(population: Any, reference: str) -> Any:
    """Resolve ``YYYY_N`` or ``J-YYYY-NNN`` to a Matter, or nothing. Never creates."""
    from app.matters.models import Matter

    named = Matter.reference_q(reference.replace("/", "_"))
    return None if named is None else population.filter(named).first()


@require_safe
@login_required
def archive_file(request: HttpRequest, pk: Any) -> HttpResponseBase:
    """Serve the letter's bytes to somebody entitled to read them.

    The storage key never appears in a URL and is never accepted from one. The
    route names the binary; the key is looked up from the row, so a crafted
    path cannot reach an object the archive does not own.

    Inline by default because these are PDFs and the point is reading them,
    under the same headers every other stored file gets — the allow-list, the
    `nosniff`, and the CSP that lets the page be looked at and do nothing else.
    """
    require_archive_reader(request.user)
    binary = get_object_or_404(OpinionArchiveBinary, pk=pk)
    if file_scan.is_locked_content(binary.sha256):
        return _locked_letter(request, binary)
    filename = _served_filename(binary)
    as_attachment = request.GET.get("laadi") == "alla" or not inline.may_open_inline(
        filename=filename, mime_type=binary.mime_type
    )

    content_type = (
        (binary.mime_type or "application/pdf")
        if as_attachment
        else inline.inline_mime_for(filename)
    )
    storage = evidence_storage()
    if is_head(request):
        # The same door and the same 404 for absent bytes (asked of the
        # directory entry), GET's headers from the recorded size; the letter is
        # never opened and nothing is audited as downloaded (QA-07).
        if not storage.exists(binary.storage_key):
            raise Http404("Arhiivi baiti ei ole salvestuses.")
        head = head_response(content_type=content_type, content_length=binary.size_bytes)
        return _archive_file_headers(head, filename=filename, as_attachment=as_attachment)
    try:
        handle = storage.open(binary.storage_key, "rb")
    except FileNotFoundError as error:
        # The row exists and the bytes do not. A 404 rather than a 500: this is
        # a real state — materialisation writes bytes before rows and an
        # interrupted run can leave the reverse — and `opinion_archive_search
        # verify` is where it gets counted rather than here.
        raise Http404("Arhiivi baiti ei ole salvestuses.") from error

    record_security_event(
        event_type=SecurityEventType.DOCUMENT_DOWNLOADED,
        actor=request.user,
        subject=binary,
        ip_address=client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", ""),
        # Through the shared-gate helper, like every other served file. In that
        # mode `actor` is the *persona* somebody selected, and a row naming it
        # without saying so would read as that individual having signed for real
        # correspondence. `authenticated_via` is what keeps the record honest
        # about how much identity stands behind it — and that honesty is the
        # condition on which this mode may serve the archive at all
        # (app/accounts/shared_gate.py, docs/adr/0016, 0027).
        detail=shared_gate.audit_detail(
            request,
            source="opinion_archive",
            sha256=binary.sha256,
            disposition="attachment" if as_attachment else "inline",
        ),
    )

    response = FileResponse(handle, content_type=content_type)
    return _archive_file_headers(response, filename=filename, as_attachment=as_attachment)


def _locked_letter(request: HttpRequest, binary: OpinionArchiveBinary) -> HttpResponseBase:
    """A letter the virus check holds back: no bytes, and its own page says why (docs/adr/0270).

    As `documents.views` answers for a document. A HEAD is not recorded (QA-07).
    """
    if not is_head(request):
        record_security_event(
            event_type=SecurityEventType.DOCUMENT_DOWNLOADED,
            actor=request.user,
            subject=binary,
            ip_address=client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", ""),
            succeeded=False,
            detail=shared_gate.audit_detail(
                request,
                source="opinion_archive",
                sha256=binary.sha256,
                outcome="locked_by_virus_check",
            ),
        )
        messages.error(request, file_scan.LOCKED_FILE)
    return redirect("legacy_import:opinion_archive_detail", pk=binary.pk)


def _archive_file_headers(
    response: HttpResponseBase, *, filename: str, as_attachment: bool
) -> HttpResponseBase:
    """The letter's headers, for its GET and its HEAD alike."""
    if as_attachment:
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Disposition"] = content_disposition("attachment", filename)
        return response
    return inline.apply_inline_headers(response, filename=filename)
