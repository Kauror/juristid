"""Which registers are being read, and what is said when one is not (ADR 0278).

Two different things, said in two different ways:

* a ministry whose register no program can read (`UNREAD_REGISTERS`): its
  Teemad are never updated from a register, and their page says so;
* a register that is normally read and has failed `FAILED_NIGHTS` nights in a
  row: the Teemad of that ministry say the check has failed, and an
  administrator is told in the bell, in Haldus and by the server's alarm.

The state is one row per source (`RegisterState`), written once a night at the
end of the sweep's reading (`record_night`), which is the one step that asks
every register every night whether or not any Teema is searched for in it.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, Max, OuterRef, QuerySet
from django.utils import timezone

from app.core.authorization import is_administrator, may_read_business_content
from app.core.dates import format_estonian_date
from app.register_watch.models import RegisterAlert, RegisterState, WatchSource, WatchTarget
from app.register_watch.sources import adr, http, pdr, riigikogu
from app.register_watch.sources.http import FetchError

logger = logging.getLogger(__name__)

#: Nights in a row before a failing register is said (owner, 2026-12-24). The
#: longest outage before that was two nights, so one bad night says nothing.
FAILED_NIGHTS = 3
#: A register that answers but shows no document this many days counts as failed.
SILENT_DAYS = 7
#: The per-Teema watch runs just before the sweep: a register it has read is read.
SAME_NIGHT = dt.timedelta(hours=6)
#: Sources the sweep never asks, read only by the per-Teema watch. Their night is
#: the watch's own reading: read when a Teema's check succeeded, failed when Teemad
#: follow the source and none did, and left as it was when no Teema follows it.
WATCH_ONLY: frozenset[WatchSource] = frozenset()
SILENT = f"viimase {SILENT_DAYS} päeva dokumente ei näidata"

#: Senders whose document registers the watch does not read (ADR 0217 §3's
#: «deliberately not read»), and where a person reads each one.
UNREAD_REGISTERS = {
    "Siseministeerium": "https://adr.siseministeerium.ee/",
    "Regionaal- ja Põllumajandusministeerium": (
        "https://www.agri.ee/ministeerium-uudised-kontakt/ministeerium/dokumendiregister"
    ),
    "Maaeluministeerium": (
        "https://www.agri.ee/ministeerium-uudised-kontakt/ministeerium/dokumendiregister"
    ),
    "Välisministeerium": ("https://www.vm.ee/ministeerium-uudised-ja-kontaktid/dokumendiregister"),
    "Riigikantselei": ("https://www.riigikantselei.ee/asutus-uudised-ja-kontakt/dokumendiregister"),
}
#: An earlier name of a ministry already listed: matched on a Teema, not listed twice.
FORMER_NAMES = frozenset({"Maaeluministeerium"})

#: Where a person reads each register the watch does read.
REGISTER_URLS = {
    WatchSource.RIIGIKOGU: "https://www.riigikogu.ee/tegevus/eelnoud/",
    WatchSource.HTM_REGISTER: "https://dok.hm.ee/",
    WatchSource.KLIM_REGISTER: "https://adr.envir.ee/",
    WatchSource.ADR_JDM: "https://adr.rik.ee/jm/",
    WatchSource.ADR_MKM: "https://adr.rik.ee/mkm/",
    WatchSource.ADR_RAM: "https://adr.rik.ee/ram/",
    WatchSource.ADR_SOM: "https://adr.rik.ee/som/",
    WatchSource.ADR_KUM: "https://adr.rik.ee/kum/",
    WatchSource.ADR_KAM: "https://adr.rik.ee/kaitseministeerium/",
}

# -- the words (approved by the owner, 2026-12-24) ---------------------------------

NEVER_READ_LEAD = "Seda teemat registrist automaatselt ei uuendata."
NEVER_READ_TEXT = (
    "{whose} dokumendiregistrit ei saa automaatselt lugeda. Kontrolli registrit käsitsi."
)
FAILING_LEAD = "Registri kontroll ebaõnnestus."
FAILING_SENTENCE = "{whose} dokumendiregistrit ei ole õnnestunud lugeda alates {since}."
FAILING_ADVICE = "Kontrolli registrit käsitsi."

STATE_READ = "Loetakse"
STATE_FAILING = "Lugemine ebaõnnestub"
STATE_NEVER = "Ei loeta"

_REGISTER = " dokumendiregister"


def _whose(name: str) -> str:
    """«Siseministeerium» → «Siseministeeriumi»; «Riigikantselei» stays as it is."""
    return f"{name}i" if name.endswith("ministeerium") else name


def failing_sentence(state: RegisterState) -> str:
    whose = WatchSource(state.source).label.removesuffix(_REGISTER)
    since = format_estonian_date(state.failing_since) if state.failing_since else ""
    return FAILING_SENTENCE.format(whose=whose, since=since)


@dataclass(frozen=True)
class Note:
    """One note on a Teema's page: a bold lead, a sentence or two, and the register."""

    kind: str
    lead: str
    text: str
    url: str


