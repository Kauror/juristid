"""What the register watch looks at, what it found, and each run (ADR 0217).

A `WatchTarget` is one place a Teema's proceeding can be read by a program: a
Riigikogu bill, or a title search in a ministry register. A `WatchFinding` is one
document or step found there, waiting for a lawyer. Nothing here is a fact about
the Teema until a lawyer adds it, and then the fact is the `Menetluse areng` the
addition wrote (`development`), not this row.
"""

from __future__ import annotations

import datetime as dt

from django.conf import settings
from django.db import models
from django.utils import timezone

from app.core.models import BaseModel


class WatchSource(models.TextChoices):
    RIIGIKOGU = "RIIGIKOGU", "Riigikogu"
    HTM_REGISTER = "HTM_REGISTER", "Haridus- ja Teadusministeeriumi dokumendiregister"
    KLIM_REGISTER = "KLIM_REGISTER", "Kliimaministeeriumi dokumendiregister"
    ADR_JDM = "ADR_JDM", "Justiits- ja Digiministeeriumi dokumendiregister"
    ADR_MKM = "ADR_MKM", "Majandus- ja Kommunikatsiooniministeeriumi dokumendiregister"
    ADR_RAM = "ADR_RAM", "Rahandusministeeriumi dokumendiregister"
    ADR_SOM = "ADR_SOM", "Sotsiaalministeeriumi dokumendiregister"
    ADR_KUM = "ADR_KUM", "Kultuuriministeeriumi dokumendiregister"
    ADR_KAM = "ADR_KAM", "Kaitseministeeriumi dokumendiregister"
    #: The ministries whose own registers no program may read: their drafts' stages,
    #: from Riigi Teataja's list of draft procedures (ADR 0277). No letters.
    RT_SIM = "RT_SIM", "Siseministeeriumi eelnõud Riigi Teatajas"
    RT_REM = "RT_REM", "Regionaal- ja Põllumajandusministeeriumi eelnõud Riigi Teatajas"
    RT_VAM = "RT_VAM", "Välisministeeriumi eelnõud Riigi Teatajas"


class TargetOrigin(models.TextChoices):
    #: The Teema's own title names it («… eelnõu (973 SE)»).
    TITLE = "TITLE", "Pealkirjast"
    #: Words taken from the Teema's title, searched in its ministry's register.
    PHRASE = "PHRASE", "Pealkirja sõnadest"
    #: Words a lawyer set for the Teema.
    PERSON = "PERSON", "Juristi otsingusõnad"
    #: A Riigikogu bill a person tied to the Teema by its UUID (ADR 0224 §2): from the
    #: Teema's «Registritest» tab, from an invitation, or by linking a candidate.
    LINKED = "LINKED", "Seotud eelnõu"


class FindingStatus(models.TextChoices):
    PENDING = "PENDING", "Ootab"
    ADDED = "ADDED", "Lisatud"
    #: Kept only as the Teema's `Menetluse link`, nothing on the timeline.
    LINKED = "LINKED", "Lisatud lingina"
    DISMISSED = "DISMISSED", "Jäetud vahele"
    #: Already in the register long before the first check; never offered.
    BASELINE = "BASELINE", "Varasem"


class Relevance(models.TextChoices):
    #: Not judged: the model is off, or the item belongs to the Teema by construction.
    UNJUDGED = "", "Hindamata"
    RELEVANT = "RELEVANT", "Puutub teemasse"
    UNSURE = "UNSURE", "Ebaselge"
    UNRELATED = "UNRELATED", "Ei puutu teemasse"


class WatchTarget(BaseModel):
    matter = models.ForeignKey(
        "matters.Matter",
        on_delete=models.CASCADE,
        related_name="watch_targets",
        verbose_name="teema",
    )
    source = models.CharField(max_length=32, choices=WatchSource.choices, verbose_name="allikas")
    #: What the source is asked for: the bill's uuid, or the title search text.
    identifier = models.CharField(max_length=200, verbose_name="tunnus")
    #: How a person reads it: «973 SE».
    label = models.CharField(max_length=120, blank=True, verbose_name="nimetus")
    origin = models.CharField(max_length=16, choices=TargetOrigin.choices, verbose_name="päritolu")
    active = models.BooleanField(default=True, verbose_name="jälgitakse")
    #: The public page of the bill, when the source has one.
    url = models.URLField(max_length=1000, blank=True, verbose_name="link")
    checked_at = models.DateTimeField(null=True, blank=True, verbose_name="viimati kontrollitud")
    last_error = models.CharField(max_length=500, blank=True, verbose_name="viimane viga")
    #: Who last tied (or untied) a Riigikogu bill to the Teema by hand, and when
    #: (`TargetOrigin.LINKED`, ADR 0224 §2). Empty for ties the title made.
    linked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="sidus",
    )
    linked_at = models.DateTimeField(null=True, blank=True, verbose_name="seotud")

    class Meta:
        verbose_name = "jälgitav allikas"
        verbose_name_plural = "jälgitavad allikad"
        constraints = [
            models.UniqueConstraint(
                fields=["matter", "source", "identifier"], name="register_watch_target_once"
            )
        ]

    def __str__(self) -> str:
        return f"{self.get_source_display()}: {self.label or self.identifier}"


