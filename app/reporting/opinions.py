"""Sent opinions, as one list read from Juristid's own database (owner, 2026-11-16).

Every count of opinions Koda sent — Statistika's tabs, Osakond, Minu asjad
(`reporting.selectors.sent_opinions`, docs/adr/0214 §6) — and how many went
out, when, by whom, against which deadline, reads :func:`opinion_facts` and
nothing else. It is the **one reader**: the only place that knows where a sent
opinion is recorded. The lists of `Koja arvamus` documents (recipients, kind,
file, the CSV) stay on `Submission` and say so.

Three records hold that fact today, and every one of them is a table in this
application's database. Nothing here asks Lovable anything, so the figures keep
working when Lovable is switched off (the owner's condition):

1. **A sent `Koja arvamus`** (`Submission.objects.historically_sent()`): the
   native record, and the only one written once Juristid is the register.
2. **An `Arvamuse tähtaeg` a person ended as answered without a document**
   (`MatterResponseDeadline`, ``ANSWERED``, no submission, not the
   synchronisation's own ending): a lawyer's statement that Koda answered.
   Since r104 (owner decision J-05, audit FUNB-01) the person says how: a
   **written** answer counts on the day stated (``answered_on``), an **oral**
   one is not an opinion, and a row from before the question keeps its ending
   day. A request later tied to the registered letter that was its answer
   (FUNB-03) names that submission and is fact 1 only.
3. **The imported statement «välja saadetud»** (`LovableOpinionOutcome`, the
   current row, ``SENT``): the register's history, 2011 onwards, stored here
   by the synchronisation. When Lovable goes these rows stay as they are.

One fact per sent opinion. The synchronisation ends the open request of a
Teema whose source says «saadetud» and writes row 3 for the same act, so its
own endings are left out of 2 (`lovable_sync.is_sync_ending`); a request ended
with a submission is that submission (1), not a second fact; and an imported
statement (3) is left out when the same Teema already has a native fact (1 or
2) within seven days — a person supplying the document for an opinion the
register says went out, or a historical letter whose own date sits a few days
from the register's (docs/adr/0216 §5). Further apart they are different
opinions.

**Authorization.** Facts are read only for Teemad the reader may see
(`Matter.objects.visible_to`), so a restricted or deleted Teema contributes
nothing and an administrator without a business role reads an empty list
(docs/adr/0181). An imported statement (3) is left out when the Teema has a sent
opinion the reader may not see.
"""

from __future__ import annotations

from collections.abc import Container
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from django.utils import timezone

#: The legal-instrument keys that make a Teema «otseselt ELiga seotud».
#: Two records of a sent opinion on one Teema this many days apart are one act
#: (owner, 2026-11-17; docs/adr/0216 §5).
SAME_ACT_DAYS = 7

EU_INSTRUMENT_KEYS = frozenset({"direktiiv", "el-maarus", "eli-konsultatsioon", "muu-eli-dokument"})

SOURCE_SUBMISSION = "submission"
SOURCE_ANSWERED = "answered"
SOURCE_IMPORTED = "imported"

#: What each record is called where a list shows which one a sent opinion is
#: read from (r101, audit FUNB-02): the three records of docs/adr/0214 §2.
SOURCE_LABELS = {
    SOURCE_SUBMISSION: "Juristides registreeritud",
    SOURCE_ANSWERED: "Vastatud ilma dokumendita",
    SOURCE_IMPORTED: "Registri ajalugu (imporditud)",
}

#: A registered `Koja arvamus` that is a historical Postipoiss letter
#: (`Submission.channel`, written by `legacy_import.postipoiss`): the same
#: record and the same count as source 1, named for what it is so a letter
#: from the archive never reads as registered by a person in Juristid (r104,
#: audit FUNB-02 remainder). Presentation only.
POSTIPOISS_CHANNEL = "Postipoiss"
POSTIPOISS_LABEL = "Postipoissi ajalooline kiri"

#: Whose opinion it is when the Teema names nobody.
NO_OWNER = "Määramata"


