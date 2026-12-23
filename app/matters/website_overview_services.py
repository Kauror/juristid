"""An `Ülevaade / uudis` on koda.ee: planning, publishing, correcting and cancelling
one, including when the Teema closes.

The rules for all services are at the top of `app/matters/service_support.py`.
"""

from __future__ import annotations

from typing import Any

from django.db import IntegrityError, transaction
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.services import record_change_event
from app.core.errors import DomainError
from app.core.web_addresses import normalize_web_address
from app.matters.enums import (
    WebsiteOverviewStatus,
)
from app.matters.models import (
    WEBSITE_OVERVIEW_TITLE_MAX_LENGTH,
    WEBSITE_OVERVIEW_URL_MAX_LENGTH,
    Matter,
    MatterWebsiteOverview,
)
from app.matters.service_support import (
    _UNSET,
)

# ---------------------------------------------------------------------------
# `Ülevaade / uudis`
# ---------------------------------------------------------------------------
#
# The record, its three states and the addresses it is allowed to point at.
# Every rule here is in this module rather than on a form, because a form is
# what one browser was shown and a POST is what arrives (docs/adr/0081, as
# amended by docs/adr/0085).

#: What a refused address says. Named because three surfaces print these and the
#: tests assert on them.
#:
#: Each one says `ülevaate või uudise` rather than merely «link», because a
#: Teema page now renders three kinds of address — a `Kaasamine`'s, a
#: `Väline seisukoht`'s and this one — and a refusal that does not name its own
#: record is a refusal the reader has to locate before they can act on it.
WEBSITE_OVERVIEW_URL_NOT_A_URL = "Ülevaate või uudise link peab olema täielik veebiaadress."
WEBSITE_OVERVIEW_URL_NOT_WEB_SCHEME = (
    "Ülevaate või uudise link peab algama http:// või https:// aadressiga."
)
WEBSITE_OVERVIEW_URL_HAS_CREDENTIALS = (
    "Ülevaate või uudise link ei tohi sisaldada kasutajanime ega parooli."
)
WEBSITE_OVERVIEW_URL_TOO_LONG = (
    f"Ülevaate või uudise link on liiga pikk — kuni {WEBSITE_OVERVIEW_URL_MAX_LENGTH} tähemärki."
)
WEBSITE_OVERVIEW_NEEDS_LINK = "Avaldatud ülevaade või uudis vajab linki."
#: A publication date may be in the past, today or the future (docs/adr/0121
#: §3): a page scheduled to go up is recorded as published on its day and reads
#: `Eesolev` in Teema käik until then. ENG-004's refusal is gone.
WEBSITE_OVERVIEW_ALREADY_PUBLISHED = (
    "See ülevaade või uudis on juba avaldatud. Linki ja kuupäeva saab parandada."
)
WEBSITE_OVERVIEW_CANCELLED_IS_FINAL = (
    "Tühistatud ülevaadet või uudist ei saa enam avaldada ega muuta. Lisa uus ülevaade / uudis."
)
WEBSITE_OVERVIEW_PUBLISHED_IS_NOT_CANCELLABLE = (
    "Avaldatud ülevaadet või uudist ei saa tühistada — see on juba avaldatud. "
    "Paranda link või kuupäev."
)
WEBSITE_OVERVIEW_NOT_PUBLISHED = (
    "Seda ülevaadet või uudist ei ole avaldatud, seega ei ole linki ega kuupäeva parandada."
)
WEBSITE_OVERVIEW_CONFLICT = (
    "Seda ülevaadet või uudist on vahepeal mujal muudetud. "
    "Värskenda lehte ja vaata, mis seal nüüd kirjas on."
)
WEBSITE_OVERVIEW_ADDRESS_TAKEN = (
    "Selle aadressiga ülevaade või uudis on sellel teemal juba kirjas. "
    "Sama lehte ei salvestata kaks korda."
)
#: The one uniqueness rule on this table: one live published row per address
#: per Matter (`MatterWebsiteOverview.Meta`, docs/adr/0081).
WEBSITE_OVERVIEW_ADDRESS_CONSTRAINT = "matters_website_overview_one_row_per_published_link"