#: A Riigikogu sitting the bill is on the agenda of, with nothing recorded about
#: whether it was reached — by its stored title, the one written since QA-03 and
#: the «… arutas eelnõu» written before it (`sources.riigikogu.bill_items`).
SITTING_AGENDA_TITLES = {
    "Täiskogu istungi päevakorras": "täiskogu",
    "Juhtivkomisjoni istungi päevakorras": "juhtivkomisjoni",
    "Täiskogu arutas eelnõu": "täiskogu",
    "Juhtivkomisjon arutas eelnõu": "juhtivkomisjoni",
}


class WatchFinding(BaseModel):
    target = models.ForeignKey(
        WatchTarget, on_delete=models.CASCADE, related_name="findings", verbose_name="allikas"
    )
    matter = models.ForeignKey(
        "matters.Matter",
        on_delete=models.CASCADE,
        related_name="register_findings",
        verbose_name="teema",
    )
    #: The source's own id for the item, stable across checks.
    external_id = models.CharField(max_length=200, verbose_name="välistunnus")
    title = models.CharField(max_length=500, verbose_name="pealkiri")
    occurred_on = models.DateField(null=True, blank=True, db_index=True, verbose_name="kuupäev")
    url = models.URLField(max_length=1000, blank=True, verbose_name="link")
    #: Register number and sender, or the reading, as the source states them.
    detail = models.CharField(max_length=300, blank=True, verbose_name="täpsustus")
    status = models.CharField(
        max_length=16,
        choices=FindingStatus.choices,
        default=FindingStatus.PENDING,
        db_index=True,
        verbose_name="olek",
    )
    relevance = models.CharField(
        max_length=16, choices=Relevance.choices, blank=True, default="", verbose_name="hinnang"
    )
    #: The model's one line: what the document is.
    ai_note = models.CharField(max_length=500, blank=True, verbose_name="selgitus")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="otsustas",
    )
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="otsustatud")
    #: The document's own files in the register, ``[{"name", "url"}]``, for the
    #: row's «Fail» links (owner, 2026-11-23): the title opens the register's
    #: page, where a file is not always shown. ``None`` = not looked up yet
    #: (`register_files.remember`), ``[]`` = the register shows none.
    files = models.JSONField(null=True, blank=True, verbose_name="failid")
    development = models.ForeignKey(
        "matters.MatterProceduralDevelopment",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="märge",
    )

    class Meta:
        verbose_name = "registrist leitud dokument"
        verbose_name_plural = "registritest leitud dokumendid"
        constraints = [
            models.UniqueConstraint(
                fields=["target", "external_id"], name="register_watch_finding_once"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=[s.value for s in FindingStatus]),
                name="register_watch_finding_status",
            ),
            models.CheckConstraint(
                condition=models.Q(relevance__in=[r.value for r in Relevance]),
                name="register_watch_finding_relevance",
            ),
        ]
        indexes = [models.Index(fields=["matter", "status"], name="register_watch_by_matter")]

    def __str__(self) -> str:
        return self.title

    @property
    def shown_title(self) -> str:
        """The title as a reader may take it today (QA-03 / F-12).

        A sitting the bill is only on the agenda of is said as a scheduled one
        while its date is ahead, and afterwards as on the agenda with its
        occurrence not established by the register — never «arutas» because
        the date has passed. Every other finding reads as stored.
        """
        body = SITTING_AGENDA_TITLES.get(self.title)
        if body is None:
            return self.title
        if self.occurred_on is not None and self.occurred_on > timezone.localdate():
            return f"Tulemas: {body} istung, eelnõu on päevakorras"
        return f"Eelnõu oli {body} istungi päevakorras (kas seda arutati, register ei kinnita)"


