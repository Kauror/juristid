"""Which registers are being read, and what is said when one is not (ADR 0278).

Two different things, said in two different ways:

* a ministry whose register no program can read (`UNREAD_REGISTERS`): its
  letters never arrive by themselves, and its Teemad say so. For some of them
  Riigi Teataja gives the drafts' stages (`watch.DRAFT_LISTS`, ADR 0277): the
  note then says that only the stages are read;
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
from dataclasses import dataclass, replace
from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, Max, OuterRef, QuerySet
from django.utils import timezone

from app.core.authorization import is_administrator, may_read_business_content
from app.core.dates import format_estonian_date
from app.register_watch.models import (
    RegisterAlert,
    RegisterNoteSeen,
    RegisterState,
    WatchSource,
    WatchTarget,
)
from app.register_watch.sources import adr, http, pdr, riigi_teataja, riigikogu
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
#: the watch's own reading: read when a Teema's check succeeded, failed when every
#: check made that night failed, left as it was when none was made (ADR 0277).
WATCH_ONLY = frozenset({WatchSource.RT_SIM, WatchSource.RT_REM, WatchSource.RT_VAM})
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
    WatchSource.RT_SIM: riigi_teataja.LIST_URL,
    WatchSource.RT_REM: riigi_teataja.LIST_URL,
    WatchSource.RT_VAM: riigi_teataja.LIST_URL,
}

# -- the words (the owner's own, 2026-12-24: never «käsitsi») ---------------------------------

NEVER_READ_LEAD = "Seda teemat registrist automaatselt ei uuendata."
NEVER_READ_TEXT = "{whose} dokumendiregistrit ei saa automaatselt lugeda."
#: Before `NEVER_READ_TEXT`, when only the stages are read (ADR 0277).
STAGES_ONLY_LEAD = "Automaatselt loetakse ainult eelnõu etappe Riigi Teatajast."
FAILING_LEAD = "Registri kontroll ebaõnnestus."
FAILING_SENTENCE = "{whose} dokumendiregistrit ei ole õnnestunud lugeda alates {since}."
#: The same for Riigi Teataja's lists of drafts (ADR 0277).
FAILING_STAGES_SENTENCE = (
    "{whose} eelnõude etappe ei ole õnnestunud Riigi Teatajast lugeda alates {since}."
)
FAILING_STAGES_ADVICE = "Kontrolli eelnõu etappe ja ministeeriumi kirju."
OPEN_REGISTER = "Mine registrisse"
OPEN_RIIGI_TEATAJA = "Ava Riigi Teataja"

STATE_READ = "Loetakse"
STATE_FAILING = "Lugemine ebaõnnestub"
STATE_NEVER = "Ei loeta"

_REGISTER = " dokumendiregister"
_DRAFT_LIST = " eelnõud Riigi Teatajas"


def _whose(name: str) -> str:
    """«Siseministeerium» → «Siseministeeriumi»; «Riigikantselei» stays as it is."""
    return f"{name}i" if name.endswith("ministeerium") else name


def _failing_since(source: str, since: dt.date | None) -> str:
    label = str(WatchSource(source).label)
    day = format_estonian_date(since) if since else ""
    if label.endswith(_DRAFT_LIST):
        return FAILING_STAGES_SENTENCE.format(whose=label.removesuffix(_DRAFT_LIST), since=day)
    return FAILING_SENTENCE.format(whose=label.removesuffix(_REGISTER), since=day)


def failing_sentence(state: RegisterState) -> str:
    return _failing_since(state.source, state.failing_since)


def failing_text(state: RegisterState) -> str:
    """The Teema's: the sentence, and for a list of drafts what else to look at."""
    sentence = failing_sentence(state)
    return f"{sentence} {FAILING_STAGES_ADVICE}" if state.source in WATCH_ONLY else sentence


@dataclass(frozen=True)
class Note:
    """One note on a Teema's page: a bold lead, a sentence or two, and the register."""

    kind: str
    lead: str
    text: str
    url: str
    link: str = OPEN_REGISTER
    #: A failing register's: which one, and since when (`unseen`).
    source: str = ""
    failing_since: dt.date | None = None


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