# -- the nightly record ------------------------------------------------------------


def is_silent(source: WatchSource, answers: Iterable[Any], *, today: dt.date) -> bool:
    """Whether a register that answered shows nothing at all from the last week.

    A register can lose its content and still answer «0 documents» politely.
    The sweep's own rows settle it on most nights; only when they hold nothing
    recent is the register asked, once, for any document at all. An error in
    that extra question is not held against the register, which has just
    answered. The Riigikogu is never judged: a recess is weeks without a bill.
    """
    from app.register_watch.watch import ADR_REGISTERS, REGISTERS

    since = today - dt.timedelta(days=SILENT_DAYS)
    if any(
        item.occurred_on is not None and item.occurred_on >= since
        for answer in answers
        for item in answer
    ):
        return False
    if source not in REGISTERS and source not in ADR_REGISTERS:
        return False
    if http.out_of_time():
        return False
    try:
        if source in ADR_REGISTERS:
            return adr.search(ADR_REGISTERS[source], "", since=since).reported == 0
        newest = pdr.search(REGISTERS[source], "")
    except FetchError as error:
        logger.warning("%s: viimaste dokumentide päring ebaõnnestus: %s", source, error)
        return False
    days = [item.occurred_on for item in newest if item.occurred_on is not None]
    if not days:
        return newest.reported == 0
    return max(days) < since


def record_night(
    outcomes: dict[WatchSource, str], *, today: dt.date, now: dt.datetime | None = None
) -> None:
    """Write how the night went for every register, and tell the administrators.

    ``outcomes`` maps each source the sweep reached to its error, or to ``""``
    when it was read. A source it never reached was not read either. A register
    the per-Teema watch read the same night was read, whatever the sweep met.
    A second sweep on the same day does not count as another night.
    """
    now = now or timezone.now()
    checked = dict(
        WatchTarget.objects.filter(checked_at__gte=now - SAME_NIGHT)
        .order_by()
        .values("source")
        .annotate(last=Max("checked_at"))
        .values_list("source", "last")
    )
    #: What the watch itself met there last; its own error text, never a new one.
    followed = dict(
        WatchTarget.objects.filter(source__in=WATCH_ONLY, active=True)
        .order_by("source", "last_error")
        .values_list("source", "last_error")
        if WATCH_ONLY
        else ()
    )
    with transaction.atomic():
        for source in WatchSource:
            if source in WATCH_ONLY and source not in followed:
                continue
            error = (
                outcomes.get(source)
                if source in outcomes
                else followed.get(source) or http.OUT_OF_TIME
            )
            state, _ = RegisterState.objects.select_for_update().get_or_create(source=source)
            # A register that answers but is empty is not saved by the watch: an
            # empty answer is a successful check there too.
            read_by_watch = checked.get(source) if error != SILENT else None
            if not error or read_by_watch is not None:
                state.last_read_at = now if not error else read_by_watch
                state.failed_nights = 0
                state.failing_since = None
                state.last_failed_on = None
                state.last_error = ""
            else:
                if state.last_failed_on != today:
                    state.failed_nights += 1
                    state.last_failed_on = today
                state.failing_since = state.failing_since or today
                state.last_error = error[:300]
            state.save()
            if state.is_failing:
                _tell_administrators(state)