@dataclass(frozen=True)
class MatterFacts:
    """What every statistic needs to know about one Teema, read once."""

    matter_id: Any
    reference: str
    title: str
    year: int | None
    received: date | None
    owner: str
    is_eu: bool
    koda_initiative: bool
    instrument: str
    #: The instrument's key, for links; "" when the Teema has none or several.
    instrument_key: str = ""
    #: Valdkonnad as ``(key, name)``, and senders as ``(id, name)``: the
    #: Teema's own confirmed fields, never a proposal (ADR 0215).
    areas: tuple[tuple[str, str], ...] = ()
    senders: tuple[tuple[str, str], ...] = ()
    #: The current owner's id, for counts per person (Osakond, Minu asjad).
    owner_id: Any = None
    #: Who a per-lawyer figure counts this Teema for, as a stable key (QA-02,
    #: QA01-N1): ``u:<user id>`` for an owner account — the same person after a
    #: rename or once switched off; ``n:<name>`` for an unresolved former owner's
    #: name, never matched to an account; :data:`NO_OWNER_KEY` for neither.
    #: `owner` is only its label, distinct within the population it was read with.
    owner_key: str = ""
    #: The owner's full name now (or the former owner's recorded name): what an
    #: older name-based link is matched against, never what is counted.
    owner_name: str = ""
    #: Whether the owner is somebody who still works here: an account that is
    #: switched on. A former owner's name and a Teema with no owner are not.
    #: Hand-built facts read as active, which keeps them in name order.
    owner_active: bool = True

    @property
    def person(self) -> str:
        """The key a per-lawyer figure counts by: `owner_key`, else the label.

        Facts read by :func:`matter_facts` always carry a key; the label is the
        fallback only for facts built by hand, where it is all there is.
        """
        return self.owner_key or f"label:{self.owner}"


@dataclass(frozen=True)
class DeclinedFact:
    """One request Koda decided not to answer («ei saatnud»)."""

    matter: MatterFacts
    #: The day the decision is counted on: the request's deadline, else the
    #: day the Teema arrived. ``None`` when neither is recorded.
    when: date | None
    source: str


@dataclass(frozen=True)
class OpinionFact:
    """One opinion Koda sent."""

    matter: MatterFacts
    sent_on: date
    #: The `Arvamuse tähtaeg` it answered, or ``None`` where none was recorded.
    deadline: date | None
    source: str
    #: The person a record names as having sent it: `Submission.sent_by`, or
    #: who ended the request as answered. ``None`` for an imported statement,
    #: which names nobody (Minu statistika, docs/adr/0223). No count reads it.
    actor_id: Any = None
    #: The underlying record: ``submission:<id>`` for a `Submission`,
    #: ``answered:<id>`` for a request a person ended as answered,
    #: ``outcome:<id>`` for an imported statement. Two opinions sent on one Teema on
    #: one day are two facts with two identities (r97); empty only for a fact built
    #: by hand in a test that has no record behind it.
    record_id: str = ""
    #: `Submission.channel` of a registered opinion; "" for the other sources.
    channel: str = ""
    #: The owner key (``u:…`` / ``n:…``) an imported opinion is credited to by a
    #: confirmed sender (`ImportedOpinionCredit`, docs/adr/0259); "" otherwise.
    #: `matter` then carries that person as its owner, so every count by owner
    #: agrees; the Teema itself is unchanged.
    credited_to: str = ""
    #: A registered opinion withdrawn since (`SubmissionStatus.WITHDRAWN`). It
    #: still went out on its day and stays in every count of sent opinions
    #: (docs/adr/0092 §3), but it is no answer by its deadline: it is left out
    #: of «Õigeaegselt» altogether, numerator and denominator (KO 2026-12-18).
    withdrawn: bool = False

    @property
    def source_label(self) -> str:
        """Which record this opinion is read from, in words (`SOURCE_LABELS`)."""
        if self.source == SOURCE_SUBMISSION and self.channel == POSTIPOISS_CHANNEL:
            return POSTIPOISS_LABEL
        return SOURCE_LABELS.get(self.source, self.source)

    @property
    def from_archive(self) -> bool:
        """A Postipoiss letter or the register's imported history, not Juristid's own record."""
        return self.source == SOURCE_IMPORTED or (
            self.source == SOURCE_SUBMISSION and self.channel == POSTIPOISS_CHANNEL
        )

    @property
    def submission_id(self) -> str:
        """The registered `Koja arvamus` behind a source-1 fact, for a link to it."""
        kind, _, identity = self.record_id.partition(":")
        return identity if kind == "submission" else ""

    @property
    def on_time(self) -> bool | None:
        """Sent by its deadline; ``None`` without a deadline or once withdrawn."""
        if self.deadline is None or self.withdrawn:
            return None
        return self.sent_on <= self.deadline

    @property
    def days_late(self) -> int:
        """Days the opinion went out after its deadline; 0 when on time or without one."""
        if self.deadline is None:
            return 0
        return max(0, (self.sent_on - self.deadline).days)

    @property
    def days_given(self) -> int | None:
        """Days between the request arriving and its deadline; ``None`` if either is unknown."""
        if self.deadline is None or self.matter.received is None:
            return None
        return (self.deadline - self.matter.received).days


#: The key of a Teema with neither an owner nor a recorded former owner.
NO_OWNER_KEY = "maaramata"
#: What an unresolved former owner's name is marked with when an account is
#: called exactly the same: the name is never taken to be that account.
FORMER_MARK = "varasem vastutaja"


def _owner_key(owner_id: Any, former: str) -> str:
    if owner_id is not None:
        return f"u:{owner_id}"
    name = " ".join((former or "").split())
    return f"n:{name.casefold()}" if name else NO_OWNER_KEY