#: A run that has not finished after this long was stopped from outside. The
#: nightly run takes about 16 minutes (18.11.2026, 335 sources).
ABANDONED_AFTER = dt.timedelta(hours=3)


class WatchRun(BaseModel):
    started_at = models.DateTimeField(verbose_name="algas")
    finished_at = models.DateTimeField(null=True, blank=True, verbose_name="lõppes")
    targets_checked = models.PositiveIntegerField(default=0)
    findings_new = models.PositiveIntegerField(default=0)
    findings_offered = models.PositiveIntegerField(default=0)
    errors = models.JSONField(default=list, blank=True)
    ai_calls = models.PositiveIntegerField(default=0)
    ai_input_tokens = models.PositiveIntegerField(default=0)
    ai_output_tokens = models.PositiveIntegerField(default=0)
    #: The model the run asked, as the API named it in its answer; empty when
    #: the AI step was off for the run. Defaults in the database too, so the
    #: release before this one still records a run (rollout and rollback).
    ai_model = models.CharField(max_length=80, blank=True, default="", db_default="")
    ai_judged = models.PositiveIntegerField(default=0, db_default=0)
    ai_failures = models.PositiveIntegerField(default=0, db_default=0)

    class Meta:
        verbose_name = "registrite kontroll"
        verbose_name_plural = "registrite kontrollid"
        ordering = ["-started_at"]

    @property
    def aborted(self) -> bool:
        """The run stopped before its end: it said so, or it never finished.

        A run that raised records an error marked ``katkes`` and is closed; one
        whose process was killed (a release recreating the container, the host
        going down) never sets ``finished_at`` and is taken as stopped once it
        is older than any run takes (`ABANDONED_AFTER`).
        """
        if any(isinstance(error, dict) and error.get("katkes") for error in self.errors):
            return True
        return self.finished_at is None and self.started_at < timezone.now() - ABANDONED_AFTER

    @property
    def running(self) -> bool:
        return self.finished_at is None and not self.aborted


class CandidateStatus(models.TextChoices):
    NEW = "NEW", "Uus"
    #: «Uus teema»: a new Teema was created from it (`matter`).
    ADDED = "ADDED", "Lisatud teemaks"
    #: «Seo olemasolevaga»: its documents were linked to an existing Teema (`matter`).
    ATTACHED = "ATTACHED", "Seotud teemaga"
    DISMISSED = "DISMISSED", "Jäetud kõrvale"


class Strength(models.TextChoices):
    #: Not judged yet: the model is off, or has not answered for it.
    UNJUDGED = "", "Hindamata"
    STRONG = "STRONG", "Tugev"
    POSSIBLE = "POSSIBLE", "Võimalik"
    WEAK = "WEAK", "Nõrk"
    #: Not a legislative draft at all (an order to sign, a contract, a reply).
    NONE = "NONE", "Ei puutu"


#: What each grade means, shown on hover beside it (the owner, 2026-12-14: «Tugev»
#: and «Võimalik» said nothing about who decided them or what they mean). The
#: words follow the questions the model is asked — a new draft is judged by its
#: effect on businesses (app/register_watch/candidates_ai.py), a Government agenda
#: item by its tie to the Chamber's work (app/register_watch/agenda.py) — so the
#: two pages get their own sentence for the same grade.
_JUDGED_BY = "Tehisaru hinnang pealkirjade ja registrikirjete põhjal; otsustab inimene."
CANDIDATE_STRENGTH_TIPS: dict[str, str] = {
    Strength.UNJUDGED: "Seda eelnõud pole veel hinnatud.",
    Strength.STRONG: (
        f"Muudab tõenäoliselt otseselt ettevõtete või tööandjate tingimusi. {_JUDGED_BY}"
    ),
    Strength.POSSIBLE: (
        f"Võib mõjutada mõnda sektorit või ettevõtteid kaudselt; tasub vaadata. {_JUDGED_BY}"
    ),
    Strength.WEAK: f"Eelnõu, kuid mõju ettevõtetele on ebatõenäoline. {_JUDGED_BY}",
    Strength.NONE: f"Ei ole õigusakti ega poliitikadokumendi eelnõu. {_JUDGED_BY}",
}
_AGENDA_JUDGED_BY = "Tehisaru hinnang valitsuse enda teksti põhjal; otsustab inimene."
AGENDA_STRENGTH_TIPS: dict[str, str] = {
    Strength.UNJUDGED: "Seda päevakorrapunkti pole veel hinnatud.",
    Strength.STRONG: (
        f"Puudutab selgelt ettevõtteid või koja käimasolevat tööd; vajab "
        f"tõenäoliselt koja tähelepanu. {_AGENDA_JUDGED_BY}"
    ),
    Strength.POSSIBLE: (
        f"Tõenäoliselt oluline ettevõtetele või liikmetele, kuid otsest seost "
        f"koja praeguse tööga ei paista. {_AGENDA_JUDGED_BY}"
    ),
    Strength.WEAK: f"Kaudne või ebakindel seos, tasub käsitsi üle vaadata. {_AGENDA_JUDGED_BY}",
    Strength.NONE: f"Ei puuduta koda. {_AGENDA_JUDGED_BY}",
}