# -- what is failing now -----------------------------------------------------------


def _on() -> bool:
    """The state is only kept while the sweep runs: switched off, it says nothing."""
    from app.register_watch import candidates

    return candidates.enabled()


def failing() -> list[RegisterState]:
    """The registers that have failed `FAILED_NIGHTS` nights in a row."""
    if not _on():
        return []
    return list(RegisterState.objects.filter(failed_nights__gte=FAILED_NIGHTS).order_by("source"))


# -- the Teema ---------------------------------------------------------------------


def senders(matter: Any) -> list[str]:
    """Everybody the Teema came from: every confirmed sender, else the proposed one."""
    confirmed = [str(organisation.name) for organisation in matter.source_organisations.all()]
    if confirmed:
        return confirmed
    suggestion = getattr(matter, "classification_suggestion", None)
    sender = suggestion.sender if suggestion is not None else None
    return [str(sender.name)] if sender is not None else []


def never_read_note(sender: str) -> Note:
    return Note(
        kind="unread",
        lead=NEVER_READ_LEAD,
        text=NEVER_READ_TEXT.format(whose=_whose(sender)),
        url=UNREAD_REGISTERS[sender],
    )


def is_watched(matter: Any, watching: Iterable[Any]) -> bool:
    """Whether any source covers this Teema: the one question both the notes and the
    «Registritest» tab ask, so a new kind of source is added here and nowhere else.

    Now: an active source, or one the next run would give it (`watch.ensure_targets`)."""
    from app.register_watch import phrases

    if any(True for _ in watching) or riigikogu.bill_mark(matter.title) is not None:
        return True
    return phrases.ministry_source(matter) is not None and bool(phrases.words(matter.title))


def _sources_of(matter: Any, watching: list[Any]) -> dict[str, str]:
    """The registers this Teema stands on, each with the address a person opens.

    Its ministry's, the one its search words are set to, and the Riigikogu when
    it follows a bill there. Not every register a bill's number is searched in:
    a note belongs on the ministry's own Teemad (owner, 2026-12-24).
    """
    from app.register_watch import phrases, watch

    found: dict[str, str] = {}
    home = phrases.ministry_source(matter)
    if home is not None:
        found[home] = REGISTER_URLS[home]
    for target in watching:
        if target.origin in watch.PHRASE_ORIGINS:
            found[target.source] = REGISTER_URLS[WatchSource(target.source)]
        elif target.source == WatchSource.RIIGIKOGU:
            found[target.source] = target.url or REGISTER_URLS[WatchSource.RIIGIKOGU]
    if riigikogu.bill_mark(matter.title) is not None:
        found.setdefault(WatchSource.RIIGIKOGU, REGISTER_URLS[WatchSource.RIIGIKOGU])
    return found


def notes(matter: Any, watching: list[Any] | None = None) -> list[Note]:
    """What the Teema's page says about its registers. Usually nothing.

    A closed Teema is not watched at all and a restricted one is never searched
    for (`outbound.may_send`), so neither carries a note.
    """
    from app.register_watch import outbound

    if not matter.is_open or not outbound.may_send(matter):
        return []
    broken = {state.source: state for state in failing()}
    # A letter can come from an association and a ministry together: any of them counts.
    never_read = [name for name in senders(matter) if name in UNREAD_REGISTERS]
    if not broken and not never_read:
        return []
    if watching is None:
        watching = list(matter.watch_targets.filter(active=True).order_by("source"))
    if never_read and not is_watched(matter, watching):
        return [never_read_note(never_read[0])]
    return [
        Note(
            kind="failing",
            lead=FAILING_LEAD,
            text=f"{failing_sentence(broken[source])} {FAILING_ADVICE}",
            url=url,
        )
        for source, url in _sources_of(matter, watching).items()
        if source in broken
    ]


