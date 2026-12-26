"""An independent oracle for «Lovable is the source of truth» (audit §D.2).

A deliberately small re-statement of the business contract the owner approved
on 11.11.2026 (`JURISTID_LOVABLE_AUTHORITATIVE_APPROVAL.md` §1, recorded in the
repository as docs/adr/0213 and the module docstring of the engine it checks):
for every synchronised Teema, every Lovable-owned field reads what Lovable says.
It is the in-repo, synthetic twin of the round-4 operator checker
(`parity_check.py`), which stays the tool for production copies.

**Independence is the point.** It imports nothing from the synchronisation
(`app.legacy_import.lovable_*` — enforced by I-6 in `test_contract_invariants.py`)
and no domain service: it reads Juristid's rows through the model registry and
restates each rule here, from the approval and `vocabulary.py`. A rule the
engine and the oracle both get wrong in the same way is the one thing this
cannot catch; a rule only the engine gets wrong, it does.

What it compares (approval §1 «Lovable-owned fields»): title, owner, lifecycle
(open/closed, reason, continuation), stage, current step (exact text, day and
kind), the opinion outcome (sent on a day / «ei saatnud»), the open opinion
request, Koja ettepanek, received date, legal act, OneNote link and the
commencements Lovable states — and the former owner's name (owner decision
14.11.2026): Lovable's owner name when no active, assignable person answers to it,
otherwise empty. A value Juristid cannot represent is reported as
NOT_REPRESENTABLE, never as a difference (approval §4).

**A closure held for Juristid-only work** (TL-02, owner decision 12.11.2026):
when Lovable closes a Teema that still has work only Juristid holds — a planned
Tegevus, a «Koja arvamuse järelkontroll» (current or planned), a planned
«Kodulehe ülevaade», an open Kaasamine wait, none of them removed — the closure
is held, not applied: the Teema stays open and the work stays live. Such a
Teema's lifecycle and stage are HELD — never MATCH, and never silently dropped
— **provided the synchronisation recorded the hold** (a ``LOCAL_WORK_AT_CLOSURE``
decision on its newest reading). The step and the request are HELD only where
their own decision recorded the hold; otherwise they must read as Lovable
states them for the open Teema, so a wrong write during a hold is DIFFERENT.
Without the stage's record the lifecycle is DIFFERENT («held without a
recorded hold»). HELD counts as a difference
(`differences`): «no differences» means no held Teema either. The work is read
here from the rows themselves, restated from the decision — not the engine's
`juristid_only_work`.

**Corrections r99 (29.11.2026, ADR 0238 «r99»)** — the four oracle defects stored-snapshot
report #1 showed (1,065 of its 1,067 mismatches):

* **Owners resolve over the reviewed reference data** (`OwnerReference`), restated here, not
  borrowed from the engine: a pinned alias (`LovableOwnerAlias`), then the reviewed pairs the
  synchronisation states carry, then a display name — folded for case, repeated spaces and
  õäöüšž (docs/adr/0220 §3) — and only an active, assignable person is an answer. The
  former owner's name is expected only when no such person answers.
* **A stage link is one link**, however many bundles carry it (`verifier.view_from_snapshot`).
* **The OneNote link is compared trimmed only**: inner whitespace is part of a link.
* **Commencements on a Teema closed before and after the reading are not written by contract**
  (docs/adr/0213 §10.6 and §15): such a difference is `NOT_WRITTEN_CLOSED`, a permitted
  non-write — never MATCH (nothing was verified) and never DIFFERENT.
  r109 QA (5.12.2026): the same holds for the **stage** of such a Teema (docs/adr/0213
  §10.13; `CLOSED_NOT_WRITTEN`).

**Corrections r101 (30.11.2026, ADR 0238 «r101», audit r99 J-15)**:

* **No engine-written pairing is proof** (INTA-01). A name resolves over an alias a person
  pinned, or exactly one active account whose display name folds to it. A (source name,
  person) pair carried in a synchronisation state's owner baseline is written by the
  synchronisation itself; it only *explains* an owner the oracle cannot confirm
  (`UNCONFIRMED`): never MATCH, and an owner other than the one the pair names is still
  DIFFERENT.
* **Owners are compared by account, not by display name** (INTA-02).
* **«lõpetatud» is compared** (INTA-03, docs/adr/0213 §10.4 rule 4): any closure is it, so
  closed in Juristid is MATCH and open is DIFFERENT.
* **A blank OneNote link is compared** (INTA-04): blank in Lovable and none in Juristid is
  MATCH; a link Juristid still holds is DIFFERENT. Only a non-blank, non-https link is not
  representable.
* **Nothing in one row ends the comparison** (CODE-04): an impossible day is unreadable, and a
  Teema whose row cannot be read is NOT_COMPARED on its own.
* **Lovable's closing words are read as the contract reads them** (CODE-05 a, docs/adr/0213
  §10.4 rule 3: case and spacing aside, «rohkem pole tegevusi plaanis» included); a day with a
  closing full stop is a day (CODE-05 b); a commencement is a set (CODE-05 e, §10.6); a fixed
  commencement at a label outside Lovable's form vocabulary, and «Vastutaja puudub» in the
  owner column, are not decided here (`KNOWN_DIVERGENCES`).
* **Identity is checked, not assumed** (INTA-07): a state whose reference, or whose Teema's
  reference, is not the row's number is NOT_COMPARED.

**Owner decisions 30.11.2026 (r104, ADR 0238 «r104», J-15 D1–D6)**:

* **D1 A — a pinned alias confirms only with stated independent evidence**: its note starts
  «Tõend: <kind>: <reference>» (`EVIDENCE_KINDS`: an account record, a staff record, Lovable's
  own user record, a OneNote page, a document — never the synchronisation's pairing). An alias
  without it is UNVERIFIED and, like the engine's pairing, only explains its person
  (`UNCONFIRMED`).
* **D2** — quotes and a closing «.» or «!» around «ei saatnud» are «ei saatnud»
  (`not_sent_words`); any other punctuation is still held.
* **D3 A** — the older `hetkeseis` labels are the same stages (`vocabulary.LEGACY_HETKESEISUD`):
  stage, lifecycle and commencements are compared; «ootan jõustumist» is adopted.
* **D4** — «Vastutaja puudub» names no one in `vastutaja` too (`names_no_one`).
* **D5 / D6** — unchanged: a blank link Juristid still holds, and «lõpetatud» open in Juristid,
  are DIFFERENT.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from django.apps import apps

from app.legacy_import.parity import vocabulary

MATCH = "MATCH"
DIFFERENT = "DIFFERENT"
NOT_REPRESENTABLE = "NOT_REPRESENTABLE"
#: The closure Lovable states is held for Juristid-only work, with the hold recorded.
HELD = "HELD"
#: The ledger's code for that hold, restated (not imported from the engine).
LOCAL_WORK_HOLD = "LOCAL_WORK_AT_CLOSURE"
#: A Teema the oracle had to compare but could not: no synchronisation state, a
#: deleted Teema or no Lovable row. Always a failure — parity over nothing is no
#: evidence (`differences` returns it).
NOT_COMPARED = "NOT_COMPARED"

#: A difference the approved contract permits because the field is not written on a Teema
#: closed before and after the reading (docs/adr/0213 §10.6, §15). Not a match — nothing was
#: verified — and not a difference: the night was right not to write it.
NOT_WRITTEN_CLOSED = "NOT_WRITTEN_CLOSED"
#: The compared fields that contract leaves unwritten on such a Teema. Restated, not imported
#: (the engine's list also names the step and the request, which the oracle already expects
#: empty on a closed Teema). The stage too (r109 QA, 5.12.2026): a closed Teema stays in the
#: period it was closed in and no night moves it afterwards (docs/adr/0213 §10.13 «the stage
#: moves to Lovable's as an import … no night could move it afterwards»; the engine's
#: `_lifecycle_matches` does not compare a closed Teema's stage). Live case 2026_162: closed as
#: SUPERSEDED at «kooskõlastusringil», its successor came into force and Lovable moved the
#: predecessor to «jõustunud» too; the night rightly left it, and the r108 oracle called it a
#: MISMATCH. A Teema closed or reopened tonight is still compared.
CLOSED_NOT_WRITTEN = ("commencements", "stage")

#: Where the oracle deliberately does not decide, because the approved contract
#: does not state the rule and the engine's choice is its own. These values are
#: reported NOT_REPRESENTABLE — never MATCH or DIFFERENT — and listed here so the
#: places oracle and engine could disagree are written down, not hidden.
KNOWN_DIVERGENCES: dict[str, str] = {
    "step kind, other verb forms": "the engine also reads plural and infinitive forms "
    "(«ootame», «koostada», …) and the typo «ooatn» as a kind; the approval names only "
    "«the first word». Text and day are still compared.",
    "step kind, two kinds named": "a sentence naming a second kind beyond its first word "
    "(«Koostan arvamuse ja ootan …») is «Liik määramata» in the engine. Text and day "
    "are still compared.",
    "opinion, contradictory": "«ei saatnud» beside a sent day, or two different days in "
    "`valja` and `valja_kuupaev`: the engine holds (SENT_CONTRADICTORY).",
    "opinion, future day": "a sent day after today: the engine holds (SENT_DATE_IN_FUTURE).",
    "opinion, other forms": "`d.m.yy`, `d/m/yyyy`, «ei saatnud arvamust», free text: "
    "pending LV-03 (`vocabulary.TREATMENT`).",
    "opinion request, blank or passed": "the approval says a blank or a passed deadline "
    "never *ends* a request (asserted in LC-O1); whether one is *opened* is not compared.",
    "opinion, other punctuation around «ei saatnud»": "a leading «!», a comma, a colon, a "
    "question mark or an ellipsis around «ei saatnud» («ei saatnud?», «ei saatnud,»): the "
    "engine strips them and reads NOT_SENT; the owner decided only quotes and a closing «.» or "
    "«!» (30.11.2026, J-15 D2). Held.",
    "commencement, fixed day at an unknown label": "«Kindla kuupäevaga» at a `hetkeseis` that "
    "is neither one of Lovable's form labels nor one of the older labels the owner decided are "
    "the same stages (30.11.2026, J-15 D3): known or planned depends on a stage the oracle "
    "cannot read. Not compared.",
}
#: The other forms of the kind verbs: a sentence starting with one, or naming
#: one later, is not compared for its kind (`KNOWN_DIVERGENCES`).
OTHER_KIND_FORMS = frozenset(
    {
        "koostame", "koostada", "kirjutame", "kirjutada", "esitame", "esitada",
        "saadame", "saata", "ootame", "oodata", "ootel", "ooatn",
        "jälgime", "jälgida", "vaatame", "vaadata",
    }
)  # fmt: skip

#: Lovable's two finished stages and the reason each closes a Teema with
#: (approval §2: «jõustunud» closes, «rohkem ei tegele» is Koda's own stop).
FINISHED: dict[str, tuple[str, str]] = {
    "jõustunud": ("in_force", "COMPLETED"),
    "rohkem ei tegele": ("monitoring_stopped", "MONITORING_STOPPED"),
}
#: Lovable's words that close a Teema with a stated reason, compared with case and spacing
#: set aside (docs/adr/0213 §10.4 rules 2–3, restated: the two finished stages and Koda's own
#: disposition-only words «rohkem pole tegevusi plaanis»). Only the exact form-stage spelling
#: also states a stage (`vocabulary.TREATMENT`); any other spelling keeps the stage (CODE-05 a).
CLOSING_WORDS: dict[str, str] = {
    "jõustunud": "COMPLETED",
    "rohkem ei tegele": "MONITORING_STOPPED",
    "rohkem pole tegevusi plaanis": "MONITORING_STOPPED",
}
#: «lõpetatud»: Lovable says finished and states no reason, so any closure is it and an open
#: Teema is a difference (docs/adr/0213 §10.4 rule 4; INTA-03).
FINISHED_NO_REASON = "lõpetatud"
#: The lifecycle a «lõpetatud» row expects: closed, any reason, any continuation.
ANY_CLOSURE = "ANY_CLOSURE"
#: The stages at which a fixed commencement day is the law's own day (adopted):
#: anywhere else it is a plan (approval §1 «Commencement dates»).
ADOPTED = ("jõustumise ootel", "jõustunud", "ootan jõustumist")


#: Lovable's words for «no one» as an owner (`topic_operative_vastutaja`), folded.
NO_ONE = "vastutaja puudub"


def names_no_one(name: Any) -> bool:
    """Whether an owner cell says «no one»: «Vastutaja puudub», case, spacing and a closing full
    stop aside — in `uus_vastutaja` (Lovable's own rule) and in `vastutaja` (owner decision
    30.11.2026, J-15 D4)."""
    return _text(name).casefold().rstrip(".") == NO_ONE


def closing_reason(status: Any) -> str | None:
    """The reason Lovable's `hetkeseis` closes a Teema with, if it states one."""
    return CLOSING_WORDS.get(_text(status).casefold())