class TopicCandidate(BaseModel):
    """A draft the registers show that is not a Teema yet (ADR 0218).

    One candidate gathers the register documents of one draft (`CandidateItem`).
    It is a proposal to the head of the department: nothing becomes a Teema
    until a person presses «Uus teema» and saves Uus teema. The model's
    strength and reason are shown, never acted on.
    """

    title = models.CharField(max_length=500, verbose_name="pealkiri")
    #: The title without the words every draft carries; what later documents are matched by.
    match_key = models.CharField(max_length=300, db_index=True, verbose_name="võrdlusvõti")
    status = models.CharField(
        max_length=16,
        choices=CandidateStatus.choices,
        default=CandidateStatus.NEW,
        db_index=True,
        verbose_name="olek",
    )
    strength = models.CharField(
        max_length=16, choices=Strength.choices, blank=True, default="", verbose_name="hinnang"
    )
    #: The model's line: how the draft may touch entrepreneurs.
    reason = models.CharField(max_length=500, blank=True, verbose_name="põhjendus")
    #: An open Teema the draft seems tied to; a suggestion for «Seo olemasolevaga».
    related_matter = models.ForeignKey(
        "matters.Matter",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="seotud teema",
    )
    #: The Teema it became (ADDED) or was linked to (ATTACHED).
    matter = models.ForeignKey(
        "matters.Matter",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="topic_candidates",
        verbose_name="teema",
    )
    #: When it was last put on the list: first seen, or brought back after a dismissal.
    listed_at = models.DateTimeField(default=timezone.now, db_index=True, verbose_name="nimekirjas")
    #: Set when a dismissed candidate came back because the draft reached the Riigikogu.
    reopened_at = models.DateTimeField(null=True, blank=True, verbose_name="tagasi toodud")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="otsustas",
    )
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="otsustatud")
    #: Requests to the model that included this candidate while it waited
    #: unjudged (audit INTB-14, owner 30.11.2026). At `candidates_ai.MAX_ATTEMPTS`
    #: it is not sent again and stays «Hindamata» until a person asks once more.
    ai_attempts = models.PositiveSmallIntegerField(
        default=0,
        # In the database too, so the previous release can still insert a
        # candidate after a code-only rollback (as `GovernmentAgenda.ai_attempts`).
        db_default=0,
        verbose_name="hindamiskatseid",
    )
    #: «Hinda uuesti»: when and by whom the spent attempts were given back. Once
    #: per candidate; the stamp is its record.
    ai_retry_at = models.DateTimeField(
        null=True, blank=True, verbose_name="uuesti hindamiseks saadetud"
    )
    ai_retry_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="uuesti hindamiseks saatis",
    )
    #: Set while the draft is off the list because a Teema certainly covers it
    #: (`app.register_watch.already_teema`): why, and the ids of the links and bill
    #: ties written on the Teema, so «Too tagasi» takes exactly those off again.
    auto_match = models.JSONField(null=True, blank=True, verbose_name="automaatne vaste")
    #: «Too tagasi»: a person said the match was wrong; never matched by itself again.
    kept_apart_at = models.DateTimeField(null=True, blank=True, verbose_name="toodi tagasi")
    kept_apart_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="tõi tagasi",
    )

    class Meta:
        verbose_name = "uue teema kandidaat"
        verbose_name_plural = "uute eelnõude kandidaadid"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=[s.value for s in CandidateStatus]),
                name="register_watch_candidate_status",
            ),
            models.CheckConstraint(
                condition=models.Q(strength__in=[s.value for s in Strength]),
                name="register_watch_candidate_strength",
            ),
        ]

    def __str__(self) -> str:
        return self.title

    @property
    def strength_tip(self) -> str:
        """What the grade beside this draft means, for the hover beside it."""
        return CANDIDATE_STRENGTH_TIPS.get(self.strength, "")