# -- Haldus ------------------------------------------------------------------------


@dataclass(frozen=True)
class RegisterRow:
    name: str
    url: str
    state: str
    chip: str
    last_read_at: dt.datetime | None


def register_rows() -> list[RegisterRow]:
    """«Registrid» in Haldus: every register, whether it is read, and when it last was."""
    states = {state.source: state for state in RegisterState.objects.all()} if _on() else {}
    # Before the first recorded night the watch's own checks say when.
    checked = dict(
        WatchTarget.objects.filter(checked_at__isnull=False)
        .order_by()
        .values("source")
        .annotate(last=Max("checked_at"))
        .values_list("source", "last")
    )
    rows = []
    for source in WatchSource:
        state = states.get(source)
        moments = [m for m in (state and state.last_read_at, checked.get(source)) if m]
        broken = state is not None and state.is_failing
        rows.append(
            RegisterRow(
                name=source.label,
                url=REGISTER_URLS[source],
                state=STATE_FAILING if broken else STATE_READ,
                chip="problem" if broken else "ok",
                last_read_at=max(moments) if moments else None,
            )
        )
    rows += [
        RegisterRow(f"{_whose(name)}{_REGISTER}", url, STATE_NEVER, "waiting", None)
        for name, url in UNREAD_REGISTERS.items()
        if name not in FORMER_NAMES
    ]
    return rows


# -- the administrator's bell ------------------------------------------------------


def _tell_administrators(state: RegisterState) -> None:
    """One notice per administrator for each time a register stops being readable."""
    if state.failing_since is None:  # pragma: no cover - a failing register has a first night
        return
    for user in get_user_model().objects.filter(is_active=True):
        if is_administrator(user):
            RegisterAlert.objects.get_or_create(
                recipient=user, source=state.source, failing_since=state.failing_since
            )


def own(user: Any) -> QuerySet[RegisterAlert]:
    """The administrator's own notices. Lazy, and no query at all for anybody else."""
    if (
        not getattr(user, "is_authenticated", False)
        or getattr(user, "pk", None) is None
        or not is_administrator(user)
        or not may_read_business_content(user)
    ):
        return RegisterAlert.objects.none()
    return RegisterAlert.objects.filter(recipient=user)


def due_unread(user: Any) -> QuerySet[RegisterAlert]:
    """Unread, and the register still cannot be read: a recovered one leaves the inbox."""
    return (
        own(user)
        .filter(read_at__isnull=True)
        .filter(
            Exists(
                RegisterState.objects.filter(
                    source=OuterRef("source"),
                    failing_since=OuterRef("failing_since"),
                    failed_nights__gte=FAILED_NIGHTS,
                )
            )
        )
    )


def history(user: Any, unread: set[Any]) -> QuerySet[RegisterAlert]:
    return own(user).exclude(pk__in=unread)


def own_row(user: Any, pk: Any) -> RegisterAlert | None:
    return own(user).filter(pk=pk).first()


def alert_sentence(alert: RegisterAlert) -> str:
    whose = WatchSource(alert.source).label.removesuffix(_REGISTER)
    return FAILING_SENTENCE.format(whose=whose, since=format_estonian_date(alert.failing_since))


def mark_read(alert: RegisterAlert) -> bool:
    return bool(
        RegisterAlert.objects.filter(pk=alert.pk, read_at__isnull=True).update(
            read_at=timezone.now()
        )
    )


def mark_unread(alert: RegisterAlert) -> bool:
    return bool(
        RegisterAlert.objects.filter(pk=alert.pk, read_at__isnull=False).update(read_at=None)
    )