#: The step-kind rule (approval §1: «the first word; if unclear, Liik määramata»).
FIRST_WORD_KIND: dict[str, str] = {
    "koostan": "DO",
    "kirjutan": "DO",
    "esitan": "DO",
    "saadan": "DO",
    "ootan": "WAIT",
    "jälgin": "MONITOR",
    "vaata": "MONITOR",
    "vaatan": "MONITOR",
}
UNCLEAR_KIND = "SOURCE"  # «Liik määramata»


@dataclass(frozen=True)
class Comparison:
    reference: str
    field: str
    verdict: str
    lovable: Any
    juristid: Any


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


#: The owner-name folding the alias contract states (docs/adr/0220 §3): case, repeated spaces
#: and õäöüšž are ignored — no other diacritic, so the oracle treats as one name exactly the
#: spellings the contract says are one name.
_FOLD = str.maketrans("õäöüšž", "oaousz")


def name_fold(value: Any) -> str:
    return _text(unicodedata.normalize("NFC", str(value or ""))).casefold().translate(_FOLD)


#: The roles that may hold current work, restated from the accounts rule: a specialist or a
#: department head, active, neither staff nor superuser.
ASSIGNABLE_ROLES = frozenset({"SPECIALIST", "DEPARTMENT_HEAD"})
UNRESOLVED = "UNRESOLVED"
NOT_ASSIGNABLE = "NOT_ASSIGNABLE"
#: No pinned alias or account answers to the name, but the synchronisation's own owner
#: baselines pair it with exactly one person (INTA-01): the oracle cannot confirm who the name
#: is, so an owner that is that person is explained — never MATCH.
UNCONFIRMED = "UNCONFIRMED"


