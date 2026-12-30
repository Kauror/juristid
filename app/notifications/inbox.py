"""«Teavitused» — one inbox, read by the bell, Minu asjad and `/teavitused/` (docs/adr/0198 §6).

Three sources, each through its own authorization and its own rules, and
nothing else:

1. the reader's live `DeadlineNotification` rows — not retired, not hidden,
   not a «Teadmiseks» row the reader has marked read, re-validated against
   their source *as the reader* (`deadlines.live_q`), and shown as the
   reader's preferences currently say;
2. open «Kontrolli jõustumist» checks (ADR 0188): the reader's own, and — for
   `department.view_management` — the ones on Teemad nobody is responsible
   for, less those this reader has marked read (a personal receipt; the check
   stays open for everybody else — ADR 0188 amendment 2026-11-02);
3. unread «Uus asi» receipts (ADR 0051 unchanged: personal, acknowledged only
   by its own POST);
4. the reader's own «Lisa meeldetuletus» reminders whose day has come
   (`app.notifications.personal`, owner 2026-11-16), a colleague's «Vaata üle»,
   and what a colleague did on the reader's Teema — «Arvamus registreeritud»,
   «Teema suletud» (`app.notifications.colleague_acts`, owner 2026-12-22);
5. «Registris uus dokument»: the register watch found something new on a Teema
   the reader owns, and it still waits (`app.register_watch.notices`,
   docs/adr/0217 §6);
6. «Uued eelnõud registrites»: the nightly sweep put drafts that are not a
   Teema yet on the «Uued eelnõud» list, for the department head (or everyone,
   once opened) (`app.register_watch.candidate_notices`, docs/adr/0218 §7).

:func:`inbox_for` lists them and :func:`inbox_count` counts the same
populations — each source's own queryset, counted together in one statement
(:func:`count_together`, PERF-09) — so the bell, the Minu asjad block and the
list page agree by construction.

**What "in the inbox" means (UI-01, November 2026).** The inbox is what is
*still awaiting this reader's attention*: an item they have not read, that has
not been resolved by the system, and that is not put off. The bell counts it,
the Minu asjad block lists it, and the panel and `/teavitused/` draw it as
unread. Reading any item — a «Vajab tegevust» deadline notice included — takes
it out of all of them at once; its history stays in the panel and on
`/teavitused/` (`app.notifications.feed`). Reading is never doing the work:
the deadline, the current step and the Teema are untouched, and the Teema's
own lists still show the date (docs/adr/0198 §7).

**Order.** By date — the deadline for a deadline notice and a commencement
check, the day of the hand-over for «Uus asi» — so the most urgent (an overdue
day) comes first; on the same date «Vajab tegevust» before «Teadmiseks»; then
the Teema title. The list page shows the two kinds as two sections in that
same order; unowned commencement checks get a section of their own, as before.

**Never a colleague's.** Every function takes the signed-in user and reads
``recipient=user`` / the user's own desk. Minu asjad calls it only in its
``is_self`` branch, so `/inimesed/<id>/asjad/` never queries it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from django.core.exceptions import EmptyResultSet
from django.db import connection
from django.db.models import QuerySet
from django.urls import reverse
from django.utils import timezone

from app.core.authorization import may_read_business_content, may_view_department_management
from app.core.dates import format_estonian_date
from app.notifications import selectors as commencement
from app.notifications.categories import CATEGORIES, ESCALATION_KEY
from app.notifications.deadlines import live_q, outstanding
from app.notifications.enums import NotificationKind, NotificationPurpose
from app.notifications.models import DeadlineNotification
from app.notifications.preferences import Choices, choices_for

ACTION = NotificationKind.ACTION.value
INFO = NotificationKind.INFO.value

TYPE_DEADLINE = "deadline"
TYPE_COMMENCEMENT = "commencement"
TYPE_ASSIGNMENT = "assignment"
TYPE_PERSONAL = "personal"
TYPE_REGISTER = "register"
TYPE_CANDIDATES = "candidates"
TYPE_REGISTER_ALERT = "register_alert"

#: Where an item is listed on `/teavitused/`.
SECTION_ACTION = "action"
SECTION_INFO = "info"
SECTION_UNOWNED = "unowned"

KIND_LABELS = {ACTION: NotificationKind.ACTION.label, INFO: NotificationKind.INFO.label}

#: The tie-break between sources at the same moment, for a stable newest-first
#: order and a keyset cursor (`app.notifications.feed`).
TYPE_RANK = {
    TYPE_DEADLINE: 0,
    TYPE_COMMENCEMENT: 1,
    TYPE_ASSIGNMENT: 2,
    TYPE_PERSONAL: 3,
    TYPE_REGISTER: 4,
    TYPE_CANDIDATES: 5,
    TYPE_REGISTER_ALERT: 6,
}

#: The one state vocabulary the panel, the page and the block draw.
STATE_UNREAD = "unread"
STATE_READ = "read"
#: Done by the system rather than by the reader — the work was done, the date
#: moved, the file handed on — or no longer this reader's to see.
STATE_RESOLVED = "resolved"


@dataclass(frozen=True)
class InboxItem:
    type: str
    kind: str
    title: str
    label: str
    date: date
    date_label: str
    url: str
    is_unread: bool
    pk: Any
    section: str
    can_read: bool = False
    #: The commencement row the existing answer forms render (ADR 0188).
    reminder: Any = None
    #: The reader's own «Lisa meeldetuletus», which «Muuda» and «Kustuta» are offered on.
    own_reminder: Any = None
    #: Extra context words: who is responsible, for a management notice.
    note: str = ""
    sort_title: str = field(default="", compare=False)
    #: When the item arrived: the row's creation. Orders the panel newest first.
    at: datetime | None = field(default=None, compare=False)
    state: str = STATE_UNREAD
    #: «Märgi lugemata» is offered: the reader's own read state can be undone
    #: and the item would then be back in their inbox.
    can_unread: bool = False
    #: «Lükka edasi» (a commencement check, ADR 0188 amendment 2026-11-02).
    can_defer: bool = False
    #: «Uus asi» opens through its own acknowledging POST (ADR 0051).
    opens_by_post: bool = False
    #: The Teema it is about: what the Minu asjad row's «!» marker groups by.
    matter_id: Any = field(default=None, compare=False)

    @property
    def kind_label(self) -> str:
        return KIND_LABELS[self.kind]

    @property
    def rank(self) -> int:
        return TYPE_RANK[self.type]

    @property
    def sort_key(self) -> tuple[Any, ...]:
        return (
            self.date,
            0 if self.kind == ACTION else 1,
            self.sort_title or self.title,
            str(self.pk),
        )

    @property
    def has_menu(self) -> bool:
        return self.can_read or self.can_unread or self.can_defer or bool(self.own_reminder)

    def _route(self, verb: str) -> str:
        name, key = _ROUTES[(self.type, verb)]
        return reverse(name, kwargs={key: self.pk})

    @property
    def read_url(self) -> str:
        return self._route("read")

    @property
    def unread_url(self) -> str:
        return self._route("unread")

    @property
    def defer_url(self) -> str:
        return self._route("defer")


#: The reader's own POST for each answer on each kind of item.
_ROUTES: dict[tuple[str, str], tuple[str, str]] = {
    (TYPE_DEADLINE, "read"): ("notifications:read", "notification_id"),
    (TYPE_DEADLINE, "unread"): ("notifications:unread", "notification_id"),
    (TYPE_COMMENCEMENT, "read"): ("notifications:reminder_read", "pk"),
    (TYPE_COMMENCEMENT, "unread"): ("notifications:reminder_unread", "pk"),
    (TYPE_COMMENCEMENT, "defer"): ("notifications:defer", "pk"),
    (TYPE_ASSIGNMENT, "read"): ("notifications:assignment_read", "notice_id"),
    (TYPE_ASSIGNMENT, "unread"): ("notifications:assignment_unread", "notice_id"),
    (TYPE_PERSONAL, "read"): ("notifications:personal_read", "pk"),
    (TYPE_PERSONAL, "unread"): ("notifications:personal_unread", "pk"),
    (TYPE_REGISTER, "read"): ("notifications:register_read", "pk"),
    (TYPE_REGISTER, "unread"): ("notifications:register_unread", "pk"),
    (TYPE_CANDIDATES, "read"): ("notifications:candidates_read", "pk"),
    (TYPE_CANDIDATES, "unread"): ("notifications:candidates_unread", "pk"),
    (TYPE_REGISTER_ALERT, "read"): ("notifications:register_alert_read", "pk"),
    (TYPE_REGISTER_ALERT, "unread"): ("notifications:register_alert_unread", "pk"),
}


def _today(today: date | None) -> date:
    return today or timezone.localdate()


def _signed_in(user: Any) -> bool:
    return bool(getattr(user, "is_authenticated", False)) and getattr(user, "pk", None) is not None


def _when(source_date: date, today: date) -> str:
    """How far off the date is, in words — never a verdict about what happened on it."""
    days = (source_date - today).days
    if days == 0:
        return "täna"
    if days == 1:
        return "homme"
    if days > 1:
        return f"{days} päeva pärast"
    if days == -1:
        return "eile"
    return f"{-days} päeva tagasi"


def live_deadline_rows(
    user: Any, today: date | None = None, *, choices: Choices | None = None
) -> QuerySet[DeadlineNotification]:
    """The reader's own deadline rows that still describe their source, read or not.

    Not retired, not hidden, re-validated against the source as the reader and
    shown as their preferences say. The rows a «Märgi lugemata» may return to
    the inbox are exactly these.
    """
    if not _signed_in(user) or not may_read_business_content(user):
        return DeadlineNotification.objects.none()
    day = _today(today)
    chosen = choices if choices is not None else choices_for(user)
    return (
        outstanding()
        .filter(recipient=user, dismissed_at__isnull=True)
        .filter(
            live_q(user, day, choices=chosen, holds_management=may_view_department_management(user))
        )
    )


def deadline_rows(
    user: Any, today: date | None = None, *, choices: Choices | None = None
) -> QuerySet[DeadlineNotification]:
    """The reader's own unread live deadline rows — the population the list and the count read.

    «Märgi loetuks» is the reader saying «seen», on a «Teadmiseks» and a
    «Vajab tegevust» row alike (UI-01): the row leaves the bell, the block and
    the inbox sections, and stays in the history. Each interval is its own row,
    so reading the seven-day notice leaves the three-day one owed.
    """
    return live_deadline_rows(user, today, choices=choices).filter(read_at__isnull=True)


def responsible_names(rows: list[DeadlineNotification]) -> dict[Any, str]:
    """Who is responsible for each escalated source, by the category's own rule.

    For a step that is the step's active `responsible`, else the Matter's owner
    (owner decision D2) — `Category.state`, the rule the generator reads. Two
    statements per category at most and one for the people, however many rows.
    """
    from app.accounts.models import User

    by_category: dict[str, list[Any]] = {}
    for row in rows:
        if row.purpose == NotificationPurpose.ESCALATION:
            by_category.setdefault(row.category, []).append(row.source_id)
    responsible: dict[Any, Any] = {}
    for key, ids in by_category.items():
        for source_id, state in CATEGORIES[key].state(ids).items():
            responsible[source_id] = state.responsible_id
    people = dict(
        User.objects.filter(
            pk__in={pk for pk in responsible.values() if pk}, is_active=True
        ).values_list("pk", "display_name")
    )
    return {
        source_id: people.get(person, "") if person else ""
        for source_id, person in responsible.items()
    }


def deadline_item(
    row: DeadlineNotification,
    today: date,
    names: dict[Any, str],
    *,
    state: str = STATE_UNREAD,
    can_unread: bool = False,
) -> InboxItem:
    """One deadline row as an item, in the state the caller has decided it is in."""
    category = CATEGORIES[row.category]
    matter = row.matter
    if row.purpose == NotificationPurpose.ESCALATION:
        label = category.escalation_label
        name = names.get(row.source_id, "")
        note = f"Vastutaja {name}" if name else "Vastutaja puudub"
    elif row.purpose == NotificationPurpose.ADVANCE:
        label = category.advance_label
        note = ""
    else:
        label = category.on_day_label
        note = ""
    date_label = (
        f"{category.date_label} {format_estonian_date(row.source_date)} · "
        f"{_when(row.source_date, today)}"
    )
    return InboxItem(
        type=TYPE_DEADLINE,
        kind=row.kind,
        title=matter.title,
        label=label,
        date=row.source_date,
        date_label=date_label,
        url=reverse("matters:matter_detail", kwargs={"pk": matter.pk}) + category.anchor,
        is_unread=state == STATE_UNREAD,
        pk=row.pk,
        section=SECTION_ACTION if row.kind == ACTION else SECTION_INFO,
        can_read=state == STATE_UNREAD,
        note=note,
        at=row.created_at,
        state=state,
        can_unread=can_unread,
        matter_id=row.matter_id,
    )


def commencement_item(
    row: Any, *, section: str = SECTION_ACTION, state: str = STATE_UNREAD, can_unread: bool = False
) -> InboxItem:
    """One «Kontrolli jõustumist» row (`selectors.ReminderRow`) as an item."""
    unread = state == STATE_UNREAD
    return InboxItem(
        type=TYPE_COMMENCEMENT,
        kind=ACTION,
        title=row.matter_title,
        label=commencement.CHECK_LABEL,
        date=row.reminder.source_date,
        date_label=f"Jõustumise kuupäev {row.date_label} · {row.stage_label}",
        url=row.matter_url,
        is_unread=unread,
        pk=row.pk,
        section=section,
        can_read=unread,
        reminder=row,
        at=row.reminder.created_at,
        state=state,
        can_unread=can_unread,
        can_defer=unread,
        matter_id=row.reminder.effective_date.matter_id,
    )


def _commencement_items(user: Any, today: date) -> list[InboxItem]:
    rows = [(row, SECTION_ACTION) for row in commencement.open_reminders_for(user, today=today)]
    rows += [
        (row, SECTION_UNOWNED)
        for row in commencement.department_unowned_reminders(user, today=today, unread_only=True)
    ]
    return [commencement_item(row, section=section) for row, section in rows]


def _assignment_queryset(user: Any) -> QuerySet[Any]:
    from app.matters.person_work import unread_assignment_notice_queryset

    return unread_assignment_notice_queryset(user)


#: The label of an «Uus asi» item, once.
ASSIGNMENT_LABEL = "Uus asi"


def assignment_item(
    notice: Any, *, state: str = STATE_UNREAD, can_unread: bool = False
) -> InboxItem:
    """One «Uus asi» receipt as an item.

    Unread, its title is the acknowledging POST (ADR 0051: opening it from
    here is the receipt). Read or retired, it is an ordinary link to the
    Teema, because there is nothing left to acknowledge.
    """
    day = timezone.localdate(notice.created_at)
    unread = state == STATE_UNREAD
    if unread:
        url = reverse("matters:open_assignment_notice", kwargs={"notice_id": notice.pk})
    else:
        url = reverse("matters:matter_detail", kwargs={"pk": notice.matter_id})
    return InboxItem(
        type=TYPE_ASSIGNMENT,
        kind=ACTION,
        title=notice.matter.title,
        label=ASSIGNMENT_LABEL,
        date=day,
        date_label=f"Sulle määratud {format_estonian_date(day)}",
        url=url,
        is_unread=unread,
        pk=notice.pk,
        section=SECTION_ACTION,
        can_read=unread,
        at=notice.created_at,
        state=state,
        can_unread=can_unread,
        opens_by_post=unread,
        matter_id=notice.matter_id,
    )


def _assignment_items(user: Any) -> list[InboxItem]:
    return [assignment_item(notice) for notice in _assignment_queryset(user)]


#: The label of a «Lisa meeldetuletus» item, once.
PERSONAL_LABEL = "Meeldetuletus"
#: A colleague's «Vaata üle» (`app.notifications.review_requests`, owner 17.12.2026).
REVIEW_LABEL = "Vaata üle"


def _requester(row: Any) -> str:
    """«Saatis Marko» on a «Vaata üle», «Marko» on what Marko did; nothing on the
    person's own reminder."""
    sender = row.requested_by if row.requested_by_id else None
    if sender is None:
        return ""
    name = str(sender.get_short_name())
    return name if row.event else f"Saatis {name}"