def _owner_labels(matters: list[Any]) -> dict[str, str]:
    """A label per owner key, telling every person in ``matters`` apart (QA01-N1).

    Statistika used to count by first name, so two Sandras were one row and one
    drill-down. Accounts are named by `app.accounts.naming` within this
    population — first name, then full name, then account — and an unresolved
    former owner's name by its first word, or in full when that is shared with
    anybody else here; a former name spelled exactly like an account's label is
    marked as such. Two keys never share a label.
    """
    from app.accounts.naming import disambiguated_names

    formers: dict[str, str] = {}
    for m in matters:
        if m.owner_id is None and (m.former_owner_name or "").strip():
            formers.setdefault(
                _owner_key(None, m.former_owner_name), " ".join(m.former_owner_name.split())
            )
    users = {m.owner_id: m.owner for m in matters if m.owner_id is not None}
    by_id = disambiguated_names(users.values())
    # An account keeps its first name; a former owner who shares it is the one
    # named in full below («Marko» beside «Marko Tamm», KO 22.12.2026).
    labels = {f"u:{pk}": label for pk, label in by_id.items()}
    taken = set(labels.values())
    firsts: dict[str, int] = {}
    for name in formers.values():
        firsts[name.split()[0].casefold()] = firsts.get(name.split()[0].casefold(), 0) + 1
    taken_first = {label.split()[0].casefold() for label in taken}
    for key, name in sorted(formers.items()):
        first = name.split()[0]
        label = first
        if firsts[first.casefold()] > 1 or first.casefold() in taken_first:
            label = name
        if label in taken:
            label = f"{name} ({FORMER_MARK})"
        labels[key] = label
        taken.add(label)
    labels.setdefault(NO_OWNER_KEY, NO_OWNER)
    return labels


def matter_facts(user: Any, only: Any = None) -> dict[Any, MatterFacts]:
    """Every real Teema the reader may see, as :class:`MatterFacts`; see `_matter_facts`.

    The whole register (``only`` not given) is kept between requests while none
    of the tables it reads has changed (`app.reporting.facts_cache`).
    """
    if only is not None:
        return _matter_facts(user, only)
    from app.reporting import facts_cache

    return facts_cache.kept("matter_facts", user, lambda: _matter_facts(user), dict)


def _matter_facts(user: Any, only: Any = None) -> dict[Any, MatterFacts]:
    """Every real Teema the reader may see, as :class:`MatterFacts`. Four queries.

    Real data only, as every published statistic (`Matter.real_data`,
    `reporting.selectors.base.visible_matters`): a TEST Teema is never counted.
    ``only`` (Teema ids, or a queryset of them) narrows the read to those
    Teemad — one Teema's facts, or one desk's, without reading the
    department's — and never widens it past what the reader may see.
    """
    from django.db.models import QuerySet

    from app.matters.models import Matter, MatterSourceOrganisation
    from app.workflow.enums import Track

    population = Matter.objects.visible_to(user).real_data().without_onenote_archive()
    if only is not None:
        population = population.filter(pk__in=only if isinstance(only, QuerySet) else list(only))
    matters = list(
        population.select_related("owner").only(
            "id",
            "title",
            "reference_year",
            "reference_number",
            "native_reference_year",
            "native_reference_number",
            "received_date",
            "track",
            "former_owner_name",
            "owner_id",
            "owner__display_name",
            "owner__upn",
            "owner__is_active",
        )
    )
    owner_labels = _owner_labels(matters)
    # The whole register is asked for as a subquery, not as a few thousand ids
    # written into each statement; a narrowed read names its few Teemad.
    scope: Any = population.values("pk") if only is None else [m.pk for m in matters]
    instruments: dict[Any, list[tuple[str, str]]] = {}
    through = Matter.legal_instruments.through
    for matter_id, key, label in through.objects.filter(matter_id__in=scope).values_list(
        "matter_id", "legalinstrumenttype__key", "legalinstrumenttype__label_et"
    ):
        instruments.setdefault(matter_id, []).append((key, label))
    areas: dict[Any, list[tuple[str, str]]] = {}
    for matter_id, key, label in Matter.policy_areas.through.objects.filter(
        matter_id__in=scope
    ).values_list("matter_id", "policyarea__key", "policyarea__name_et"):
        areas.setdefault(matter_id, []).append((key, label))
    senders: dict[Any, list[tuple[str, str]]] = {}
    for matter_id, org_id, name in MatterSourceOrganisation.objects.filter(
        matter_id__in=scope
    ).values_list("matter_id", "organisation_id", "organisation__name"):
        senders.setdefault(matter_id, []).append((str(org_id), name))
    facts: dict[Any, MatterFacts] = {}
    for m in matters:
        # A Teema created between the statements has rows in `scope` and none
        # in `matters`; those rows are simply never looked up.
        own = sorted(instruments.get(m.pk, []))
        # «2026_241» or Juristid's own «J-2026-001» (docs/adr/0241).
        reference = m.display_reference
        facts[m.pk] = MatterFacts(
            matter_id=m.pk,
            reference=reference,
            title=m.title,
            year=m.reference_year or m.native_reference_year,
            received=m.received_date,
            owner=owner_labels[_owner_key(m.owner_id, m.former_owner_name)],
            is_eu=any(key in EU_INSTRUMENT_KEYS for key, _ in own),
            koda_initiative=m.track == Track.KODA_INITIATIVE,
            instrument=own[0][1] if len(own) == 1 else ("Mitu liiki" if own else "Määramata"),
            instrument_key=own[0][0] if len(own) == 1 else "",
            areas=tuple(sorted(areas.get(m.pk, []))),
            senders=tuple(sorted(senders.get(m.pk, []))),
            owner_id=m.owner_id,
            owner_key=_owner_key(m.owner_id, m.former_owner_name),
            owner_active=bool(m.owner is not None and m.owner.is_active),
            owner_name=(
                (m.owner.display_name or m.owner.upn)
                if m.owner is not None
                else " ".join((m.former_owner_name or "").split())
            ),
        )
    return facts