def assignable(user: Any) -> bool:
    return bool(
        user is not None
        and getattr(user, "is_active", False)
        and not getattr(user, "is_staff", False)
        and not getattr(user, "is_superuser", False)
        and str(getattr(user, "role", "") or "") in ASSIGNABLE_ROLES
    )


#: How a pinned alias records the independent evidence of who a Lovable name is (owner decision
#: 30.11.2026, J-15 D1 option A): its note starts «Tõend: <kind>: <reference>». Only these kinds
#: are evidence — each a record the synchronisation never writes. The engine's own pairings
#: (a state's owner baseline, a night's decision) are deliberately not a kind.
EVIDENCE_KINDS: dict[str, str] = {
    "konto": "the person's Juristid or Microsoft 365 account record (sign-in name, e-mail)",
    "personal": "the Chamber's staff record (who worked here, under which name)",
    "lovable": "Lovable's own user or profile record (the name its account signs in with)",
    "onenote": "the OneNote register page or section the name was written on",
    "dokument": "a document naming the person under that name (letter, opinion, minutes)",
}
_EVIDENCE = re.compile(r"^\s*tõend\s*:\s*([a-zõäöü]+)\s*:\s*(\S.*)$", re.IGNORECASE | re.DOTALL)
#: An alias's evidence status in the oracle: confirmed by a stated independent record, or not.
ALIAS_CONFIRMED = "CONFIRMED"
ALIAS_UNVERIFIED = "UNVERIFIED"