def _personal_label(row: Any) -> str:
    if row.event:
        return str(row.get_event_display())
    return REVIEW_LABEL if row.requested_by_id else PERSONAL_LABEL


def personal_item(
    row: Any, today: date, *, state: str = STATE_UNREAD, can_unread: bool = False
) -> InboxItem:
    """One of the reader's own reminders (`PersonalReminder`) as an item."""
    from app.notifications import personal

    unread = state == STATE_UNREAD
    return InboxItem(
        type=TYPE_PERSONAL,
        kind=INFO if row.event else ACTION,
        title=row.matter.title,
        label=_personal_label(row),
        date=row.remind_on,
        date_label=f"{format_estonian_date(row.remind_on)} · {_when(row.remind_on, today)}",
        url=reverse("matters:matter_detail", kwargs={"pk": row.matter_id}),
        is_unread=unread,
        pk=row.pk,
        section=SECTION_INFO if row.event else SECTION_ACTION,
        can_read=unread,
        note=_requester(row) or row.note,
        own_reminder=row if personal.is_own(row) else None,
        at=row.created_at,
        state=state,
        can_unread=can_unread,
        matter_id=row.matter_id,
    )


def _personal_items(user: Any, today: date) -> list[InboxItem]:
    from app.notifications import personal

    return [
        personal_item(row, today)
        for row in personal.due_unread(user, today).select_related("matter", "requested_by")
    ]