class CandidateItem(BaseModel):
    """One register document or Riigikogu bill a sweep saw, on its candidate."""

    candidate = models.ForeignKey(
        TopicCandidate, on_delete=models.CASCADE, related_name="items", verbose_name="kandidaat"
    )
    source = models.CharField(max_length=32, choices=WatchSource.choices, verbose_name="allikas")
    external_id = models.CharField(max_length=200, verbose_name="välistunnus")
    title = models.CharField(max_length=500, verbose_name="pealkiri")
    occurred_on = models.DateField(null=True, blank=True, verbose_name="kuupäev")
    url = models.URLField(max_length=1000, blank=True, verbose_name="link")
    detail = models.CharField(max_length=300, blank=True, verbose_name="täpsustus")

    class Meta:
        verbose_name = "kandidaadi dokument"
        verbose_name_plural = "kandidaatide dokumendid"
        ordering = ["-occurred_on", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["source", "external_id"], name="register_watch_candidate_item_once"
            )
        ]

    def __str__(self) -> str:
        return self.title


class SweepRun(BaseModel):
    """One nightly sweep for new drafts (`sweep_registers`)."""

    started_at = models.DateTimeField(verbose_name="algas")
    finished_at = models.DateTimeField(null=True, blank=True, verbose_name="lõppes")
    sources_read = models.PositiveIntegerField(default=0)
    items_new = models.PositiveIntegerField(default=0)
    candidates_new = models.PositiveIntegerField(default=0)
    errors = models.JSONField(default=list, blank=True)
    ai_calls = models.PositiveIntegerField(default=0)
    ai_input_tokens = models.PositiveIntegerField(default=0)
    ai_output_tokens = models.PositiveIntegerField(default=0)
    ai_model = models.CharField(max_length=80, blank=True, default="")
    ai_judged = models.PositiveIntegerField(default=0)
    ai_failures = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "uute eelnõude otsing"
        verbose_name_plural = "uute eelnõude otsingud"
        ordering = ["-started_at"]


class CandidateAudience(BaseModel):
    """Who the «Uued eelnõud» page is for, beyond the department's head (ADR 0218 §6).

    One row: the page is open to every business reader (`everyone`), or only to
    the head and the administrators. Changed in Haldus.
    """

    everyone = models.BooleanField(default=False, verbose_name="nähtav kõigile")

    class Meta:
        verbose_name = "uute eelnõude lehe nähtavus"
        verbose_name_plural = "uute eelnõude lehe nähtavus"


class GovernmentAgenda(BaseModel):
    """One week's «Valitsuse istungi kommenteeritud päevakord» from valitsus.ee (ADR 0219)."""

    url = models.URLField(max_length=500, unique=True, verbose_name="link")
    title = models.CharField(max_length=300, verbose_name="pealkiri")
    session_date = models.DateField(unique=True, verbose_name="istungi kuupäev")
    published_at = models.DateTimeField(null=True, blank=True, verbose_name="avaldatud")
    #: When the model's answer for this agenda was read (audit HR-02, 2026-11-23).
    #: One readable answer is the whole attempt: an item it said nothing about, or
    #: answered with something unusable, stays «Hindamata» and is not asked again.
    #: Empty while no answer has been read; the next run then asks again, at most
    #: `agenda.MAX_ATTEMPTS` times in all (`ai_attempts`).
    judged_at = models.DateTimeField(null=True, blank=True, verbose_name="hinnatud")
    #: Requests made to the model for this agenda, answered or failed.
    ai_attempts = models.PositiveSmallIntegerField(
        default=0,
        # In the database too, so the previous release can still insert an agenda
        # after a code-only rollback (r91 kit review).
        db_default=0,
        verbose_name="hindamiskatseid",
    )
    #: Fingerprint of the items as last read from the source (r95, `agenda.fingerprint`).
    #: A later read of the same page that gives another one is a revision
    #: (`GovernmentAgendaRevision`); empty for an agenda stored before r95 until its
    #: first re-read sets it.
    source_fingerprint = models.CharField(
        max_length=64, blank=True, default="", db_default="", verbose_name="allika sõrmejälg"
    )
    #: When the Government last changed the published agenda, as this app saw it.
    revised_at = models.DateTimeField(null=True, blank=True, verbose_name="muudetud")

    class Meta:
        verbose_name = "valitsuse päevakord"
        verbose_name_plural = "valitsuse päevakorrad"
        ordering = ["-session_date"]

    def __str__(self) -> str:
        return self.title