def _save_published_address(locked: MatterWebsiteOverview, *, update_fields: list[str]) -> None:
    """Save a row that now holds a published address, or refuse the address.

    One live published row per address on a Matter is a deliberate rule
    (docs/adr/0081). It is asked twice. First as a question, under the lock the
    caller holds, so the ordinary case — a second tab, a double submit, a
    correction onto an address another row already holds — gets a sentence
    beside what was typed. Then by the database, inside a savepoint, because a
    question asked before a write races whatever commits in between: the
    constraint is the last line, and its refusal is turned into the same
    sentence rather than a 500 out of an aborted transaction (ENG-025, the
    pattern `record_procedural_link` uses).

    A row taken off the file holds no address (docs/adr/0102): it is excluded
    here and by the constraint, so recording a removed page again works.
    """
    taken = (
        MatterWebsiteOverview.objects.live()
        .filter(
            matter_id=locked.matter_id,
            status=WebsiteOverviewStatus.PUBLISHED,
            url=locked.url,
        )
        .exclude(pk=locked.pk)
        .exists()
    )
    if taken:
        raise DomainError(WEBSITE_OVERVIEW_ADDRESS_TAKEN)
    try:
        with transaction.atomic():
            locked.save(update_fields=update_fields)
    except IntegrityError as error:
        if WEBSITE_OVERVIEW_ADDRESS_CONSTRAINT in str(error):
            raise DomainError(WEBSITE_OVERVIEW_ADDRESS_TAKEN) from error
        raise


def normalize_overview_news_url(value: str | None) -> str:
    """Trim it, allow it to be empty, and refuse anything that is not a public web address.

    The one door every writer of `MatterWebsiteOverview.url` passes through, so
    it is where the column's own width is enforced and where the safety rule
    lives.

    **No host allow-list**, and that is docs/adr/0085 §2 replacing
    docs/adr/0081 §3. The record used to be `Kodulehe ülevaade` — a page on
    koda.ee and nothing else — and the boundary was a parsed host equal to
    `koda.ee` or ending in `.koda.ee`. It is now `Ülevaade / uudis`: the same
    write-up may appear on koda.ee, in a trade paper, on a partner
    organisation's site or in a ministry's news feed, and the set of those is
    not a list anybody can maintain. A boundary that cannot be maintained is a
    boundary that gets widened by whoever needs it widened, one host at a time,
    which is worse than not having one.

    Nothing is given up by that, because the boundary was never load-bearing for
    access: this address is not fetched, not crawled and not resolved anywhere
    on the server. It is rendered as one labelled link in a new tab with
    `rel="noopener noreferrer"`, exactly as `Väline seisukoht`'s address already
    is (docs/adr/0084 §3), and the rules that actually protect the reader are
    the ones kept below.

    **What is kept.** `http` and `https` only — `javascript:` and `data:` are
    script delivery dressed as an address and `file:` and `ftp:` point somewhere
    the reader's browser cannot usefully follow. A **parsed host**, never a
    substring, so `https://user:pw@/path` — a non-empty authority with no host
    at all — is refused. Userinfo is refused outright rather than merely
    ignored: there is no published page behind `user:pw@`, and a credential on
    the file is a credential in an audit payload, on a rendered page and in
    everybody's browser history (red-team finding F-2).

    **Refused, never truncated**, for the reason `normalize_engagement_url`
    gives: a link cut off at a thousand characters is a link that no longer
    resolves, and a stored pointer that is quietly wrong is worse than a refusal
    naming the row (finding F-1).

    **Nothing here says the page is still there.** No request is made, and a
    saved address is a record of what somebody stated, not a claim that it
    resolves today — an overview published in 2019 whose site has since been
    rebuilt is still a true record of what the Chamber did.

    An empty value is returned as an empty string rather than refused. Whether
    emptiness is allowed is a question about the *state* the record is in — a
    plan legitimately has no address — and that question is answered by
    `publish_website_overview`, which is the only caller that requires one.
    """
    return normalize_web_address(
        value,
        max_length=WEBSITE_OVERVIEW_URL_MAX_LENGTH,
        reject_credentials=True,
        not_a_url=WEBSITE_OVERVIEW_URL_NOT_A_URL,
        not_web_scheme=WEBSITE_OVERVIEW_URL_NOT_WEB_SCHEME,
        has_credentials=WEBSITE_OVERVIEW_URL_HAS_CREDENTIALS,
        too_long=WEBSITE_OVERVIEW_URL_TOO_LONG,
    )


WEBSITE_OVERVIEW_TITLE_TOO_LONG = (
    f"Pealkiri on liiga pikk — kuni {WEBSITE_OVERVIEW_TITLE_MAX_LENGTH} tähemärki."
)