#: The label of a «Registris uus dokument» item, once.
REGISTER_LABEL = "Registris uus dokument"


def register_item(row: Any, *, state: str = STATE_UNREAD, can_unread: bool = False) -> InboxItem:
    """The register watch's notice on a Teema the reader owns (docs/adr/0217 §6)."""
    unread = state == STATE_UNREAD
    day = timezone.localtime(row.updated_at).date()
    return InboxItem(
        type=TYPE_REGISTER,
        kind=INFO,
        title=row.matter.title,
        label=REGISTER_LABEL,
        date=day,
        date_label=format_estonian_date(day),
        # The Teema's own «Registritest» tab (owner, 2026-11-21).
        url=reverse("matters:matter_registers", kwargs={"pk": row.matter_id}),
        is_unread=unread,
        pk=row.pk,
        section=SECTION_INFO,
        can_read=unread,
        # No «N uut dokumenti» line (owner, 2026-11-22): the tab's badge counts them.
        at=row.created_at,
        state=state,
        can_unread=can_unread,
        matter_id=row.matter_id,
    )


def _register_items(user: Any) -> list[InboxItem]:
    from app.register_watch import notices

    return [register_item(row) for row in notices.due_unread(user).select_related("matter")]


#: The label of a «Monitooring» item, once.
CANDIDATES_LABEL = "Monitooring"