class AgendaCheckState(models.TextChoices):
    """What a night found for a week's agenda (`agenda.run`, r95)."""

    STORED = "STORED", "Päevakord loetud"
    ALREADY_STORED = "ALREADY_STORED", "Nädala päevakord juba olemas"
    REVISED = "REVISED", "Päevakorda muudeti"
    NOT_FOUND = "NOT_FOUND", "Päevakorda veel ei leitud"
    NOT_PUBLISHED = "NOT_PUBLISHED", "Tõenäoliselt veel avaldamata"
    INACCESSIBLE = "INACCESSIBLE", "Oodatud aadress ajutiselt kättesaamatu"
    UNCONFIRMED = "UNCONFIRMED", "Avaldamine kinnitamata"
    ACCESS_REFUSED = "ACCESS_REFUSED", "Juurdepääs keelatud"
    SOURCE_ERROR = "SOURCE_ERROR", "Lugemise viga"
    PARSE_ERROR = "PARSE_ERROR", "Lehte ei saanud lugeda"


class GovernmentAgendaCheck(BaseModel):
    """One night's look for one week's agenda: the run ledger the step had none of.

    Haldus → Registrite jälgimine shows the latest ones, so an agenda not yet
    published (403 before publication) reads differently from a failure. Written by
    every run, whatever it found; nothing else reads it, and it never stands in for
    a stored agenda (`agenda_of_week` reads `GovernmentAgenda` only).
    """

    week = models.DateField(verbose_name="nädala esmaspäev")
    state = models.CharField(max_length=20, choices=AgendaCheckState.choices, verbose_name="seis")
    session_date = models.DateField(null=True, blank=True, verbose_name="istungi päev")
    http_status = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="HTTP olek")
    url = models.URLField(max_length=500, blank=True, default="", verbose_name="aadress")
    detail = models.CharField(max_length=300, blank=True, default="", verbose_name="selgitus")
    #: The week's last nightly attempt passed with no agenda stored.
    missing = models.BooleanField(default=False, verbose_name="nädala päevakord puudub")
    ai_calls = models.PositiveSmallIntegerField(default=0, verbose_name="mudeli päringuid")
    ai_failures = models.PositiveSmallIntegerField(default=0, verbose_name="mudeli vigu")
    #: Whether the site's own listings (`valitsus.discover`) were read this run: None
    #: when the run had no need to read them (r95).
    discovery_ok = models.BooleanField(null=True, blank=True, verbose_name="loendid loetud")
    discovery = models.CharField(
        max_length=200, blank=True, default="", db_default="", verbose_name="loendid"
    )
    #: Other source failures of the same run, counted even when the agenda was stored.
    source_failures = models.PositiveSmallIntegerField(
        default=0, db_default=0, verbose_name="muid lugemisvigu"
    )
    agenda = models.ForeignKey(
        GovernmentAgenda,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="checks",
        verbose_name="päevakord",
    )

    class Meta:
        verbose_name = "päevakorra kontroll"
        verbose_name_plural = "päevakorra kontrollid"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.week} {self.state}"


class AgendaItemStatus(models.TextChoices):
    PENDING = "PENDING", "Ootab"
    ADDED = "ADDED", "Lisatud teemale"
    DISMISSED = "DISMISSED", "Jäetud vahele"