#: Up to this many Teemad, a record read names them; above it, it asks for the
#: reader's register as a subquery and skips what the caller did not bring.
#: A statement carrying a few thousand ids costs more to write, send and plan
#: than the rows it saves (2026-12-09: Statistika, Statistika → Tegevus).
SCOPE_BY_ID_LIMIT = 200


def _scope(user: Any, matters: dict[Any, MatterFacts] | None, known: dict[Any, MatterFacts]) -> Any:
    """What a record's ``matter_id__in`` is asked with.

    A caller that brought a few Teemad — one desk, one Teema — gets exactly
    those ids. The whole register (``matters`` is ``None``), or a caller's set
    too large to write into a statement, is asked for as the subquery
    `matter_facts` reads by: the reader's own visible register, which every
    Teema in ``known`` came from. Every reader skips a row whose Teema is not
    in ``known``, so the answer is the caller's set either way; a Teema created
    between the reads is skipped too, as if it had come a moment later.
    """
    from app.matters.models import Matter

    if matters is not None and len(known) <= SCOPE_BY_ID_LIMIT:
        return list(known)
    return Matter.objects.visible_to(user).real_data().without_onenote_archive().values("pk")


def owner_choices(matters: Any) -> list[tuple[str, str]]:
    """Every person a per-lawyer figure can count for, as ``(key, label)``.

    People who still work here come first and the rest after them — a former
    owner's name, then «Määramata» — each group by label (owner, 2026-12-07).
    """
    found: dict[str, tuple[str, bool]] = {}
    for m in matters:
        found[m.owner_key] = (m.owner, m.owner_active)

    def rank(key: str, active: bool) -> int:
        return 0 if active else (2 if key == NO_OWNER_KEY else 1)

    return [
        (key, label)
        for key, (label, active) in sorted(
            found.items(),
            key=lambda item: (
                rank(item[0], item[1][1]),
                item[1][0].casefold(),
                item[0],
            ),
        )
    ]


def former_owner_keys(matters: Any) -> frozenset[str]:
    """The owner keys of people who no longer work here, for the Statistika picker."""
    return frozenset(m.owner_key for m in matters if not m.owner_active)


def _absent_key_label(value: str) -> str:
    """The label of a well-formed owner key nobody in this population carries, or ""."""
    import uuid

    from app.accounts.models import User

    if value == NO_OWNER_KEY:
        return NO_OWNER
    if value.startswith("n:") and value[2:].strip():
        return value[2:]
    if value.startswith("u:"):
        try:
            pk = uuid.UUID(value[2:])
        except ValueError:
            return ""
        person = User.objects.filter(pk=pk).only("display_name", "upn").first()
        return (person.display_name or person.upn) if person is not None else ""
    return ""