def _monitooring_note(candidates: int, agendas: int, invitations: int) -> str:
    parts = []
    if candidates:
        parts.append("1 uus eelnõu" if candidates == 1 else f"{candidates} uut eelnõu")
    if agendas:
        parts.append("valitsuse päevakord" if agendas == 1 else f"{agendas} valitsuse päevakorda")
    if invitations:
        parts.append("1 uus kutse" if invitations == 1 else f"{invitations} uut kutset")
    return ", ".join(parts)


def candidates_item(row: Any, *, state: str = STATE_UNREAD, can_unread: bool = False) -> InboxItem:
    """Monitooring's notice: new drafts on «Uued eelnõud», a Government agenda on
    «Valitsuse info», an invitation to koda on «Riigikogu» (docs/adr/0218 §7, 0219,
    0225 §7). It opens the section that has news: the drafts first, then the agenda."""
    unread = state == STATE_UNREAD
    day = timezone.localtime(row.updated_at).date()
    agendas = getattr(row, "agendas", 0) or 0
    invitations = getattr(row, "invitations", 0) or 0
    if row.candidates or not (agendas or invitations):
        title, page = "Uued eelnõud", "candidates"
    elif agendas:
        title, page = "Valitsuse info", "agendas"
    else:
        title, page = "Riigikogu kutsed", "riigikogu"
    return InboxItem(
        type=TYPE_CANDIDATES,
        kind=INFO,
        title=title,
        label=CANDIDATES_LABEL,
        date=day,
        date_label=format_estonian_date(day),
        url=reverse(f"register_watch:{page}"),
        is_unread=unread,
        pk=row.pk,
        section=SECTION_INFO,
        can_read=unread,
        note=_monitooring_note(row.candidates, agendas, invitations),
        at=row.created_at,
        state=state,
        can_unread=can_unread,
    )