class AgendaItem(BaseModel):
    """One numbered item of a Government agenda, as published, with the model's verdict."""

    agenda = models.ForeignKey(
        GovernmentAgenda, on_delete=models.CASCADE, related_name="items", verbose_name="päevakord"
    )
    number = models.PositiveSmallIntegerField(verbose_name="punkt")
    title = models.CharField(max_length=1000, verbose_name="pealkiri")
    presenter = models.CharField(max_length=300, blank=True, verbose_name="esitaja")
    kind = models.CharField(max_length=120, blank=True, verbose_name="tüüp")
    text = models.TextField(blank=True, verbose_name="valitsuse selgitus")
    strength = models.CharField(
        max_length=16, choices=Strength.choices, blank=True, default="", verbose_name="hinnang"
    )
    reason = models.CharField(max_length=500, blank=True, verbose_name="põhjendus")
    #: An open Teema the item is plainly about; only one the model was offered.
    related_matter = models.ForeignKey(
        "matters.Matter",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="seotud teema",
    )
    #: What a person did with the item on its Teema (owner, 2026-11-22): «Lisa teemale»
    #: wrote a `Menetluse areng` (`development`), «Märgi loetuks» only recorded it.
    status = models.CharField(
        max_length=16,
        choices=AgendaItemStatus.choices,
        default=AgendaItemStatus.PENDING,
        db_default=AgendaItemStatus.PENDING,
        verbose_name="olek",
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="otsustas",
    )
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="otsustatud")
    #: The source changed this item after it was stored (`agenda.revise`, r95). A
    #: decided item keeps what the person saw; the new text is in the revision.
    revised_at = models.DateTimeField(null=True, blank=True, verbose_name="allikas muudetud")
    #: The item is gone from the published agenda. Kept as evidence, never deleted.
    source_removed_at = models.DateTimeField(
        null=True, blank=True, verbose_name="allikast eemaldatud"
    )
    development = models.ForeignKey(
        "matters.MatterProceduralDevelopment",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="märge",
    )
    #: The twice-weekly second look (`agenda_auto`, owner 17.12.2026): how sure the
    #: model is, 0–100, that the item and its Teema are the same matter; asked once.
    #: At `agenda_auto.THRESHOLD` or above the item went onto the Teema by itself.
    auto_confidence = models.PositiveSmallIntegerField(
        null=True, blank=True, verbose_name="automaatse sidumise kindlus"
    )
    auto_reason = models.CharField(
        max_length=300,
        blank=True,
        default="",
        db_default="",
        verbose_name="automaatse sidumise põhjendus",
    )
    auto_checked_at = models.DateTimeField(
        null=True, blank=True, verbose_name="automaatselt kontrollitud"
    )

    class Meta:
        verbose_name = "päevakorrapunkt"
        verbose_name_plural = "päevakorrapunktid"
        ordering = ["number"]
        constraints = [
            # One live item per number; an item the Government removed keeps its
            # number as evidence (r95 revisions).
            models.UniqueConstraint(
                fields=["agenda", "number"],
                condition=models.Q(source_removed_at__isnull=True),
                name="register_watch_agenda_item_live_once",
            ),
            models.CheckConstraint(
                condition=models.Q(strength__in=[s.value for s in Strength]),
                name="register_watch_agenda_item_strength",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.number}. {self.title}"

    @property
    def strength_tip(self) -> str:
        """What the grade beside this agenda item means, for the hover beside it."""
        return AGENDA_STRENGTH_TIPS.get(self.strength, "")

    @property
    def text_paragraphs(self) -> list[str]:
        return [part for part in self.text.split(chr(10) * 2) if part.strip()]


class GovernmentAgendaRevision(BaseModel):
    """One change the Government made to an agenda already stored (r95).

    Written once when a re-read gives a new `GovernmentAgenda.source_fingerprint`:
    what was added, changed, renumbered or removed, with the earlier text, so the
    publication history survives the update of the items."""

    agenda = models.ForeignKey(
        GovernmentAgenda,
        on_delete=models.CASCADE,
        related_name="revisions",
        verbose_name="päevakord",
    )
    previous_fingerprint = models.CharField(max_length=64, blank=True, default="")
    fingerprint = models.CharField(max_length=64)
    published_at = models.DateTimeField(null=True, blank=True, verbose_name="avaldatud")
    added = models.PositiveSmallIntegerField(default=0, verbose_name="lisandus")
    changed = models.PositiveSmallIntegerField(default=0, verbose_name="muutus")
    removed = models.PositiveSmallIntegerField(default=0, verbose_name="eemaldati")
    #: ``[{"number", "title", "change", "before", "after", "decided"}, …]``.
    changes = models.JSONField(default=list, blank=True, verbose_name="muudatused")

    class Meta:
        verbose_name = "päevakorra muudatus"
        verbose_name_plural = "päevakorra muudatused"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.agenda.session_date} +{self.added} ~{self.changed} -{self.removed}"


class RegisterState(BaseModel):
    """Whether one register is being read: one row per source (ADR 0278).

    Written once a night by the sweep (`app.register_watch.coverage`). A register
    counts as failing after `coverage.FAILED_NIGHTS` nights in a row.
    """

    source = models.CharField(
        max_length=20, choices=WatchSource.choices, unique=True, verbose_name="allikas"
    )
    last_read_at = models.DateTimeField(null=True, blank=True, verbose_name="viimati loetud")
    #: The first night of the present run of failures; empty while it is read.
    failing_since = models.DateField(null=True, blank=True, verbose_name="ei õnnestu alates")
    failed_nights = models.PositiveIntegerField(default=0, verbose_name="ebaõnnestunud öid")
    last_failed_on = models.DateField(null=True, blank=True, verbose_name="viimati ebaõnnestus")
    last_error = models.CharField(
        max_length=300, blank=True, default="", verbose_name="viimane viga"
    )

    class Meta:
        verbose_name = "registri seis"
        verbose_name_plural = "registrite seis"

    @property
    def is_failing(self) -> bool:
        from app.register_watch.coverage import FAILED_NIGHTS

        return self.failed_nights >= FAILED_NIGHTS