def alias_evidence(note: Any) -> tuple[str, str] | None:
    """``(kind, reference)`` when a pinned alias's note states independent evidence of who the
    name is (`EVIDENCE_KINDS`), else ``None`` — the alias is then UNVERIFIED."""
    found = _EVIDENCE.match(str(note or ""))
    if not found or found[1].casefold() not in EVIDENCE_KINDS:
        return None
    reference = _text(found[2])
    # Three visible characters at least: something a person can look up.
    return (found[1].casefold(), reference) if len(reference.replace(" ", "")) >= 3 else None


class OwnerReference:
    """Lovable owner name → one Juristid person, from data a person confirmed.

    Independent of the engine (I-6): it reads the tables people write — pinned aliases and
    the accounts — and restates the rule over them. It never reads a decision, a verdict or
    a hold, and calls no synchronisation code.

    1. a pinned alias (`LovableOwnerAlias`) whose note states independent evidence
       (`alias_evidence`, r104 J-15 D1): that person if active, else no answer. An alias with
       no such evidence is UNVERIFIED: it names its person as ``UNCONFIRMED`` (explained,
       never MATCH), exactly as an engine pairing does;
    2. exactly one active account whose display name folds to the same name.

    Two candidates is no answer; a person who may not hold current work is
    ``NOT_ASSIGNABLE``.

    **The synchronisation's owner baselines are not proof** (r101, INTA-01). The (source
    name, person) pair each state carries in ``applied["owner"]`` is seeded by the import and
    then rewritten by every applied night, so a pairing the engine got wrong would confirm
    itself. A name only those pairs answer (exactly one person; an operator's ``resolved``
    choice and an ``import_held`` pairing are not pairings of who a name is) is
    ``UNCONFIRMED`` and names the paired person: `compare` explains an owner who is that
    person and never calls it a match. Pinning the name as an alias makes it verifiable."""

    def __init__(self, states: Iterable[Any]) -> None:
        user_model = apps.get_model("accounts", "User")
        alias_model = apps.get_model("legacy_import", "LovableOwnerAlias")
        self.users = {str(u.pk): u for u in user_model.objects.all()}
        self.aliases: dict[str, str] = {}
        self.unverified_aliases: dict[str, str] = {}
        for name, user_id, note in alias_model.objects.values_list("name", "user_id", "note"):
            target = self.aliases if alias_evidence(note) else self.unverified_aliases
            target[name_fold(name)] = str(user_id)
        pairs: dict[str, set[str]] = {}
        for state in states:
            owner = (state.applied or {}).get("owner") or {}
            if owner.get("resolved") or owner.get("import_held"):
                continue
            if owner.get("source") and owner.get("target") not in (None, "?"):
                pairs.setdefault(name_fold(owner["source"]), set()).add(str(owner["target"]))
        self.pairs = pairs

    def resolve(self, name: str) -> tuple[Any, str]:
        """``(person, "")``, ``(None, UNRESOLVED)``, ``(person, NOT_ASSIGNABLE)`` or
        ``(paired person, UNCONFIRMED)`` — the last never a confirmation (INTA-01)."""
        key = name_fold(name)
        if not key:
            return None, UNRESOLVED
        ids: set[str]
        if key in self.aliases:
            ids = {self.aliases[key]}
        elif key in self.unverified_aliases:
            # Pinned by a person but with no stated evidence (J-15 D1): the night reads it
            # first, so it names the person the night will have written — explained, never a
            # confirmation.
            person = self.users.get(self.unverified_aliases[key])
            if person is not None and assignable(person):
                return person, UNCONFIRMED
            return None, UNRESOLVED
        else:
            ids = {pk for pk, u in self.users.items() if name_fold(u.display_name) == key}
            if not ids and len(self.pairs.get(key, ())) == 1:
                (paired,) = self.pairs[key]
                person = self.users.get(paired)
                if person is not None and person.is_active and assignable(person):
                    return person, UNCONFIRMED
                return None, UNRESOLVED
        found = [self.users[pk] for pk in ids if pk in self.users and self.users[pk].is_active]
        if len(found) != 1:
            return None, UNRESOLVED
        return (found[0], "") if assignable(found[0]) else (found[0], NOT_ASSIGNABLE)


def _day(value: Any) -> str | None:
    if not value:
        return None
    text = str(value)[:10]
    return text if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) and _real_day(text) else None


def _real_day(text: str) -> bool:
    """Whether an ISO-shaped day exists on the calendar («2026-02-31» does not: CODE-04)."""
    try:
        dt.date.fromisoformat(text)
    except ValueError:
        return False
    return True


def step_kind(text: str) -> str:
    words = re.findall(r"[\wÕÄÖÜõäöüŠšŽž]+", text.casefold())
    return FIRST_WORD_KIND.get(words[0], UNCLEAR_KIND) if words else UNCLEAR_KIND


def kind_is_comparable(text: str) -> bool:
    """Whether the approval's first-word rule alone decides the kind (`KNOWN_DIVERGENCES`)."""
    words = re.findall(r"[\wÕÄÖÜõäöüŠšŽž]+", text.casefold())
    if not words or words[0] in OTHER_KIND_FORMS:
        return False
    named = {FIRST_WORD_KIND[w] for w in words if w in FIRST_WORD_KIND}
    return len(named) <= 1 and not any(w in OTHER_KIND_FORMS for w in words[1:])


#: The quotes that may stand around «ei saatnud» (owner decision 30.11.2026, J-15 D2).
QUOTES = "\"'«»„“”‘’"