def _watch_error(source: WatchSource, *, now: dt.datetime) -> str | None:
    """Why tonight's watch could not read a source, or ``None`` when no Teema asked it."""
    return (
        WatchTarget.objects.filter(source=source, active=True, updated_at__gte=now - SAME_NIGHT)
        .exclude(last_error="")
        .order_by("-updated_at")
        .values_list("last_error", flat=True)
        .first()
    )


def _is_followed(source: WatchSource) -> bool:
    from app.register_watch import outbound

    return WatchTarget.objects.filter(
        source=source, active=True, matter__in=outbound.sendable_topics()
    ).exists()


def record_night(
    outcomes: dict[WatchSource, str], *, today: dt.date, now: dt.datetime | None = None
) -> None:
    """Write how the night went for every register, and tell the administrators.

    ``outcomes`` maps each source the sweep reached to its error, or to ``""``
    when it was read. A source it never reached was not read either. A register
    the per-Teema watch read the same night was read, whatever the sweep met.
    A second sweep on the same day does not count as another night.

    A source of `WATCH_ONLY` is judged only by the watch's reading tonight. A
    night when no Teema asked it counts neither way, and one that nobody follows
    any more is not failing.
    """
    now = now or timezone.now()
    checked = dict(
        WatchTarget.objects.filter(checked_at__gte=now - SAME_NIGHT)
        .order_by()
        .values("source")
        .annotate(last=Max("checked_at"))
        .values_list("source", "last")
    )
    with transaction.atomic():
        for source in WatchSource:
            error = outcomes.get(source, http.OUT_OF_TIME)
            if source in WATCH_ONLY and source not in checked:
                asked = _watch_error(source, now=now)
                if asked is None:
                    if not _is_followed(source):
                        RegisterState.objects.filter(source=source).delete()
                    continue
                error = asked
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


def stages_only_note(sender: str) -> Note:
    """Its drafts' stages are read in Riigi Teataja, its letters nowhere (ADR 0277)."""
    return replace(never_read_note(sender), kind="stages", lead=STAGES_ONLY_LEAD)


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
    bill = riigikogu.bill_mark(matter.title) is not None
    # A bill's number is not looked for in Riigi Teataja's list (ADR 0277).
    if home is not None and not (bill and home in watch.DRAFT_LISTS):
        found[home] = REGISTER_URLS[home]
    for target in watching:
        if target.origin in watch.PHRASE_ORIGINS:
            found[target.source] = REGISTER_URLS[WatchSource(target.source)]
        elif target.source == WatchSource.RIIGIKOGU:
            found[target.source] = target.url or REGISTER_URLS[WatchSource.RIIGIKOGU]
    if bill:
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
    sources = _sources_of(matter, watching)
    failed = [
        Note(
            kind="failing",
            lead=FAILING_LEAD,
            text=failing_text(broken[source]),
            url=url,
            link=OPEN_RIIGI_TEATAJA if source in WATCH_ONLY else OPEN_REGISTER,
            source=str(source),
            failing_since=broken[source].failing_since,
        )
        for source, url in sources.items()
        if source in broken
    ]
    if not failed and never_read and sources and set(sources) <= WATCH_ONLY:
        return [stages_only_note(never_read[0])]
    return failed


def unseen(user: Any, matter: Any) -> list[Note]:
    """The failing registers the Teema's page still tells this person about.

    Once the page has shown one to them, or they pressed ×, it is gone for them on that
    Teema (owner, 28.12.2026); «Registritest» goes on saying it.
    """
    failed = [note for note in notes(matter) if note.kind == "failing"]
    if not failed:
        return []
    seen = set(
        RegisterNoteSeen.objects.filter(user=user, matter=matter).values_list(
            "source", "failing_since"
        )
    )
    return [note for note in failed if (note.source, note.failing_since) not in seen]


def mark_seen(user: Any, matter: Any, source: str, since: str) -> None:
    """The page showed ``user`` this failure. One that is no longer said is not kept."""
    for note in unseen(user, matter):
        if note.source == source and note.failing_since and note.failing_since.isoformat() == since:
            RegisterNoteSeen.objects.get_or_create(
                user=user, matter=matter, source=source, failing_since=note.failing_since
            )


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
    return _failing_since(alert.source, alert.failing_since)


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