def normalize_overview_title(value: Any) -> str:
    """A published page's `Pealkiri`: trimmed, optional, bounded.

    Never required — a write-up whose name nobody typed is still a write-up, and
    demanding one would make the commonest save slower for a field that only
    helps once a file has two (AGENTS.md, docs/adr/0127 §1). Refused rather than
    truncated past the column's width, for `normalize_procedural_link_label`'s
    reason: a title cut off mid-word says something its author did not write.
    """
    title = str(value or "").strip()
    if len(title) > WEBSITE_OVERVIEW_TITLE_MAX_LENGTH:
        raise DomainError(WEBSITE_OVERVIEW_TITLE_TOO_LONG)
    return title


class WebsiteOverviewConflict(DomainError):
    """The overview changed elsewhere between rendering this form and saving it.

    Carries the row as it now stands, because a conflict a person cannot see the
    other side of is a conflict they cannot resolve — deliberately the same
    shape as :class:`PersonalNoteConflict` and :class:`EntryEditConflict`.
    """

    def __init__(self, current: MatterWebsiteOverview) -> None:
        super().__init__(WEBSITE_OVERVIEW_CONFLICT)
        self.current = current


def website_overview_revision(record: MatterWebsiteOverview) -> str:
    """Which version of an overview a rendered form was filled from.

    ``updated_at``, rather than a column of its own — the token
    `personal_note_revision` and `entry_revision_token` use, for the reasons
    they give: `auto_now` sets it on every write, PostgreSQL stores it to the
    microsecond so two saves cannot share one, and having it costs no migration.

    The *status* would not do, and neither would a counter. Two corrections to
    one published address leave the status where it was, and a token that did
    not move between them would accept the second form as current when it is one
    write behind.

    Delegates to the record's own property rather than computing the string
    again: a template renders the token too, and two spellings of one value is
    one spelling away from a form that can never be saved.
    """
    return record.revision_token


def _locked_website_overview(
    overview: MatterWebsiteOverview, expected_revision: str | None
) -> MatterWebsiteOverview:
    """The row as it actually is, with the stale-form question already asked.

    `no_key=True` for the reason `app/matters/locks.py` gives for every lock in
    this module: these transactions go on to insert a `ChangeEvent`, and a plain
    `FOR UPDATE` on a row other writers reference is how the two deadlock cycles
    in this codebase were built.

    The revision is compared **after** the lock, so the version compared against
    is the one that is committed rather than the one that was on screen, and
    **before** anything is decided, so a refusal leaves nothing behind.
    """
    locked = MatterWebsiteOverview.objects.select_for_update(no_key=True).get(pk=overview.pk)
    if expected_revision is not None and website_overview_revision(locked) != expected_revision:
        raise WebsiteOverviewConflict(locked)
    return locked


@transaction.atomic
def plan_website_overview(
    *, matter: Matter, actor: Any = None, kind: str = ""
) -> MatterWebsiteOverview:
    """Record that this Matter is owed an overview or a news item.

    No address, no date, and no title. The record's whole content is *that the
    write-up is owed*, and asking for anything else at this moment would be
    asking a question nobody can answer yet — the page does not exist. A title
    invented here would be a title nobody chose, and it would sit beside the
    real one the day the page is published (docs/adr/0081 §1).

    **No kind is asked for either**, and that is docs/adr/0085 §1: an overview
    Koda writes about itself and a news item written about the file are one
    publication activity, and the one thing that tells a reader which they are
    looking at is the address — which a plan does not have yet and a published
    row prints as a link.

    Writes no `Entry`. One action must not become two records that can disagree,
    which is `add_engagement`'s rule and is this one's for the same reason.

    Takes no closed-Matter guard itself, deliberately: the leaf is where the row
    is created, and the rule «a closed file accepts no new business content» is
    stated where a *person* writes, in `app.matters.workspace`. That is the same
    split `add_engagement` and `record_engagement` keep, and it is what leaves
    room for a later reviewed import to file the history of an archived Matter
    without the rule having to be weakened (R2-02).
    """
    overview = MatterWebsiteOverview.objects.create(
        matter=matter,
        status=WebsiteOverviewStatus.PLANNED,
        # `Ülevaade` or `Uudis` where the person said which (docs/adr/0142 §C).
        kind=kind or "",
        created_by=actor,
        status_changed_at=timezone.now(),
    )
    record_change_event(
        event_type=ChangeEventType.WEBSITE_OVERVIEW_PLANNED,
        matter=matter,
        actor=actor,
        obj=overview,
        payload={"status": overview.status, "kind": overview.kind},
    )
    return overview