def resolve_jurist(value: str, matters: Any) -> tuple[str, str, str]:
    """``(owner key, label, notice)`` for a Statistika URL's ``jurist``.

    The URL carries the key (`MatterFacts.owner_key`). A key nobody here
    carries — the person handed every Teema on — is still that person, with
    nothing to count. A link written before
    QA-02 carries a name — the first name, «Määramata» or a label — and is
    still honoured when exactly one person here answers to it. When several do
    («Sandra»), or none (a person since renamed), nobody is guessed: the figures
    are the department's, and the notice says so (QA01-N1).
    """
    value = (value or "").strip()
    if not value:
        return "", "", ""
    choices = dict(owner_choices(matters))
    if value in choices:
        return value, choices[value], ""
    absent = _absent_key_label(value)
    if absent:
        return value, absent, ""
    wanted = value.casefold()
    names = {m.owner_key: m.owner_name for m in matters}
    found = sorted(
        key
        for key, label in choices.items()
        if wanted == label.casefold()
        or wanted == (names.get(key) or "").casefold()
        or wanted == ((names.get(key) or "").split() or [""])[0].casefold()
        or (key == NO_OWNER_KEY and wanted == NO_OWNER.casefold())
    )
    if len(found) == 1:
        return found[0], choices[found[0]], ""
    if found:
        people = ", ".join(sorted((choices[key] for key in found), key=str.casefold))
        return (
            "",
            "",
            (
                f"Lingis olev nimi «{value}» vastab mitmele inimesele ({people}). "
                "Kedagi ei arvatud: näidatakse kõigi juristide arvamusi; vali jurist ise."
            ),
        )
    return (
        "",
        "",
        (f"Lingis olevat juristi «{value}» siin ei ole. Näidatakse kõigi juristide arvamusi."),
    )


def opinion_facts(user: Any, matters: dict[Any, MatterFacts] | None = None) -> list[OpinionFact]:
    """Every opinion Koda sent on a Teema the reader may see, oldest first.

    For the whole register (``matters`` not given) the answer is kept between
    requests while none of the tables it reads has changed
    (`app.reporting.facts_cache`). Given ``matters``, it is read for those —
    or, when they are a large part of the reader's register, taken from the
    kept answer (`_part_of_register`).
    """
    if matters is not None:
        if _part_of_register(user, matters):
            labels = {m.owner_key: m.owner for m in matters.values()}
            return [
                _on_callers_matter(fact, matters, labels)
                for fact in opinion_facts(user)
                if fact.matter.matter_id in matters
            ]
        return _opinion_facts(user, matters)
    from app.reporting import facts_cache

    return facts_cache.kept("opinion_facts", user, lambda: _opinion_facts(user), list)


def _part_of_register(user: Any, matters: dict[Any, MatterFacts]) -> bool:
    """Whether the kept whole-register answers can serve ``matters`` (QA w2-01).

    Statistika, the sent-opinion counts and the MCP tool bring the reader's
    register narrowed by a person, a Valdkond or the filter bar. Every reader
    here answers such a set exactly as it answers the whole register with the
    rows of other Teemad left out, so the kept answer, filtered, is the same
    answer without the 0.1 s read. Only past `SCOPE_BY_ID_LIMIT`, where the read
    asks for the whole register anyway, so a cold cache costs what it did; and
    only when every Teema is the one `matter_facts(user)` holds, so nothing the
    caller changed or read elsewhere is lost.
    """
    if len(matters) <= SCOPE_BY_ID_LIMIT:
        return False
    register = matter_facts(user)
    for key, matter in matters.items():
        mine = register.get(key)
        if mine is not matter and mine != matter:
            return False
    return True


def _on_callers_matter[F: (OpinionFact, DeclinedFact)](
    fact: F, matters: dict[Any, MatterFacts], labels: dict[str, str]
) -> F:
    """``fact`` as the reader would have built it from the caller's ``matters``.

    A credited opinion's Teema carries the label the caller's population uses
    for that person (`_credited`), which a narrower set may not know.
    """
    mine = matters[fact.matter.matter_id]
    if isinstance(fact, DeclinedFact) or not fact.credited_to:
        return fact if fact.matter is mine else replace(fact, matter=mine)
    them = fact.matter
    fallback = (
        them.owner_name if them.owner_id is not None else (them.owner_name.split() or [""])[0]
    )
    matter = replace(
        mine,
        owner=labels.get(fact.credited_to) or fallback,
        owner_id=them.owner_id,
        owner_key=them.owner_key,
        owner_name=them.owner_name,
        owner_active=them.owner_active,
    )
    return replace(fact, matter=matter)


def _teemad_with_unseen_opinions(user: Any, scope: Any) -> set[Any]:
    """The Teemad in ``scope`` with a sent opinion ``user`` may not see.

    Asks nothing for a reader whose scope holds every record.
    """
    from app.core.authorization import scope_for_user
    from app.submissions.models import Submission

    if scope_for_user(user).sees_all_restricted:
        return set()
    return set(
        Submission.objects.historically_sent()
        .filter(matter_id__in=scope)
        .exclude(pk__in=Submission.objects.visible_to(user).values("pk"))
        .values_list("matter_id", flat=True)
    )