def not_sent_words(valja: Any) -> str:
    """`valja` as the contract reads it for «ei saatnud»: case and spacing aside, quotes around
    the words and a closing «.» or «!» set aside (ADR 0213 §10.5 «EI SAATNUD.»; owner decision
    30.11.2026, J-15 D2). Any other punctuation stays (`KNOWN_DIVERGENCES`)."""
    words = _text(valja).casefold()
    previous = None
    while words != previous:
        previous = words
        words = words.strip(QUOTES).rstrip(".!").strip()
    return words


#: A day and nothing else but its time: «2026-03-12», «2026-03-12T09:00:00+00:00», «12.3.2026».
SENT_DAY_ALONE = re.compile(
    r"\d{4}-\d\d-\d\d([T ]\d\d:\d\d[\d:.,]*\s*(Z|[+-]\d\d(:?\d\d)?)?)?"
    r"|\d{1,2}\.\d{1,2}\.\d{4}\.?"
)


def sent_statement(
    valja: Any, valja_kuupaev: Any, *, today: dt.date | None = None
) -> tuple[str, str | None] | None:
    """What Lovable says about the opinion, as far as the approved contract
    reads it: ``("SENT", day)``, ``("NOT_SENT", None)``, ``None`` for nothing
    said, or ``("HELD", None)`` where the oracle does not decide (pending
    forms, contradictions, a future day — `KNOWN_DIVERGENCES`)."""
    words = not_sent_words(valja)
    stated = _day(valja_kuupaev)
    if stated is None and _text(valja_kuupaev):
        return ("HELD", None)  # a sent day that is no day (CODE-04)
    if words == "ei saatnud":
        return ("HELD", None) if stated else ("NOT_SENT", None)
    in_valja = _day(valja)
    if in_valja is None and valja:
        # d.m.yyyy, and with a closing full stop (CODE-05 b: the full stop is set aside
        # exactly as it is for «ei saatnud.» above). An impossible day («31.2.2026») is
        # no day: the statement is unreadable and held (CODE-04), never an error.
        found = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})\.?", _text(valja))
        if found:
            written = f"{found[3]}-{int(found[2]):02d}-{int(found[1]):02d}"
            in_valja = written if _real_day(written) else None
    if stated and in_valja and stated != in_valja:
        return ("HELD", None)
    if in_valja and stated is None and not SENT_DAY_ALONE.fullmatch(_text(valja)):
        return ("HELD", None)  # words after the day say something the day alone does not
    day = stated or in_valja
    if day:
        if today is not None and dt.date.fromisoformat(day) > today:
            return ("HELD", None)
        return ("SENT", day)
    if _text(valja):
        return ("HELD", None)
    return None


def expected(
    row: Mapping[str, Any],
    *,
    commencements: Iterable[Mapping[str, Any]],
    successor_ids: list[str],
    today: dt.date,
    assume_open: bool = False,
) -> dict[str, Any]:
    """Every Lovable-owned field as Juristid must hold it, from Lovable's row alone.

    Values are Juristid's own words (stage keys, dispositions, kinds) so that
    `observed` can be compared to it directly; a person is named by the name
    Lovable writes and resolved in `compare`."""
    status = _text(row.get("hetkeseis"))
    # A form label or one of the older labels the owner decided are the same stages (J-15 D3).
    stage = vocabulary.stage_of(status)
    if successor_ids:
        lifecycle: Any = {
            "open": False,
            "disposition": "SUPERSEDED",
            "successor": successor_ids[0] if len(successor_ids) == 1 else NOT_REPRESENTABLE,
        }
    elif closing_reason(status):
        lifecycle = {"open": False, "disposition": closing_reason(status), "successor": None}
    elif status.casefold() == FINISHED_NO_REASON:
        lifecycle = ANY_CLOSURE
    elif stage is not None:
        lifecycle = {"open": True, "disposition": "", "successor": None}
    else:
        lifecycle = NOT_REPRESENTABLE

    # ``assume_open``: the step and the request as Lovable states them for an
    # open Teema — what a held closure keeps comparing (TL-02).
    is_open = assume_open or (isinstance(lifecycle, dict) and lifecycle["open"])
    text = _text(row.get("jargmiseks"))
    step: Any = None
    if is_open and text:
        step = {
            "text": text,
            "day": _day(row.get("tegevuse_tahtaeg")),
            "kind": step_kind(text) if kind_is_comparable(text) else NOT_REPRESENTABLE,
        }
    elif is_open:
        step = NOT_REPRESENTABLE  # a blank sentence: the request rule decides (LS-05)

    said = sent_statement(row.get("valja"), row.get("valja_kuupaev"), today=today)
    outcome: Any = NOT_REPRESENTABLE if said and said[0] == "HELD" else said
    request_day = _day(row.get("arvamuse_tahtaeg"))
    request: Any
    if said and said[0] in ("SENT", "NOT_SENT"):
        request = None  # a sent date or «ei saatnud» ends Lovable's request
    elif is_open and request_day and dt.date.fromisoformat(request_day) >= today:
        request = request_day
    else:
        request = NOT_REPRESENTABLE  # blank or passed: never ends, never opens

    act = _text(row.get("oigusakt"))
    act_treatment = vocabulary.TREATMENT.get(("oigusakt", act))
    legal_act: Any = (
        [act_treatment[1]] if act_treatment and act_treatment[0] == "MAPPED" else NOT_REPRESENTABLE
    )
    # Trimmed only: whitespace inside a link is part of it (r99, defect D). A blank link is a
    # statement too — Lovable has none — and is compared (r101, INTA-04); only a non-blank link
    # that is not https cannot be represented.
    link = str(row.get("onenote_link") or "").strip()
    onenote: Any = link if not link or link.startswith("https://") else NOT_REPRESENTABLE

    # Whether the oracle can read the stage the commencement kind depends on: a form stage,
    # a closing word or «lõpetatud». Any other label is outside the vocabulary snapshot.
    stage_known = (
        not status
        or stage is not None
        or closing_reason(status) is not None
        or status.casefold() == FINISHED_NO_REASON
    )
    stated: Any = []
    for item in commencements:
        liik = _text(item.get("liik"))
        note = _text(item.get("tapsustus"))
        day = _day(item.get("kuupaev"))
        if liik.startswith("Üldises"):
            stated.append(("MatterEffectiveDate", "GENERAL_ORDER", None, note))
        elif liik.startswith("Kindla") and not stage_known:
            # Known or planned depends on a stage the oracle cannot read (CODE-05 c,
            # `KNOWN_DIVERGENCES`): stated, never compared.
            stated = NOT_REPRESENTABLE
            break
        elif liik.startswith("Kindla") and status in ADOPTED:
            stated.append(("MatterEffectiveDate", "KNOWN_DATE", day, note))
        elif liik.startswith("Kindla"):
            stated.append(("MatterImportantDate", "PLANNED_COMMENCEMENT", day, note))
        elif liik.startswith("Eeldatava"):
            stated.append(("MatterImportantDate", "ESTIMATED_COMMENCEMENT", day, note))
        elif liik == "Teadmata" and day is None and not note:
            continue  # LV-02 (decided 15.11.2026): «Teadmata» states no commencement
        else:
            stated = NOT_REPRESENTABLE  # «Teadmata» with a day or note
            break
    owner_name = _text(row.get("uus_vastutaja")) or _text(row.get("vastutaja"))
    # «Vastutaja puudub» names no one, in either column (owner decision 30.11.2026, J-15 D4).
    named = "" if names_no_one(owner_name) else owner_name
    if isinstance(stated, list):
        # A set compared by (kind, day, scope note): a row Lovable repeats is one
        # commencement (docs/adr/0213 §10.6; CODE-05 e).
        stated = list(dict.fromkeys(stated))
    former: Any = named
    return {
        "title": _text(row.get("teema")),
        "owner": owner_name,
        # Restated against the users in `compare`, beside the owner.
        "former_owner": former,
        "lifecycle": lifecycle,
        "stage": stage if stage is not None else NOT_REPRESENTABLE,
        "step": step,
        "opinion_outcome": outcome,
        "opinion_request": request,
        "koda": bool(row.get("koja_ettepanek")),
        "received": _day(row.get("sisse")),
        "legal_act": legal_act,
        "onenote_link": onenote,
        "commencements": sorted(stated, key=str) if isinstance(stated, list) else stated,
    }