def _publication_values(url: Any, published_on: Any) -> tuple[str, Any]:
    """The one thing a publication needs, and the one it may not know.

    **The address is required and the date is not**, which is docs/adr/0089 §8
    replacing docs/adr/0081 §2. A page is published because it is up somewhere a
    reader can open it; whether anybody wrote down the day it went up is a
    second fact, frequently unknown, and refusing the save over it was making
    people answer «today» to a question they had not checked. `None` is stored
    as `NULL` and read as *unknown* — never as today, never as the day the row
    was created, and never as a sentinel date.

    The address rule is unchanged and is still the one that carries the safety
    half: a value that is not a public `http(s)` address is refused here in the
    words it is refused in everywhere.
    """
    clean_url = normalize_overview_news_url(url)
    if not clean_url:
        raise DomainError(WEBSITE_OVERVIEW_NEEDS_LINK)
    return clean_url, published_on


@transaction.atomic
def publish_website_overview(
    *,
    overview: MatterWebsiteOverview,
    url: Any,
    published_on: Any,
    actor: Any = None,
    expected_revision: str | None = None,
    title: Any = "",
    kind: str | None = None,
) -> MatterWebsiteOverview:
    """`Plaanis` → `Avaldatud`: the page exists, and this is where it is.

    ``kind`` sets `Ülevaade` / `Uudis` (docs/adr/0142 §C); ``None`` keeps the
    record's own.

    ``title`` is the page's optional `Pealkiri` (docs/adr/0127 §1), stored as
    the person typed it, trimmed, or empty.

    The one transition that gives a record an address. It requires a public
    `http(s)` link and **nothing else**, and it refuses every other starting
    state by name: an overview or news item that is already published is
    corrected rather than published again (`correct_website_overview_link`), and
    a cancelled one is terminal — the honest record of a plan that came back is
    a new plan, not a resurrected one (docs/adr/0081 §1).

    **`published_on` is optional and may be `None`**, which is stored as `NULL`
    and means *the day is unknown* (docs/adr/0089 §8). It is not defaulted here,
    not defaulted in the form and not defaulted in the browser.

    **The date is the caller's and is never invented here.** `published_at`
    below is a different fact — the moment somebody wrote the publication down —
    and deriving one from the other would put a day on the file that nobody
    chose. That is the whole of docs/adr/0078 §2 and it is why the audit payload
    carries `None` rather than a timestamp when the day is not known.

    The status is read **from the locked row**, not from the instance the caller
    arrived with: two tabs both showing the same plan, both pressing `Avalda`,
    would otherwise both find it planned and both publish it. Whichever
    transaction takes the row first wins and the other is told what the record
    now says.
    """
    locked = _locked_website_overview(overview, expected_revision)
    if locked.status == WebsiteOverviewStatus.PUBLISHED:
        raise DomainError(WEBSITE_OVERVIEW_ALREADY_PUBLISHED)
    if locked.status == WebsiteOverviewStatus.CANCELLED:
        raise DomainError(WEBSITE_OVERVIEW_CANCELLED_IS_FINAL)

    clean_url, day = _publication_values(url, published_on)
    clean_title = normalize_overview_title(title)
    now = timezone.now()
    locked.status = WebsiteOverviewStatus.PUBLISHED
    locked.url = clean_url
    locked.published_on = day
    locked.title = clean_title
    if kind is not None:
        locked.kind = kind
    locked.published_by = actor
    locked.published_at = now
    locked.status_changed_at = now
    _save_published_address(
        locked,
        update_fields=[
            "status",
            "url",
            "published_on",
            "title",
            "kind",
            "published_by",
            "published_at",
            "status_changed_at",
            "updated_at",
        ],
    )
    record_change_event(
        event_type=ChangeEventType.WEBSITE_OVERVIEW_PUBLISHED,
        matter=locked.matter,
        actor=actor,
        obj=locked,
        # The page's name, where it has one, so `Kõik muudatused` says *which*
        # write-up went up rather than only that one did (docs/adr/0127 §1).
        summary=clean_title[:200],
        payload={
            "status": locked.status,
            # The address itself, because it is the whole content of this record
            # and a history saying only «a link was recorded» could not answer
            # «which». It is a public page: `normalize_overview_news_url` has
            # already refused any address carrying credentials.
            "url": locked.url,
            # `None` where the day is not known, rather than an invented one.
            # An audit payload is the last place a guessed business date should
            # appear: it is what a later reader reconstructs the record from
            # (docs/adr/0089 §8, §11).
            "published_on": (
                locked.published_on.isoformat() if locked.published_on is not None else None
            ),
            "title": locked.title,
            "kind": locked.kind,
        },
    )
    # Keep the caller's instance consistent with what was written, as
    # `edit_entry` does: several callers go on reading the object they passed.
    overview.status = locked.status
    overview.url = locked.url
    overview.published_on = locked.published_on
    overview.title = locked.title
    overview.kind = locked.kind
    overview.published_at = locked.published_at
    return locked


