"""What Haldus → Lovable says about the synchronisation and the parity check (r98 final).

A pure reader of records that already exist: `LovableSyncRun` (the run ledger and its counts) and
`LovableParityReport` (the independent verification). It calls no source, writes nothing and
names no Teema's words — only references and field names.

Two different things are kept apart on purpose:

* **Synchronisation success** — the run finished and wrote what its breakers allowed (a fact
  about the *process*).
* **Independent verification** — the oracle's comparison of Lovable's values with Juristid's
  (a fact about the *data*), with: which reading it compared and when it was taken, when the
  comparison happened, whether it covered the whole population or a sample (and how large, out
  of how many), the five verdict counts, and whether it is *current*, *outdated* or *incomplete*.

A clean sample is never presented as register parity; a held or unverified difference never
disappears into a green status; an empty comparison is never a success.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from django.utils import timezone

from app.legacy_import.lovable_sync import NO_BACKUP
from app.legacy_import.lovable_sync_models import (
    SYNC_TRIGGERS,
    LovableParityReport,
    LovableSyncRun,
    SyncMode,
    SyncRunStatus,
    SyncTrigger,
)

#: A fresh reading older than this is outdated: Lovable has probably moved since.
FRESH_STALE_AFTER = dt.timedelta(hours=36)
#: A stored (night's) reading older than this is outdated even when no newer night succeeded
#: (r101, INTA-05): the next night was due, so the comparison no longer describes the register.
#: The nightly job's own staleness (`lovable_sync.STALE_AFTER`, 26 h), restated.
SNAPSHOT_STALE_AFTER = dt.timedelta(hours=26)
#: How many (reference, field) rows one panel lists (the rest are counted).
MAX_LISTED = 100

CURRENT, OUTDATED, INCOMPLETE = "current", "outdated", "incomplete"
#: The panel's headline for one verification, never green unless everything below holds.
VERIFIED, CLEAN_SAMPLE, HELD, MISMATCH, UNVERIFIED, CHANGED, NOT_MADE, EMPTY, STALE_CLEAN = (
    "verified",
    "clean_sample",
    "held",
    "mismatch",
    "unverified",
    "changed",
    "not_made",
    "empty",
    "stale_clean",
)
#: QA-02: findings of a superseded report — history, not a current problem.
HISTORICAL = "historical"
#: The headlines that report a finding (a superseded one becomes `HISTORICAL`).
_FINDINGS = {MISMATCH, HELD, UNVERIFIED, CHANGED, NOT_MADE, EMPTY}


def _day(moment: dt.datetime) -> str:
    local = timezone.localtime(moment)
    return f"{local.day}.{local.month}.{local.year}"


FIELD_LABELS = {
    "title": "pealkiri",
    "owner": "vastutaja",
    "former_owner": "endine vastutaja",
    "lifecycle": "olek (lahtine / suletud)",
    "stage": "etapp",
    "step": "jooksev samm",
    "opinion_outcome": "arvamuse tulemus",
    "opinion_request": "avatud arvamuse taotlus",
    "koda": "Koja ettepanek",
    "received": "laekumise kuupäev",
    "legal_act": "õigusakt",
    "onenote_link": "OneNote'i link",
    "commencements": "jõustumised",
    "*": "kogu teema (võrdlust ei saanud teha)",
}
CHANGE_LABELS = {
    "changed": "muutus Lovable'is pärast sünkroonimist",
    "new": "uus Lovable'is, sünkroonimata",
    "gone": "kadunud Lovable'ist (kustutatud või eemaldatud)",
    "reopened": "avati Lovable'is uuesti",
    "closed": "suleti Lovable'is",
}
ERROR_LABELS = {
    "INCONSISTENT": "Lovable muutus lugemise ajal igal katsel",
    "SYNC_RUNNING": "sünkroonimine käis",
    "SYNC_DURING_COMPARISON": "sünkroonimine algas või lõppes võrdluse ajal",
    "TOO_MANY": "liiga palju teemasid ühe lugemise jaoks",
    "POPULATION_CHANGED": "operatiivsete teemade hulk muutus lugemise ajal igal katsel",
    "ROW_COUNT_DRIFT": "teemade arv Lovable'is ei klappinud teist teed pidi loendades",
}


@dataclass
class Limit:
    label: str
    used: int
    limit: int | None

    @property
    def level(self) -> str:
        if not self.limit:
            return "ok"
        if self.used > self.limit:
            return "over"
        return "near" if self.used * 5 >= self.limit * 4 else "ok"


@dataclass
class Discrepancy:
    reference: str
    field: str
    label: str
    kind: str  # "mismatch" | "held" | "unverified" | "changed"
    note: str = ""
    #: Set by the view for a reader who may open the Teema (never shown otherwise).
    matter_url: str = ""
    #: The existing, authorised workflows that handle it (the page links; nothing resolves itself).
    hold_url: str = ""


@dataclass
class ParityView:
    report: LovableParityReport
    label: str  # what kind of parity this is
    headline: str
    status: str
    currency: str
    reasons: list[str] = field(default_factory=list)
    scope: str = ""
    discrepancies: list[Discrepancy] = field(default_factory=list)
    more: int = 0
    source_changes: list[tuple[str, int]] = field(default_factory=list)
    compared_reading: str = ""
    #: QA-02 (1.12.2026): a later synchronisation stored a newer reading (or, for a fresh
    #: report, finished after it): the report describes a state Juristid has since been
    #: brought past. Kept and shown as evidence, never as the current state.
    superseded: bool = False
    #: QA-04 (2.12.2026): a newer reading exists, but the run that took it did not bring
    #: Juristid in line (failed, held for review, compare-only or unfinished). The report is
    #: outdated — and whether its findings were resolved is not known: never history.
    agreement_unverified: bool = False

    @property
    def counts(self) -> dict[str, int]:
        return {k: int(v) for k, v in (self.report.counts or {}).items()}


@dataclass
class Diagnostics:
    attempt: LovableSyncRun | None
    success: LovableSyncRun | None
    scheduled_compare_only: bool
    populations: list[tuple[str, Any]]
    changes: list[tuple[str, Any]]
    problems: list[tuple[str, Any]]
    limits: list[Limit]
    backup: tuple[str, str, str]
    parity: list[ParityView]


def _n(counts: dict[str, Any], key: str) -> int:
    value = counts.get(key)
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0


def _label(name: str) -> str:
    return FIELD_LABELS.get(name, name)


def _view(
    report: LovableParityReport,
    *,
    latest_success: LovableSyncRun | None,
    now: dt.datetime,
    older_full: bool = False,
    newest_reading: dt.datetime | None = None,
) -> ParityView:
    counts = {k: int(v) for k, v in (report.counts or {}).items()}
    compared = sum(
        counts.get(k, 0)
        for k in (
            "MATCH",
            "EXPLAINED_DIFFERENCE",
            "NOT_WRITTEN_BY_CONTRACT",
            "HELD",
            "MISMATCH",
            "UNVERIFIED",
        )
    )
    sampled = report.mode != "full"
    changed = list(report.changed_since_sync or [])
    reasons: list[str] = []
    if report.error:
        reasons.append(
            f"võrdlust ei õnnestunud teha: {ERROR_LABELS.get(report.error, report.error)}"
        )
    elif compared == 0:
        reasons.append("võrdlus on tühi: midagi ei võrreldud")
    if sampled:
        reasons.append(
            f"valim {report.sample_size or '?'} teemast {report.eligible or '?'}-st, "
            "mitte kogu register"
        )
    if counts.get("UNVERIFIED"):
        reasons.append(f"{counts['UNVERIFIED']} võrdlemata (kinnitamata)")
    incomplete = bool(reasons)
    outdated = False
    superseded = False
    unverified_newer = False
    # Three moments, kept apart (QA-04): the newest source reading (any synchronisation's,
    # whatever became of the run), and the latest *successfully applied* state — an APPLY
    # that finished SUCCEEDED with its read-back verified. Only the latter moves a finding
    # into history: a failed, held, compare-only or unfinished run read Lovable but brought
    # nothing in line, so after it agreement is unknown, not restored.
    applied = latest_success if latest_success is not None and latest_success.verified else None
    if report.source == "snapshot":
        # Outdated when a newer reading was stored, or when the reading is older than one
        # night: a report on a stored reading never stays current because the nights stopped
        # (INTA-05).
        taken = report.snapshot_taken_at
        if taken is not None:
            superseded = bool(
                applied and applied.snapshot_taken_at and applied.snapshot_taken_at > taken
            )
            unverified_newer = not superseded and bool(newest_reading and newest_reading > taken)
            # 13.12.2026 (owner): a clean comparison stays current for one night by its age
            # alone. A later *successful* synchronisation no longer makes it outdated (it
            # still turns its findings into history, below); a later run that brought nothing
            # in line still does, because agreement after it is unknown.
            outdated = unverified_newer or (now - taken > SNAPSHOT_STALE_AFTER)
        else:  # a report that names no reading time is at least as old as itself
            outdated = now - report.at > SNAPSHOT_STALE_AFTER
    else:
        superseded = bool(applied and applied.finished_at and applied.finished_at > report.at)
        outdated = now - report.at > FRESH_STALE_AFTER
    currency = INCOMPLETE if incomplete else (OUTDATED if outdated else CURRENT)
    if superseded and outdated:
        reasons.append(
            "hilisem sünkroonimine on selle lugemise asendanud: võrdlus näitab varasemat seisu "
            "ja jääb alles tõendina, praegust seisu see ei kirjelda"
        )
    elif unverified_newer:
        reasons.append(
            "uuem lugemine on olemas, kuid seda võtnud käivitus ei viinud Juriste kooskõlla "
            "(ebaõnnestus, jäi ülevaatusele, ainult võrdles või on pooleli): kas need erinevused "
            "on lahendatud, pole kontrollitud"
        )
    elif outdated and not incomplete:
        reasons.append(
            "uuem lugemine on olemas või lugemine on vanem kui üks öö; see võrdlus ei kata "
            "praegust seisu"
            if report.source == "snapshot"
            else "sünkroonimine või aeg on pärast seda võrdlust edasi läinud"
        )
    # The headline: green only when everything below holds.
    if report.error:
        status, headline = NOT_MADE, "Võrdlust ei tehtud"
    elif compared == 0:
        status, headline = EMPTY, "Tühi võrdlus: see ei ole kooskõla tõend"
    elif counts.get("MISMATCH"):
        status, headline = MISMATCH, f"{counts['MISMATCH']} erinevust"
    elif counts.get("HELD"):
        status, headline = (
            HELD,
            f"{counts['HELD']} välja on ootel (eelnõude töölaua töö tõttu), mitte kooskõlas",
        )
    elif counts.get("UNVERIFIED"):
        status, headline = UNVERIFIED, f"{counts['UNVERIFIED']} teemat võrdlemata"
    elif changed:
        status, headline = (
            CHANGED,
            f"{len(changed)} välja erineb Lovable'i muutuse tõttu pärast sünkroonimist",
        )
    elif sampled:
        status, headline = CLEAN_SAMPLE, "Valim on kooskõlas; see ei tõenda kogu registri kooskõla"
    elif outdated:
        status, headline = STALE_CLEAN, "Kooskõlas oli, kuid võrdlus on vananenud"
    elif counts.get("EXPLAINED_DIFFERENCE"):
        # Green for what was compared, and never «the whole register» while fields were left
        # out of the comparison (INTA-05): the headline names both.
        status, headline = VERIFIED, "Võrreldud väljad on kooskõlas (selle lugemise järgi)"
    else:
        status, headline = VERIFIED, "Kogu register on kooskõlas (selle lugemise järgi)"
    if superseded and status in _FINDINGS:
        # QA-02: what a later synchronisation has moved past is history. Its rows stay listed
        # below as evidence; the headline never presents them as the register's state today.
        status = HISTORICAL
        day = _day(report.snapshot_taken_at or report.at)
        headline = f"Varasem võrdlus ({day}): {headline}; praegust seisu see ei näita"
    explained = counts.get("EXPLAINED_DIFFERENCE", 0)
    if explained and status in (VERIFIED, STALE_CLEAN):
        # (A clean sample's headline already says it proves nothing of the whole register.)
        headline += (
            f"; {explained} välja {compared}-st jäi võrdlemata (selgitatud erinevus, "
            "ei ole kontrollitud kooskõla)"
        )
    if counts.get("NOT_WRITTEN_BY_CONTRACT") and status in (VERIFIED, STALE_CLEAN, CLEAN_SAMPLE):
        # A permitted non-write is not a difference, but nor was it verified (r99): say so
        # in the headline itself, never only below it.
        headline += (
            f"; {counts['NOT_WRITTEN_BY_CONTRACT']} välja suletud teemadel lepingu järgi "
            "kirjutamata"
        )
    found: list[Discrepancy] = []
    for kind, pairs in (
        ("mismatch", report.mismatches),
        ("held", report.held),
        ("unverified", report.unverified),
        ("changed", changed),
    ):
        for pair in pairs or []:
            if isinstance(pair, list | tuple) and len(pair) == 2:
                found.append(Discrepancy(str(pair[0]), str(pair[1]), _label(str(pair[1])), kind))
    sources = [
        (CHANGE_LABELS.get(kind, kind), len(refs))
        for kind, refs in sorted((report.source_changes or {}).items())
        if refs
    ]
    return ParityView(
        report=report,
        label=(
            "Sõltumatu võrdlus: uus lugemine Lovable'ist (praegune allikas)"
            if report.source == "fresh"
            else "Sõltumatu võrdlus: sünkroonimisel salvestatud lugemine (sünkroonimise hetk)"
        )
        + (" · viimane täielik võrdlus (uuem on valim)" if older_full else ""),
        headline=headline,
        status=status,
        currency=currency,
        reasons=reasons,
        scope=(
            f"valim {report.sample_size} / {report.eligible}"
            + (f", seeme «{report.seed}»" if report.seed else "")
            if sampled
            else f"kogu populatsioon ({report.eligible or report.teemad} teemat)"
        ),
        discrepancies=found[:MAX_LISTED],
        more=max(0, len(found) - MAX_LISTED),
        source_changes=sources,
        superseded=superseded,
        agreement_unverified=unverified_newer,
        compared_reading=(
            f"{report.run_key} · {report.snapshot_sha256[:12]}"
            if report.snapshot_sha256
            else report.run_key
        ),
    )


def collect(now: dt.datetime | None = None) -> Diagnostics:
    now = now or timezone.now()
    runs = LovableSyncRun.objects.exclude(trigger=SyncTrigger.CHECK).order_by("-started_at")
    applied = runs.filter(mode=SyncMode.APPLY)
    attempt = applied.first()
    success = applied.filter(status=SyncRunStatus.SUCCEEDED).first()
    latest = runs.first()
    c: dict[str, Any] = dict((attempt.counts if attempt else None) or {})
    populations = [
        ("Lovable'is elavaid teemasid", _n(c, "source_live")),
        ("Neist operatiivseid", _n(c, "source_operational")),
        ("Eelnõude töölaual sünkroonitud teemasid (kontrollitud)", _n(c, "checked")),
        ("Väljaspool sünkroonitavaid", _n(c, "outside_cohort")),
        ("Operatiivsed, Juristides puudu", _n(c, "operational_not_in_juristid")),
    ]
    changes = [
        ("Muutusteta", _n(c, "unchanged")),
        ("Allika muudatusega (kirjutatud)", _n(c, "changed_source")),
        ("Ainult taastatud (restore)", _n(c, "changed_restores")),
        ("Ainult üleandmised", _n(c, "changed_handovers")),
        ("Juba kooskõlas", _n(c, "converged")),
        ("Uued eelmisest korrast", _n(c, "new_since_previous")),
        ("Uusi teemasid loodud", _n(c, "new_topics_created")),
        ("Uusi teemasid ootel", _n(c, "new_topics_held")),
        ("Eemaldatud (pensionile)", _n(c, "retired")),
    ]
    problems = [
        ("Vastuolud", _n(c, "conflicts")),
        ("Vajab ülevaatamist", _n(c, "review")),
        ("Lovable'is suletud, Juristides ootel", _n(c, "held_local_work")),
        ("Ootel väljad (kokku)", _n(c, "held_fields")),
        ("Impordi ülevaatuse hoidmised", _n(c, "import_held")),
        ("Ebaõnnestumised", _n(c, "failed")),
        ("Tagasilugemise ebaõnnestumised", _n(c, "verify_failed")),
        ("Puudub allikast", _n(c, "missing")),
        ("Tunnus muutunud", _n(c, "identifier_changed")),
        ("Rakendamata", _n(c, "not_executed")),
        ("Otsingus ajakohastamata", _n(c, "search_refresh_pending")),
    ]
    limits = [
        Limit("Tavaline piir: muudetud teemasid", _n(c, "changed_source"), c.get("breaker_limit")),
        Limit("Taastamiste piir", _n(c, "changed_restores"), c.get("restore_limit")),
        Limit("Üleandmiste piir", _n(c, "changed_handovers"), c.get("handover_limit")),
        Limit("Uute teemade piir", _n(c, "new_topics_planned"), c.get("new_topic_limit")),
        Limit(
            "Uute sulgemise hoidmiste piir", _n(c, "new_closure_holds"), c.get("closure_hold_limit")
        ),
    ]
    # A run keeps its `backup_set` only once `backup_set_problem` proved the set VERIFIED-L2
    # with its dump's SHA-256; a refused set is saved as "" with the error
    # `NO_VERIFIED_BACKUP[: <code>]`. `verified` is the sync's own read-back of the Teemad it
    # applied (shown as the run's error and «Tagasilugemise ebaõnnestumised»), never the
    # backup's level (r103).
    if attempt is None:
        backup = ("—", "unknown", "Sünkroonimise käivitust pole.")
    elif attempt.backup_set:
        backup = (attempt.backup_set, "ok", "Komplekt on 2. tasemel kinnitatud.")
    elif attempt.error.startswith(NO_BACKUP):
        backup = ("—", "problem", f"Komplekt ei ole 2. tasemel kinnitatud ({attempt.error}).")
    else:
        backup = ("—", "unknown", "Käivitusel ei ole varukoopia komplekti.")
    newest = (
        # The newest source reading: any synchronisation's, nightly or manual (QA-01), whatever
        # became of the run. It makes an older report outdated; only `success` (a verified,
        # successful APPLY) makes its findings history (QA-04, `_view`).
        LovableSyncRun.objects.filter(trigger__in=SYNC_TRIGGERS, snapshot_taken_at__isnull=False)
        .order_by("-snapshot_taken_at")
        .values_list("snapshot_taken_at", flat=True)
        .first()
    )
    views = []
    seen: set[tuple[str, bool]] = set()
    for report in LovableParityReport.objects.order_by("-at")[:60]:
        # The newest of each kind (stored-reading parity, current-source parity) and, beside it,
        # the newest FULL comparison of that kind: a newer sample never hides an outstanding
        # full-register difference.
        full = report.mode == "full"
        newest_of_kind = not any(source == report.source for source, _ in seen)
        if (report.source, full) in seen or not (newest_of_kind or full):
            continue
        seen.add((report.source, full))
        views.append(
            _view(
                report,
                latest_success=success,
                now=now,
                older_full=not newest_of_kind,
                newest_reading=newest,
            )
        )
    return Diagnostics(
        attempt=attempt,
        success=success,
        scheduled_compare_only=bool(
            latest is not None
            and latest.mode != SyncMode.APPLY
            and latest.trigger == SyncTrigger.SCHEDULED
        ),
        populations=populations,
        changes=changes,
        problems=problems,
        limits=limits,
        backup=backup,
        parity=views,
    )


#: Severity of each headline for a summary line: green only for a verified full comparison.
_RED = {MISMATCH, NOT_MADE, EMPTY}
_AMBER = {HELD, UNVERIFIED, CHANGED, CLEAN_SAMPLE, STALE_CLEAN, HISTORICAL}


def overview_signal(now: dt.datetime | None = None) -> tuple[str, str]:
    """(level, text) for the Haldus overview from the same status calculation the Lovable page
    uses. Level: ``"ok"`` only when every kept comparison is a current, clean, full one;
    ``"problem"`` for a mismatch, a comparison that could not be made or an empty one;
    ``"waiting"`` for held, unverified, source-changed, sampled or outdated ones; ``"none"``
    when no verification has been made.

    QA-02 (1.12.2026): only a comparison that still describes today's state can make the line
    red. One a later synchronisation has superseded is named as earlier, with its date, and at
    most asks for a new comparison; its findings stay on the Lovable page as evidence."""
    views = collect(now).parity
    if not views:
        return "none", "Sõltumatut võrdlust pole veel tehtud."
    proven = [v.report.at for v in views if v.status == VERIFIED and v.currency == CURRENT]
    if proven:
        # 13.12.2026 (owner): a current, clean, full comparison decides the line. An older one
        # that is outdated-but-clean, or whose findings a later synchronisation already made
        # history (QA-02), no longer turns it yellow: the newer clean comparison shows the
        # state after them. A current finding, or one newer than the clean comparison, still
        # does.
        newest = max(proven)
        views = [
            v for v in views if not (v.status in (STALE_CLEAN, HISTORICAL) and v.report.at < newest)
        ]
    worst = max(
        views,
        key=lambda v: 2 if v.status in _RED else 1 if v.status in _AMBER else 0,
    )
    level = "problem" if worst.status in _RED else "waiting" if worst.status in _AMBER else "ok"
    short = {"snapshot": "salvestatud lugemine", "fresh": "uus lugemine"}

    def part(v: ParityView) -> str:
        name = short.get(v.report.source, v.report.source)
        if v.superseded and v.currency != CURRENT:
            return f"varasem {name}: {v.headline}"
        return f"{name}: {v.headline}"

    parts = [part(v) for v in views]
    if not any(v.currency == CURRENT for v in views):
        parts.insert(0, "Ajakohast võrdlust pole (viimane on vanem kui üks öö)")
    if level == "ok" and worst.currency != CURRENT:
        level = "waiting"
    return level, "; ".join(parts) + "."