def _opinion_facts(user: Any, matters: dict[Any, MatterFacts] | None = None) -> list[OpinionFact]:
    """`opinion_facts`, read from the database."""
    from app.legacy_import.lovable_sync import is_sync_ending
    from app.legacy_import.lovable_sync_models import OpinionOutcome, current_opinion_outcomes
    from app.matters.enums import ResponseAnswerKind, ResponseDeadlineOutcome
    from app.matters.models import MatterResponseDeadline
    from app.submissions.enums import NOT_AN_OPINION_KINDS, SubmissionStatus
    from app.submissions.models import Submission

    known = matters if matters is not None else matter_facts(user)
    if not known:
        return []
    scope = _scope(user, matters, known)
    facts: list[OpinionFact] = []

    # 1. Juristid's own sent opinions.
    answered_by_submission: dict[Any, date] = {}
    ended = [
        row
        for row in MatterResponseDeadline.objects.filter(
            matter_id__in=scope, outcome=ResponseDeadlineOutcome.ANSWERED
        ).values(
            "id",
            "matter_id",
            "deadline",
            "submission_id",
            "ended_by_id",
            "note",
            "ended_at",
            "answered_on",
            "answer_kind",
        )
        if row["matter_id"] in known
    ]
    # A letter several requests name answers the one that ended last (ties by
    # id): the one-deadline rule's «last ended», and the same pick on every
    # read (ADR 0160, note of 2026-12-18).
    for row in sorted(ended, key=lambda row: (row["ended_at"], str(row["id"]))):
        if row["submission_id"]:
            answered_by_submission[row["submission_id"]] = row["deadline"]
    for submission in (
        Submission.objects.visible_to(user)
        .historically_sent()
        .filter(matter_id__in=scope)
        # An official «no comments» answer is a send, not an opinion: it is
        # counted on its own (docs/adr/0174 §4). A withdrawn opinion still went
        # out on its day (docs/adr/0092 §3) and stays counted, but not as on time.
        .exclude(kind__in=NOT_AN_OPINION_KINDS)
        .values("id", "matter_id", "sent_at", "sent_by_id", "channel", "status")
    ):
        if submission["matter_id"] not in known:
            continue
        facts.append(
            OpinionFact(
                matter=known[submission["matter_id"]],
                sent_on=timezone.localdate(submission["sent_at"]),
                deadline=answered_by_submission.get(submission["id"]),
                source=SOURCE_SUBMISSION,
                actor_id=submission["sent_by_id"],
                record_id=f"submission:{submission['id']}",
                channel=submission["channel"] or "",
                withdrawn=submission["status"] == SubmissionStatus.WITHDRAWN,
            )
        )

    # 2. A request a person ended as answered, with no document.
    for row in ended:
        if row["submission_id"] or is_sync_ending(
            ended_by_id=row["ended_by_id"], note=row["note"], submission_id=row["submission_id"]
        ):
            continue
        if row["answer_kind"] == ResponseAnswerKind.ORAL:
            # An oral answer — a meeting, a call — ended the request and stays
            # in the Teema's history; it is not a written opinion (owner
            # decision J-05 / FUNB-01, r104; docs/adr/0214 amendment).
            continue
        facts.append(
            OpinionFact(
                matter=known[row["matter_id"]],
                # A written answer is counted on the day it went, as the person
                # stated it; a row from before the question was asked keeps the
                # day it was ended on (FUNB-01).
                sent_on=row["answered_on"] or timezone.localdate(row["ended_at"]),
                deadline=row["deadline"],
                source=SOURCE_ANSWERED,
                actor_id=row["ended_by_id"],
                record_id=f"answered:{row['id']}",
            )
        )

    # 3. The imported register's «välja saadetud». It does not say which opinion
    # it is about, so a Teema with a sent opinion this reader may not see is left
    # out, as in the old Excel layout (`legacy_workbook._imported_marks`).
    unseen = _teemad_with_unseen_opinions(user, scope)
    labels = {m.owner_key: m.owner for m in known.values()}
    native: dict[Any, list[int]] = {}
    for index, fact in enumerate(facts):
        native.setdefault(fact.matter.matter_id, []).append(index)
    for matter_id, outcome in current_opinion_outcomes(
        scope, fields=("sent_on", "request_deadline"), with_credit=True
    ).items():
        if outcome.outcome != OpinionOutcome.SENT or outcome.sent_on is None:
            continue
        if matter_id not in known or matter_id in unseen:
            continue
        sent_on: date = outcome.sent_on
        same = [
            index
            for index in native.get(matter_id, [])
            if abs((facts[index].sent_on - sent_on).days) <= SAME_ACT_DAYS
        ]
        if same:
            # The same act, already counted from Juristid's own record: a
            # person supplied the document for (or answered) the opinion the
            # register says went out, or a historical letter's own date sits a
            # few days from the register's (owner, 2026-11-17: within seven
            # days it is one opinion; docs/adr/0216 §5). The native fact keeps
            # the register's request deadline when it has none of its own, so
            # on-time and days-given figures lose nothing by the merge.
            index = min(same, key=lambda i: abs((facts[i].sent_on - sent_on).days))
            if facts[index].deadline is None and outcome.request_deadline is not None:
                facts[index] = replace(facts[index], deadline=outcome.request_deadline)
            # A confirmed sender of this act also credits the native record of it
            # where that names nobody — a historical Postipoiss letter (ADR 0259).
            credit = _credit_of(outcome)
            if credit is not None and facts[index].actor_id is None:
                facts[index] = _credited(facts[index], credit, labels)
            continue
        fact = OpinionFact(
            matter=known[matter_id],
            sent_on=outcome.sent_on,
            deadline=outcome.request_deadline,
            source=SOURCE_IMPORTED,
            record_id=f"outcome:{outcome.pk}",
        )
        credit = _credit_of(outcome)
        facts.append(fact if credit is None else _credited(fact, credit, labels))
    facts.sort(key=lambda fact: (fact.sent_on, fact.matter.reference, str(fact.matter.matter_id)))
    return facts