def _candidates_items(user: Any) -> list[InboxItem]:
    from app.register_watch import candidate_notices

    return [candidates_item(row) for row in candidate_notices.due_unread(user)]


def register_alert_item(
    row: Any, *, state: str = STATE_UNREAD, can_unread: bool = False
) -> InboxItem:
    """An administrator's «Registri kontroll ebaõnnestus» (docs/adr/0278)."""
    from app.register_watch import coverage

    unread = state == STATE_UNREAD
    day = timezone.localtime(row.created_at).date()
    return InboxItem(
        type=TYPE_REGISTER_ALERT,
        kind=INFO,
        title=coverage.FAILING_LEAD.rstrip("."),
        label="Registrite jälgimine",
        date=day,
        date_label=format_estonian_date(day),
        url=reverse("haldus:register_watch_sources"),
        is_unread=unread,
        pk=row.pk,
        section=SECTION_INFO,
        can_read=unread,
        note=coverage.alert_sentence(row),
        at=row.created_at,
        state=state,
        can_unread=can_unread,
    )


def _register_alert_items(user: Any) -> list[InboxItem]:
    from app.register_watch import coverage

    return [register_alert_item(row) for row in coverage.due_unread(user)]


def inbox_for(user: Any, today: date | None = None) -> list[InboxItem]:
    """Everything awaiting the signed-in reader's attention now, in one order."""
    if not _signed_in(user):
        return []
    day = _today(today)
    rows = list(deadline_rows(user, day).select_related("matter"))
    names = responsible_names(rows)
    items = [deadline_item(row, day, names) for row in rows]
    items += _commencement_items(user, day)
    items += _assignment_items(user)
    items += _personal_items(user, day)
    items += _register_items(user)
    items += _candidates_items(user)
    items += _register_alert_items(user)
    return sorted(items, key=lambda item: item.sort_key)