def observed(matter: Any, *, exclude_dates: Iterable[Any] = ()) -> dict[str, Any]:
    """The same fields as Juristid holds them, read row by row."""
    next_action = apps.get_model("workflow", "NextAction")
    effective = apps.get_model("intelligence", "MatterEffectiveDate")
    important = apps.get_model("intelligence", "MatterImportantDate")
    reference_model = apps.get_model("legacy_import", "MatterSourceReference")
    outcome_model = apps.get_model("legacy_import", "LovableOpinionOutcome")
    skip = {str(pk) for pk in exclude_dates}

    step = next_action.objects.filter(matter=matter, status="OPEN").first()
    newest = (
        outcome_model.objects.filter(matter=matter).order_by("-recorded_at", "-created_at").first()
    )
    outcome = None
    if newest is not None and newest.outcome != "CLEARED":
        outcome = (newest.outcome, newest.sent_on.isoformat() if newest.sent_on else None)
    link = (
        reference_model.objects.filter(matter=matter, source_system="LOVABLE")
        .order_by("-created_at")
        .values_list("onenote_url", flat=True)
        .first()
    )
    dates = [
        (
            "MatterEffectiveDate",
            r.kind,
            r.date_value.isoformat() if r.date_value else None,
            _text(r.description),
        )
        for r in effective.objects.filter(matter=matter, status="ACTIVE", removed_at__isnull=True)
        if str(r.pk) not in skip
    ] + [
        (
            "MatterImportantDate",
            r.kind,
            r.date_value.isoformat() if r.date_value else None,
            _text(r.note),
        )
        for r in important.objects.filter(
            matter=matter,
            status="ACTIVE",
            removed_at__isnull=True,
            kind__in=("PLANNED_COMMENCEMENT", "ESTIMATED_COMMENCEMENT"),
        )
        if str(r.pk) not in skip
    ]
    return {
        "title": _text(matter.title),
        # The account, not its display name: a namesake is another person (INTA-02).
        "owner": str(matter.owner_id) if matter.owner_id else None,
        "former_owner": _text(matter.former_owner_name),
        "lifecycle": {
            "open": bool(matter.is_open),
            "disposition": str(matter.disposition or ""),
            "successor": str(matter.superseded_by_id) if matter.superseded_by_id else None,
        },
        "stage": matter.stage.key if matter.stage_id else None,
        "step": {
            "text": _text(step.text),
            "day": step.target_date.isoformat() if step.target_date else None,
            "kind": str(step.kind),
        }
        if step is not None
        else None,
        "opinion_outcome": outcome,
        "opinion_request": matter.response_deadline.isoformat()
        if matter.response_deadline
        else None,
        "koda": matter.track == "KODA_INITIATIVE",
        "received": matter.received_date.isoformat() if matter.received_date else None,
        "legal_act": sorted(matter.legal_instruments.values_list("key", flat=True)),
        "onenote_link": link or "",
        "commencements": sorted(dates, key=str),
    }