@dataclass(frozen=True)
class _Credit:
    """A confirmed sender, as `current_opinion_outcomes(with_credit=True)` reads it."""

    owner_id: Any
    owner_name: str
    owner_active: bool
    former_owner_name: str


def _credit_of(outcome: Any) -> _Credit | None:
    owner_id = getattr(outcome, "credit_owner_id", None)
    former = getattr(outcome, "credit_former_owner_name", None) or ""
    if owner_id is None and not former.strip():
        return None
    return _Credit(
        owner_id=owner_id,
        owner_name=getattr(outcome, "credit_owner_name", "")
        or getattr(outcome, "credit_owner_upn", "")
        or "",
        owner_active=bool(getattr(outcome, "credit_owner_active", False)),
        former_owner_name=former,
    )


def _credited(fact: OpinionFact, credit: _Credit, labels: dict[str, str]) -> OpinionFact:
    """``fact`` credited to the confirmed sender ``credit`` (docs/adr/0259).

    The Teema's facts are copied with that person as the owner, so Statistika,
    Osakond and the exports count the opinion for them without each knowing about
    credits; an account is also the fact's actor, which Minu statistika reads.
    The label is the one the population already uses for that person, so a former
    colleague stays one row.
    """
    if credit.owner_id is not None:
        name = credit.owner_name
        key = _owner_key(credit.owner_id, "")
        matter = replace(
            fact.matter,
            owner=labels.get(key) or name,
            owner_id=credit.owner_id,
            owner_key=key,
            owner_name=name,
            owner_active=credit.owner_active,
        )
        return replace(fact, matter=matter, actor_id=credit.owner_id, credited_to=key)
    name = " ".join(credit.former_owner_name.split())
    key = _owner_key(None, name)
    matter = replace(
        fact.matter,
        owner=labels.get(key) or name.split()[0],
        owner_id=None,
        owner_key=key,
        owner_name=name,
        owner_active=False,
    )
    return replace(fact, matter=matter, credited_to=key)


def declined_facts(user: Any, matters: dict[Any, MatterFacts] | None = None) -> list[DeclinedFact]:
    """Every request Koda decided not to answer that the reader may see; see `_declined_facts`.

    Kept and served as `opinion_facts` is.
    """
    from app.reporting import facts_cache

    if matters is not None and not _part_of_register(user, matters):
        return _declined_facts(user, matters)

    def build() -> list[DeclinedFact]:
        return _declined_facts(user)

    whole: list[DeclinedFact] = facts_cache.kept("declined_facts", user, build, list)
    if matters is None:
        return whole
    return [
        _on_callers_matter(fact, matters, {}) for fact in whole if fact.matter.matter_id in matters
    ]


def _declined_facts(user: Any, matters: dict[Any, MatterFacts] | None = None) -> list[DeclinedFact]:
    """Every request Koda decided not to answer, on a Teema the reader may see.

    Two records hold that decision, both this application's: a request a
    person ended as «otsustati mitte vastata» (`MatterResponseDeadline`,
    ``NOT_ANSWERING``, not the synchronisation's own ending), and the imported
    statement «ei saatnud» (`LovableOpinionOutcome`, current row,
    ``NOT_SENT``). One fact per Teema and day, as for sent opinions.
    """
    from app.legacy_import.lovable_sync import is_sync_ending
    from app.legacy_import.lovable_sync_models import OpinionOutcome, current_opinion_outcomes
    from app.matters.enums import ResponseDeadlineOutcome
    from app.matters.models import MatterResponseDeadline

    known = matters if matters is not None else matter_facts(user)
    if not known:
        return []
    scope = _scope(user, matters, known)
    facts: list[DeclinedFact] = []
    seen: set[tuple[Any, date | None]] = set()
    for row in MatterResponseDeadline.objects.filter(
        matter_id__in=scope, outcome=ResponseDeadlineOutcome.NOT_ANSWERING
    ).values("matter_id", "deadline", "submission_id", "ended_by_id", "note"):
        if row["matter_id"] not in known or is_sync_ending(
            ended_by_id=row["ended_by_id"], note=row["note"], submission_id=row["submission_id"]
        ):
            continue
        seen.add((row["matter_id"], row["deadline"]))
        facts.append(DeclinedFact(known[row["matter_id"]], row["deadline"], SOURCE_ANSWERED))
    for matter_id, outcome in current_opinion_outcomes(scope, fields=("request_deadline",)).items():
        if outcome.outcome != OpinionOutcome.NOT_SENT or matter_id not in known:
            continue
        when = outcome.request_deadline or known[matter_id].received
        if (matter_id, when) in seen:
            continue
        facts.append(DeclinedFact(known[matter_id], when, SOURCE_IMPORTED))
    return facts