@transaction.atomic
def correct_website_overview_link(
    *,
    overview: MatterWebsiteOverview,
    url: Any,
    published_on: Any,
    actor: Any = None,
    expected_revision: str | None = None,
    title: Any = _UNSET,
) -> MatterWebsiteOverview:
    """`Avaldatud` → `Avaldatud`: the address, the day or the name was wrong, and is now right.

    ``title`` left out means *not asked about*: the stored `Pealkiri` stays as
    it is, which is what every caller from before docs/adr/0127 relies on. Given,
    it is the person's answer, and an empty one clears the name.

    **Clearing the day is a correction like any other.** Since docs/adr/0089 §8
    a published row may carry no publication date, so somebody who realises the
    date on the file was a guess can empty the box and the row stays exactly
    what it was: a publication, at an address, whose day is unknown. It does not
    become planned, it does not become cancelled, its address does not stop
    being valid and the date does not come back on the next save.

    A correction, not a second publication. `published_at` and `published_by`
    stay exactly as they were — they record who wrote the publication down and
    when, which a typo discovered in March does not change — and the event is
    its own type so the history can say which of the two happened.

    **Allowed on a closed Matter, and that is the point.** Closure means no new
    business content: no new plan, no publication of one, no cancellation, each
    refused by `lock_open_matter_for_business_write` on its own route. It has
    never meant that a link recorded wrongly must stay wrong, and this function
    deliberately does not so much as read `is_open` — the same rule, and the same
    reasoning, as `edit_entry` (docs/adr/0075 §12, docs/adr/0081 §5).

    Refuses anything that is not already published, read from the locked row.
    That is what stops this route being a way to publish a planned overview on a
    closed Matter: the transition that *creates* a publication is the guarded
    one, and this one can only move an address that already exists.

    Says nothing when nothing changed, like `update_engagement` — but the
    revision is compared first, because a stale form that happens to carry the
    values the other writer saved has still been overtaken, and answering it with
    a silent success would teach the person that their copy was current.
    """
    locked = _locked_website_overview(overview, expected_revision)
    if locked.status != WebsiteOverviewStatus.PUBLISHED:
        raise DomainError(
            WEBSITE_OVERVIEW_CANCELLED_IS_FINAL
            if locked.status == WebsiteOverviewStatus.CANCELLED
            else WEBSITE_OVERVIEW_NOT_PUBLISHED
        )

    clean_url, day = _publication_values(url, published_on)
    clean_title = locked.title if title is _UNSET else normalize_overview_title(title)
    if clean_url == locked.url and day == locked.published_on and clean_title == locked.title:
        return locked
    payload: dict[str, Any] = {"fields": []}
    if clean_url != locked.url:
        payload["fields"].append("url")
        payload["url_from"] = locked.url
        payload["url_to"] = clean_url
    if day != locked.published_on:
        payload["fields"].append("published_on")
        payload["published_on_from"] = (
            locked.published_on.isoformat() if locked.published_on else None
        )
        # `None` when the correction is somebody *clearing* a date they now know
        # they do not know — which is an ordinary correction since
        # docs/adr/0089 §8, and the one the lawyer feedback asked for by name. A
        # cleared date does not spring back to today on the next save, because
        # nothing anywhere supplies one.
        payload["published_on_to"] = day.isoformat() if day is not None else None
    if clean_title != locked.title:
        payload["fields"].append("title")
        payload["title_from"] = locked.title
        payload["title_to"] = clean_title

    locked.url = clean_url
    locked.published_on = day
    locked.title = clean_title
    _save_published_address(locked, update_fields=["url", "published_on", "title", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.WEBSITE_OVERVIEW_LINK_CORRECTED,
        matter=locked.matter,
        actor=actor,
        obj=locked,
        summary=locked.title[:200],
        payload=payload,
    )
    overview.url = locked.url
    overview.published_on = locked.published_on
    overview.title = locked.title
    return locked


def _cancel_one_website_overview(
    overview: MatterWebsiteOverview,
    *,
    actor: Any,
    reason: str,
    provenance: dict[str, Any] | None = None,
) -> MatterWebsiteOverview:
    """Write the cancellation. The caller has already locked the row and checked it.

    ``reason`` is a short machine word in the audit payload — ``"manual"`` or
    ``"matter_closed"`` — and not free text somebody typed. It is there so the
    history can distinguish a lawyer dropping one plan from a closure dropping
    every plan on the file, which are two different facts that produce the same
    row (docs/adr/0081 §5).
    """
    now = timezone.now()
    overview.status = WebsiteOverviewStatus.CANCELLED
    overview.cancelled_at = now
    overview.status_changed_at = now
    overview.save(update_fields=["status", "cancelled_at", "status_changed_at", "updated_at"])
    record_change_event(
        event_type=ChangeEventType.WEBSITE_OVERVIEW_CANCELLED,
        matter=overview.matter,
        actor=actor,
        obj=overview,
        payload={
            "status": overview.status,
            "reason": reason,
            **({"provenance": provenance} if provenance else {}),
        },
    )
    return overview


@transaction.atomic
def cancel_website_overview(
    *,
    overview: MatterWebsiteOverview,
    actor: Any = None,
    expected_revision: str | None = None,
) -> MatterWebsiteOverview:
    """`Plaanis` → `Tühistatud`: the write-up is not going to happen.

    Nothing is deleted when a plan changes. A dropped intention is what the
    department decided at the time, and quietly removing the row is how a reader
    concludes nobody ever recorded anything — the rule `FactStatus` was written
    for (Stage-2G brief 5, 33).

    **`Avaldatud` → `Tühistatud` is refused**, and not for want of a state to
    move to. The page is up: a record claiming it was never published would be
    the file disagreeing with the world, and the honest correction to an
    overview or news item that was taken down is a decision this product has not
    been asked to make (docs/adr/0081 §1, unchanged by docs/adr/0085).
    Cancelling an already-cancelled one is refused for the ordinary reason — it
    would write a second cancellation event for an act that happened once.
    """
    locked = _locked_website_overview(overview, expected_revision)
    if locked.status == WebsiteOverviewStatus.PUBLISHED:
        raise DomainError(WEBSITE_OVERVIEW_PUBLISHED_IS_NOT_CANCELLABLE)
    if locked.status == WebsiteOverviewStatus.CANCELLED:
        raise DomainError(WEBSITE_OVERVIEW_CANCELLED_IS_FINAL)
    cancelled = _cancel_one_website_overview(locked, actor=actor, reason="manual")
    overview.status = cancelled.status
    overview.cancelled_at = cancelled.cancelled_at
    return cancelled


def cancel_planned_website_overviews_for_closure(
    *,
    matter: Matter,
    actor: Any = None,
    provenance: dict[str, Any] | None = None,
) -> list[MatterWebsiteOverview]:
    """Every plan this Matter still owed, dropped with the file that owed it.

    Called from inside `close_matter`, in its transaction and under its lock, so
    a closure either shuts the Matter *and* cancels its plans or does neither.
    A closed file that still says «an ülevaade / uudis is owed» would be an
    instruction nobody can act on: every route that could publish or cancel one
    refuses a closed Matter, so the plan would sit there permanently owed
    (docs/adr/0081 §5).

    **Closure is never blocked by them.** There is no precondition here and no
    refusal: the plans are cancelled, each with its own auditable event naming
    the closure as the reason, and closing a Matter carrying ten of them is the
    same gesture as closing one carrying none.

    Published overviews are untouched. They are a record of pages that exist.
    """
    planned = (
        MatterWebsiteOverview.objects.select_for_update(no_key=True)
        # A plan taken off the file with «Kustuta» is on no surface and owes
        # nothing: it is neither counted at closure nor cancelled by it
        # (QA-WORKFLOW-01, `app.matters.closure_work`).
        .live()
        .filter(matter=matter, status=WebsiteOverviewStatus.PLANNED)
        .order_by("created_at", "id")
    )
    return [
        _cancel_one_website_overview(
            overview, actor=actor, reason="matter_closed", provenance=provenance
        )
        for overview in planned
    ]