def by_matter(items: list[InboxItem]) -> dict[Any, list[InboxItem]]:
    """The unread items grouped by their Teema — the Minu asjad rows' «!» markers."""
    grouped: dict[Any, list[InboxItem]] = {}
    for item in items:
        if item.matter_id is not None:
            grouped.setdefault(item.matter_id, []).append(item)
    return grouped


def inbox_count(user: Any, today: date | None = None) -> int:
    """The bell's number: :func:`inbox_for`'s population, counted without loading it."""
    if not _signed_in(user):
        return 0
    from app.notifications import personal
    from app.register_watch import candidate_notices, coverage, notices

    day = _today(today)
    return count_together(
        deadline_rows(user, day),
        commencement.unresolved_queryset(user, today=day),
        _assignment_queryset(user),
        personal.due_unread(user, day),
        notices.due_unread(user),
        candidate_notices.due_unread(user),
        coverage.due_unread(user),
    )


def count_together(*populations: QuerySet[Any]) -> int:
    """The sum of each queryset's ``count()``, asked in one statement (PERF-09).

    Each population keeps its own query — its own authorization and rules, as
    built by its own module — and is counted exactly as ``.count()`` counts it:
    the rows the query yields, joins and ``DISTINCT`` included. Only the round
    trips are shared: seven ``COUNT``s on every page load became one. An empty
    population (``.none()``, a reader without business read) adds nothing and
    is not sent.
    """
    parts: list[str] = []
    params: list[Any] = []
    for queryset in populations:
        query = queryset.order_by().values("pk").query
        if query.is_empty():
            continue
        try:
            sql, sql_params = query.sql_with_params()
        except EmptyResultSet:
            continue
        # The ORM's own compiled SQL; every value stays a bound parameter.
        parts.append(f"(SELECT COUNT(*) FROM ({sql}) AS inbox_{len(parts)})")  # noqa: S608
        params.extend(sql_params)
    if not parts:
        return 0
    with connection.cursor() as cursor:
        cursor.execute("SELECT " + " + ".join(parts), params)
        row = cursor.fetchone()
    return int(row[0]) if row else 0


__all__ = [
    "ESCALATION_KEY",
    "InboxItem",
    "deadline_rows",
    "inbox_count",
    "inbox_for",
]