class RegisterAlert(BaseModel):
    """«Registri kontroll ebaõnnestus» in an administrator's bell (ADR 0278).

    One per administrator for each time a register stops being readable. It is
    presentation state of the account, like `CandidateNotice`.
    """

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="register_alerts",
        verbose_name="saaja",
    )
    source = models.CharField(max_length=20, choices=WatchSource.choices, verbose_name="allikas")
    failing_since = models.DateField(verbose_name="ei õnnestu alates")
    read_at = models.DateTimeField(null=True, blank=True, verbose_name="loetud")

    class Meta:
        verbose_name = "registri rikke teavitus"
        verbose_name_plural = "registri rikke teavitused"
        constraints = [
            models.UniqueConstraint(
                fields=["recipient", "source", "failing_since"], name="register_alert_once"
            )
        ]


class RegisterNoteSeen(BaseModel):
    """One person has seen a Teema's «Registri kontroll ebaõnnestus» (owner, 28.12.2026).

    Presentation state of the account, like `RegisterAlert`. ``failing_since`` names the
    failure: a register that is read again and then fails anew is said again.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="register_notes_seen",
        verbose_name="kasutaja",
    )
    matter = models.ForeignKey(
        "matters.Matter",
        on_delete=models.CASCADE,
        related_name="register_notes_seen",
        verbose_name="teema",
    )
    source = models.CharField(max_length=20, choices=WatchSource.choices, verbose_name="allikas")
    failing_since = models.DateField(verbose_name="ei õnnestu alates")

    class Meta:
        verbose_name = "nähtud registri rike"
        verbose_name_plural = "nähtud registri rikked"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "matter", "source", "failing_since"],
                name="register_note_seen_once",
            )
        ]


class CandidateNotice(BaseModel):
    """«Monitooring» in the bell: one unread notice per reader (ADR 0218 §7, ADR 0219).

    It counts the new drafts a sweep listed and the Government agendas a run stored.
    """

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="candidate_notices",
        verbose_name="saaja",
    )
    candidates = models.PositiveIntegerField(default=0, verbose_name="kandidaate")
    #: New Government agendas with at least one item that may matter (ADR 0219).
    agendas = models.PositiveIntegerField(default=0, db_default=0, verbose_name="päevakordi")
    #: Riigikogu invitations to koda on a bill no Teema follows yet (ADR 0225 §7).
    invitations = models.PositiveIntegerField(default=0, db_default=0, verbose_name="kutseid")
    read_at = models.DateTimeField(null=True, blank=True, verbose_name="loetud")

    class Meta:
        verbose_name = "uute eelnõude teavitus"
        verbose_name_plural = "uute eelnõude teavitused"
        indexes = [models.Index(fields=["recipient", "read_at"], name="candidate_notice_inbox")]


class RegisterNotice(BaseModel):
    """«Registris uus dokument» in the bell: one per Teema for its owner (ADR 0217 §6).

    A run that offers new documents on a Teema tells the Teema's owner once; a
    later run adds to the same unread notice instead of making another. It is
    presentation state of the owner's account, like `PersonalReminder`: read and
    unread by its own person only. It drops out of the inbox when every document
    it points to has been added or skipped (`app.register_watch.notices`).
    """

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="register_notices",
        verbose_name="saaja",
    )
    matter = models.ForeignKey(
        "matters.Matter",
        on_delete=models.CASCADE,
        related_name="register_notices",
        verbose_name="teema",
    )
    documents = models.PositiveIntegerField(default=0, verbose_name="dokumente")
    #: Riigikogu invitations to koda on this Teema's bills, or a changed deadline
    #: of one (ADR 0225 §7). Defaults in the database for a code-only rollback.
    invitations = models.PositiveIntegerField(default=0, db_default=0, verbose_name="kutseid")
    read_at = models.DateTimeField(null=True, blank=True, verbose_name="loetud")

    class Meta:
        verbose_name = "registriteavitus"
        verbose_name_plural = "registriteavitused"
        indexes = [models.Index(fields=["recipient", "read_at"], name="register_notice_inbox")]