def matter_deadlines(user: Any, matters: dict[Any, MatterFacts]) -> dict[Any, date]:
    """Each Teema's `Arvamuse tähtaeg`; see `_matter_deadlines`. Kept as `opinion_facts` is."""
    from app.reporting import facts_cache

    if not matters:
        return {}
    if not _part_of_register(user, matters):
        return _matter_deadlines(user, matters)

    def build() -> dict[Any, date]:
        return _matter_deadlines(user, matter_facts(user))

    whole: dict[Any, date] = facts_cache.kept("matter_deadlines", user, build, dict)
    return {key: deadline for key, deadline in whole.items() if key in matters}


def _matter_deadlines(user: Any, matters: dict[Any, MatterFacts]) -> dict[Any, date]:
    """Each Teema's `Arvamuse tähtaeg`: the open one, else the one last ended.

    For «how long was Koda given to answer», which is asked of every Teema
    that had a request — sent, not sent or still open. The rule is
    :func:`deadlines_given`; this reads it for the reader's own Teemad.
    """
    from app.matters.models import Matter

    if not matters:
        return {}
    return deadlines_given(_scope(user, matters, matters), matters, Matter.objects.visible_to(user))


def deadlines_given(scope: Any, wanted: Container[Any], visible: Any) -> dict[Any, date]:
    """The one rule for «how long was Koda given to answer» (QA w2-07).

    The open request is `Matter.response_deadline`; an ended one is the newest
    `MatterResponseDeadline`; a Teema imported already answered carries it on
    its imported statement (`request_deadline`). Each later source overrides
    the earlier one. Ülevaade, its group tables, «Küsi», the MCP statistics and
    Tegevus's «Aeg arvamuse koostamiseks» all read it, so the same Teema is
    given the same number of days everywhere.

    ``scope`` is what ``matter_id__in`` is asked with, ``wanted`` the Teemad
    kept, and ``visible`` the Matter queryset the reader may see.
    """
    from app.legacy_import.lovable_sync_models import LovableOpinionOutcome
    from app.matters.models import MatterResponseDeadline

    out: dict[Any, date] = {}
    for matter_id, deadline in (
        LovableOpinionOutcome.objects.filter(matter_id__in=scope, request_deadline__isnull=False)
        .order_by("matter_id", "recorded_at", "created_at")
        .values_list("matter_id", "request_deadline")
    ):
        if deadline is not None and matter_id in wanted:
            out[matter_id] = deadline
    for matter_id, deadline in (
        MatterResponseDeadline.objects.filter(matter_id__in=scope)
        .order_by("matter_id", "ended_at")
        .values_list("matter_id", "deadline")
    ):
        if matter_id in wanted:
            out[matter_id] = deadline
    for matter_id, deadline in visible.filter(
        pk__in=scope, response_deadline__isnull=False
    ).values_list("pk", "response_deadline"):
        if deadline is not None and matter_id in wanted:
            out[matter_id] = deadline
    return out


def sent_between(
    facts: list[OpinionFact], since: date, until: date | None = None, *, owner_id: Any = None
) -> list[OpinionFact]:
    """The facts sent from ``since`` to ``until`` (inclusive), optionally on one person's Teemad."""
    return [
        fact
        for fact in facts
        if fact.sent_on >= since
        and (until is None or fact.sent_on <= until)
        and (owner_id is None or fact.matter.owner_id == owner_id)
    ]


def rows_url(since: date, until: date | None = None, *, jurist: str = "") -> str:
    """Statistika's list of exactly the opinions sent between two days.

    `reporting:opinion_rows` accepts days from :data:`opinion_stats.FIRST_YEAR`
    to today, so the window is clamped to that span.
    """
    from urllib.parse import urlencode

    from django.urls import reverse

    from app.reporting.opinion_stats import FIRST_YEAR

    today = timezone.localdate()
    start = max(since, date(FIRST_YEAR, 1, 1))
    end = min(until or today, today)
    params = {"periood": "vali", "alates": start.isoformat(), "kuni": end.isoformat()}
    if jurist:
        params["jurist"] = jurist
    return f"{reverse('reporting:opinion_rows')}?{urlencode(params)}"