def juristid_only_work(matter: Any) -> dict[str, int]:
    """The live work only Juristid holds, read from the rows (owner decision 12.11.2026).

    Not Lovable's current step (an OPEN step that is not a follow-up check):
    that is Lovable's own `jargmiseks`."""
    next_action = apps.get_model("workflow", "NextAction")
    overview = apps.get_model("matters", "MatterWebsiteOverview")
    engagement = apps.get_model("matters", "MatterEngagement")
    return {
        "planned": next_action.objects.filter(
            matter=matter, status="PLANNED", follow_up__isnull=True
        ).count(),
        "checks": next_action.objects.filter(
            matter=matter, status__in=("OPEN", "PLANNED"), follow_up__isnull=False
        ).count(),
        "overviews": overview.objects.filter(
            matter=matter, status="PLANNED", removed_at__isnull=True
        ).count(),
        "waits": engagement.objects.filter(
            matter=matter,
            lifecycle_tracked=True,
            feedback_closed_at__isnull=True,
            removed_at__isnull=True,
        ).count(),
    }


def recorded_holds(state: Any) -> set[str]:
    """The fields the newest reading recorded as held for local work."""
    decision = apps.get_model("legacy_import", "LovableSyncDecision")
    return set(
        decision.objects.filter(
            state=state,
            run_id=state.observed_run_id,
            outcome="REVIEW_REQUIRED",
            reason=LOCAL_WORK_HOLD,
        ).values_list("field", flat=True)
    )


#: Which recorded hold explains which compared field.
HOLD_EXPLAINS = {
    "lifecycle": ("stage",),
    "stage": ("stage",),
    "step": ("next_action_text", "next_action_date"),
    "opinion_request": ("opinion_deadline",),
}


def compare(
    lovable: Any,
    *,
    today: dt.date,
    references: Iterable[str] | None = None,
    exclude_dates: Iterable[Any] = (),
    closed_by: dt.datetime | None = None,
) -> list[Comparison]:
    """Every Lovable-owned field of every synchronised Teema, Lovable against Juristid.

    ``lovable`` is the fake's live state (its ``rows``, ``commencements`` and
    ``stage_links``) — what a fresh reading would return. Identity is the
    synchronisation state's `source_id` (the one stable key both sides share).

    **Which Teemad must be compared:** ``references`` when given, otherwise
    every operational topic Lovable lists plus every Teema a synchronisation
    state names. Each yields its fields, or one `NOT_COMPARED` row when its
    state was dropped, its Teema deleted or its Lovable row is gone — never
    nothing (P2-1: parity over a vanished Teema is no evidence).

    ``closed_by``: when the compared reading was taken (default: the view's ``taken_at``). A
    Teema closed in Juristid before it — or with no closing time, closed since its import —
    and still closed was closed before and after that night, so a commencement difference on
    it is `NOT_WRITTEN_CLOSED`. Without a reading time only a Teema with no closing time is."""
    if closed_by is None:
        # Read off the instance itself: a live source (the contract fake) records any unknown
        # attribute asked of it as an attempted call (LC-R1), so it is never asked.
        closed_by = getattr(lovable, "__dict__", {}).get("taken_at")
    state_model = apps.get_model("legacy_import", "LovableSyncState")
    all_states = list(state_model.objects.select_related("matter"))
    owners = OwnerReference(all_states)
    states = {str(s.source_id): s for s in all_states if s.matter.deleted_at is None}
    by_reference = {s.reference for s in all_states}
    deleted = {
        f"{year}_{number}"
        for year, number in apps.get_model("matters", "Matter")
        ._base_manager.filter(deleted_at__isnull=False)
        .values_list("reference_year", "reference_number")
    }
    rows_by_nr = {row["nr"]: (source, row) for source, row in lovable.rows.items()}
    if references is not None:
        wanted = set(references)
    else:
        wanted = {r["nr"] for r in lovable.rows.values() if r.get("operatiivne_ulatus")}
        wanted |= by_reference
    matter_of = {source: str(state.matter_id) for source, state in states.items()}
    commencements: dict[str, list[Any]] = {}
    for item in lovable.commencements:
        commencements.setdefault(item.get("topic_id"), []).append(item)
    next_topics: dict[str, list[str]] = {}
    for link in lovable.stage_links:
        next_topics.setdefault(link.get("prev_topic_id"), []).append(link["next_topic_id"])
    out: list[Comparison] = []
    for reference in sorted(wanted):
        source, row = rows_by_nr.get(reference, ("", None))
        state = states.get(source)
        if row is None or state is None:
            if row is None:
                why = "no Lovable row"
            elif reference in deleted:
                why = "the Teema was deleted"
            else:
                why = "no synchronisation state"
            out.append(Comparison(reference, "*", NOT_COMPARED, why, None))
            continue
        matter_reference = f"{state.matter.reference_year}_{state.matter.reference_number}"
        if reference not in (state.reference, matter_reference) or (
            state.reference != matter_reference
        ):
            # The id joins the row to a state, but the numbers disagree (INTA-07): an identity
            # the oracle cannot confirm is not compared — never a silent match.
            out.append(Comparison(reference, "*", NOT_COMPARED, "identity mismatch", None))
            continue
        try:
            out.extend(
                _compare_one(
                    reference,
                    source,
                    row,
                    state,
                    commencements=commencements.get(source, []),
                    next_topics=next_topics.get(source, []),
                    owners=owners,
                    matter_of=matter_of,
                    today=today,
                    exclude_dates=exclude_dates,
                    closed_by=closed_by,
                )
            )
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            # One unreadable row never ends the comparison (CODE-04): that Teema alone is
            # not compared, by name, and every other Teema still is.
            out.append(
                Comparison(
                    reference, "*", NOT_COMPARED, f"unreadable: {type(error).__name__}", None
                )
            )
    return out


def _compare_one(
    reference: str,
    source: str,
    row: Mapping[str, Any],
    state: Any,
    *,
    commencements: list[Any],
    next_topics: list[str],
    owners: OwnerReference,
    matter_of: dict[str, str],
    today: dt.date,
    exclude_dates: Iterable[Any],
    closed_by: dt.datetime | None,
) -> list[Comparison]:
    """One Teema's fields, Lovable against Juristid (`compare`)."""
    successors = sorted(matter_of.get(topic, NOT_REPRESENTABLE) for topic in next_topics)
    want = expected(
        row,
        commencements=sorted(commencements, key=lambda c: c["position"]),
        successor_ids=successors,
        today=today,
    )
    if NOT_REPRESENTABLE in successors and isinstance(want["lifecycle"], dict):
        want["lifecycle"] = NOT_REPRESENTABLE
    have = observed(state.matter, exclude_dates=exclude_dates)
    _expect_owner(want, have, owners)
    if want["lifecycle"] == ANY_CLOSURE:
        # «lõpetatud»: any closure is it; open is a difference (INTA-03).
        want["lifecycle"] = (
            dict(have["lifecycle"])
            if not have["lifecycle"]["open"]
            else {"open": False, "disposition": ANY_CLOSURE, "successor": None}
        )
    held: set[str] = set()
    if (
        isinstance(want["lifecycle"], dict)
        and not want["lifecycle"]["open"]
        and want["lifecycle"]["disposition"] != ANY_CLOSURE
        and have["lifecycle"]["open"]
        and any(juristid_only_work(state.matter).values())
    ):
        recorded = recorded_holds(state)
        if "stage" in recorded:
            # Held, as recorded: only what a recorded hold explains is HELD.
            # A step or request with no hold of its own must still read as
            # Lovable states it for the open Teema — a wrong write during
            # the hold is DIFFERENT, never swallowed.
            held = {name for name, fields in HOLD_EXPLAINS.items() if set(fields) & recorded}
            as_open = expected(
                row,
                commencements=[],
                successor_ids=[],
                today=today,
                assume_open=True,
            )
            for name in ("step", "opinion_request"):
                if name not in held:
                    want[name] = as_open[name]
        else:
            have["lifecycle"] = {**have["lifecycle"], "hold": "held without a recorded hold"}
    elif not (isinstance(want["lifecycle"], dict) and want["lifecycle"]["open"]):
        # A closed Teema has no current step and no open request (approval §1).
        want["step"], want["opinion_request"] = None, None
    step = want["step"]
    if isinstance(step, dict) and step["kind"] == NOT_REPRESENTABLE:
        # Text and day are still compared; only the kind is not (KNOWN_DIVERGENCES).
        want["step"] = {k: v for k, v in step.items() if k != "kind"}
        if isinstance(have["step"], dict):
            have["step"] = {k: v for k, v in have["step"].items() if k != "kind"}
    matter = state.matter
    closed_throughout = not matter.is_open and (
        matter.closed_at is None or (closed_by is not None and matter.closed_at <= closed_by)
    )
    out: list[Comparison] = []
    for name, value in want.items():
        if name in held:
            verdict = HELD
        elif value == NOT_REPRESENTABLE:
            verdict = NOT_REPRESENTABLE
        elif value == have[name]:
            verdict = MATCH
        elif name in CLOSED_NOT_WRITTEN and closed_throughout:
            verdict = NOT_WRITTEN_CLOSED
        else:
            verdict = DIFFERENT
        out.append(Comparison(reference, name, verdict, value, have[name]))
    return out


def _expect_owner(want: dict[str, Any], have: dict[str, Any], owners: OwnerReference) -> None:
    """The owner and the former owner's name Lovable's owner name asks for, by account.

    * a person a pinned alias or an account confirms: that account, and no former name;
    * no assignable person answers: no owner is stated and the name is kept as the former
      owner, open or closed (owner decision 14.11.2026); no one named, nothing kept;
    * only the synchronisation's own pairing answers (`UNCONFIRMED`, INTA-01): an owner who is
      the paired person, with no former name, is explained — not a match, the oracle cannot
      confirm who the name is; anything else is read as «no one answers», so another person,
      or a lost name, is still a difference."""
    name = want["former_owner"]
    person, why = owners.resolve(name)
    if person is not None and not why:
        want["owner"], want["former_owner"] = str(person.pk), ""
        return
    want["owner"] = NOT_REPRESENTABLE
    if why == UNCONFIRMED and have["owner"] == str(person.pk) and not have["former_owner"]:
        want["former_owner"] = NOT_REPRESENTABLE


def differences(lovable: Any, **kw: Any) -> list[Comparison]:
    """Every field that differs or is held, and every Teema that could not be
    compared: a held closure is never «no difference»."""
    return [c for c in compare(lovable, **kw) if c.verdict in (DIFFERENT, NOT_COMPARED, HELD)]
