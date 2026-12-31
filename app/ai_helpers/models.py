"""The helpers' switches and their change log (docs/adr/0255 §1–§2)."""

from __future__ import annotations

from django.conf import settings
from django.db import models

from app.ai_helpers.enums import (
    CHECK_CHOICES,
    EvidenceLevel,
    Helper,
    ListingState,
    Outcome,
    ProposalAction,
    ProposalStage,
    ProposalStatus,
    SuggestionAction,
    SuggestionKind,
    Verdict,
)
from app.core.models import BaseModel

#: What one run may take at most, and what a new switch starts with.
BATCH_DEFAULT = 20
BATCH_MAX = 200
#: Helper 3: at most this many of the Riigikogu bills open Teemad follow (KO 16.12.2026: every
#: linked bill, limit about 40; was five hand-picked bills).
BILLS_MAX = 40


class HelperSwitch(BaseModel):
    """One helper: whether it runs, and over what.

    Created off by the migration, one row per `Helper`, and changed only on
    Haldus → «AI abilised» by a verified technical administrator.
    """

    helper = models.CharField(
        max_length=16, choices=Helper.choices, unique=True, verbose_name="abiline"
    )
    enabled = models.BooleanField(default=False, verbose_name="sees")
    #: Only these Teemad when any are listed; none listed means every eligible Teema.
    matters = models.ManyToManyField(
        "matters.Matter", blank=True, related_name="+", verbose_name="ainult need teemad"
    )
    #: Only Teemad whose vastutaja is one of these, when any are listed.
    owners = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name="+", verbose_name="ainult nende teemad"
    )
    #: Unused since 16.12.2026: `BILL_CHANGES` takes the bills open Teemad follow
    #: (`bill_changes.linked_uuids`); kept so no migration is needed.
    bills = models.ManyToManyField(
        "riigikogu.Bill", blank=True, related_name="+", verbose_name="eelnõud"
    )
    batch_size = models.PositiveSmallIntegerField(default=BATCH_DEFAULT, verbose_name="partii")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="muutis",
    )

    class Meta:
        verbose_name = "AI abilise lüliti"
        verbose_name_plural = "AI abiliste lülitid"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(helper__in=Helper.values), name="ai_helpers_switch_helper"
            ),
            models.CheckConstraint(
                condition=models.Q(batch_size__gte=1, batch_size__lte=BATCH_MAX),
                name="ai_helpers_switch_batch",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.helper} {'sees' if self.enabled else 'väljas'}"


class HelperSwitchChange(BaseModel):
    """Who changed a switch, when, and from what to what. Written once, never edited."""

    switch = models.ForeignKey(
        HelperSwitch, on_delete=models.CASCADE, related_name="changes", verbose_name="lüliti"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="muutja",
    )
    before = models.JSONField(default=dict, blank=True, verbose_name="enne")
    after = models.JSONField(default=dict, blank=True, verbose_name="pärast")

    class Meta:
        verbose_name = "AI abilise lüliti muudatus"
        verbose_name_plural = "AI abiliste lülitite muudatused"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.switch_id} {self.created_at:%Y-%m-%d %H:%M}"


class ValdkondProposal(BaseModel):
    """Helper 1's proposal for one Teema: Valdkonnad and a Menetlusliik (docs/adr/0255 §3.1).

    Nothing here is written to the Teema until a person confirms it on Haldus →
    AI abilised. Keys rather than rows for the areas, so a retired area is
    skipped at confirmation instead of failing it.
    """

    matter = models.ForeignKey(
        "matters.Matter", on_delete=models.CASCADE, related_name="+", verbose_name="teema"
    )
    policy_area_keys = models.JSONField(default=list, blank=True, verbose_name="valdkonnad")
    track = models.CharField(max_length=32, blank=True, verbose_name="menetlusliik")
    #: The sender the title review names (ADR 0215): a question of its own on Haldus →
    #: «Ootab otsust», answered below and never with the Menetlusliik (docs/adr/0283 §15).
    sender = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="saatja",
    )
    #: h / m / l: kindel, tõenäoline, oletus.
    confidence = models.CharField(max_length=1, verbose_name="kindlus")
    reason = models.CharField(max_length=500, blank=True, verbose_name="põhjendus")
    status = models.CharField(
        max_length=16,
        choices=ProposalStatus.choices,
        default=ProposalStatus.PENDING,
        db_index=True,
        verbose_name="olek",
    )
    #: Why an answer failed its check (REJECTED), in the page's words.
    rejected_why = models.CharField(max_length=300, blank=True, verbose_name="miks tagasi")
    model = models.CharField(max_length=80, blank=True, verbose_name="mudel")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="otsustaja",
    )
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="otsustatud")
    #: The answer about ``sender``, whatever was said about the rest of the proposal.
    sender_status = models.CharField(
        max_length=16,
        choices=ProposalStatus.choices,
        default=ProposalStatus.PENDING,
        db_default=ProposalStatus.PENDING.value,
        verbose_name="saatja olek",
    )
    sender_decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="saatja otsustaja",
    )
    sender_decided_at = models.DateTimeField(
        null=True, blank=True, verbose_name="saatja otsustatud"
    )

    class Meta:
        verbose_name = "valdkonna ettepanek (AI)"
        verbose_name_plural = "valdkonna ettepanekud (AI)"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(confidence__in=["h", "m", "l"]),
                name="ai_helpers_valdkond_confidence",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=ProposalStatus.values),
                name="ai_helpers_valdkond_status",
            ),
            models.CheckConstraint(
                condition=models.Q(sender_status__in=ProposalStatus.values),
                name="ai_helpers_valdkond_sender_status",
            ),
            models.UniqueConstraint(
                fields=["matter"],
                condition=models.Q(status="PENDING"),
                name="ai_helpers_valdkond_one_pending",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.matter_id} {self.status}"


class OpinionLine(BaseModel):
    """Helper 2's one line of what Koda said in a sent opinion (docs/adr/0255 §3.2).

    ``quote`` is the opinion's own passage the line rests on; it was found word
    for word in the opinion's text, or the row is REJECTED and never offered.
    Accepted lines are shown on Haldus → AI abilised and on the Teema's «AI» tab.
    """

    submission = models.OneToOneField(
        "submissions.Submission",
        on_delete=models.CASCADE,
        related_name="+",
        verbose_name="arvamus",
    )
    line = models.CharField(max_length=300, verbose_name="mida koda ütles")
    quote = models.TextField(blank=True, verbose_name="tsitaat arvamusest")
    #: The model's own line, kept when a person edits ``line`` before accepting.
    proposed_line = models.CharField(max_length=300, blank=True, verbose_name="mudeli rida")
    status = models.CharField(
        max_length=16,
        choices=ProposalStatus.choices,
        default=ProposalStatus.PENDING,
        db_index=True,
        verbose_name="olek",
    )
    rejected_why = models.CharField(max_length=300, blank=True, verbose_name="miks tagasi")
    model = models.CharField(max_length=80, blank=True, verbose_name="mudel")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="otsustaja",
    )
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="otsustatud")

    class Meta:
        verbose_name = "arvamuse rida (AI)"
        verbose_name_plural = "arvamuste read (AI)"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=ProposalStatus.values),
                name="ai_helpers_opinion_line_status",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.submission_id} {self.status}"


class AddresseeFill(BaseModel):
    """«Arvamuse adressaadid»: who a sent opinion was addressed to, read from its letter
    (owner, 17.12.2026: «if the model is not sure, it should not be marked»).

    One row per opinion asked about. ``found`` is what the model named, each with
    the passage of the letter it read it from; ``organisations`` the catalogue
    rows those names are, by name or alias. ACCEPTED: every name was in the
    letter word for word and is exactly one organisation, and the opinion's empty
    «Adressaadid» were filled with them. REJECTED: the model was not sure, or a
    check failed (``rejected_why``); nothing was written.
    """

    submission = models.OneToOneField(
        "submissions.Submission",
        on_delete=models.CASCADE,
        related_name="+",
        verbose_name="arvamus",
    )
    found = models.JSONField(default=list, blank=True, verbose_name="mudeli leitud")
    organisations = models.ManyToManyField(
        "organisations.Organisation", blank=True, related_name="+", verbose_name="adressaadid"
    )
    status = models.CharField(
        max_length=16,
        choices=ProposalStatus.choices,
        default=ProposalStatus.PENDING,
        db_index=True,
        verbose_name="olek",
    )
    rejected_why = models.CharField(max_length=300, blank=True, verbose_name="miks tagasi")
    model = models.CharField(max_length=80, blank=True, verbose_name="mudel")
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="otsustatud")

    class Meta:
        verbose_name = "arvamuse adressaadid (AI)"
        verbose_name_plural = "arvamuste adressaadid (AI)"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=ProposalStatus.values),
                name="ai_helpers_addressee_fill_status",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.submission_id} {self.status}"


class SurveyMatch(BaseModel):
    """Helper 4's suggestion: which Kaasamine an unlinked LimeSurvey survey belongs to.

    One row per survey, asked once. Confirming fills the Kaasamine's «Küsimustiku link»
    through `update_engagement`, as the person who confirmed (docs/adr/0255 §3.4).
    """

    host = models.CharField(max_length=200, verbose_name="LimeSurvey")
    survey_id = models.PositiveIntegerField(verbose_name="küsimustiku number")
    title = models.CharField(max_length=500, blank=True, verbose_name="küsimustiku pealkiri")
    starts_on = models.DateField(null=True, blank=True, verbose_name="algus")
    ends_on = models.DateField(null=True, blank=True, verbose_name="lõpp")
    engagement = models.ForeignKey(
        "matters.MatterEngagement",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="kaasamine",
    )
    #: h / m / l: kindel, tõenäoline, oletus.
    confidence = models.CharField(max_length=1, blank=True, verbose_name="kindlus")
    reason = models.CharField(max_length=500, blank=True, verbose_name="põhjendus")
    status = models.CharField(
        max_length=16,
        choices=ProposalStatus.choices,
        default=ProposalStatus.PENDING,
        db_index=True,
        verbose_name="olek",
    )
    rejected_why = models.CharField(max_length=300, blank=True, verbose_name="miks tagasi")
    model = models.CharField(max_length=80, blank=True, verbose_name="mudel")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="otsustaja",
    )
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="otsustatud")

    class Meta:
        verbose_name = "küsimustiku sidumise ettepanek (AI)"
        verbose_name_plural = "küsimustike sidumise ettepanekud (AI)"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["host", "survey_id"], name="ai_helpers_survey_once"),
            models.CheckConstraint(
                condition=models.Q(status__in=ProposalStatus.values),
                name="ai_helpers_survey_match_status",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.host}/{self.survey_id} {self.status}"


class NewsMatch(BaseModel):
    """A koda.ee news article and the Teemad it seems to be about (docs/adr/0283 §9).

    One row per article, suggested once. «Jah» files it on the chosen Teemad as an
    `Ülevaade / uudis` of the kind Uudis. An article somebody filed by hand meanwhile is no
    longer waiting; nothing has to close the row (`news_match.waiting`).
    """

    url = models.URLField(max_length=1000, verbose_name="aadress")
    #: `news_match.address_key` of ``url``: how the same page is recognised however written.
    address = models.CharField(max_length=1000, unique=True, verbose_name="võrreldav aadress")
    title = models.CharField(max_length=300, verbose_name="pealkiri")
    published_on = models.DateField(verbose_name="avaldamise kuupäev")
    matters = models.ManyToManyField("matters.Matter", related_name="+", verbose_name="teemad")
    reason = models.CharField(max_length=500, blank=True, verbose_name="põhjendus")
    #: The file on the page that is also a document of the Teemad, when that is why it was
    #: suggested (`news_watch`); no model said anything then.
    same_file = models.CharField(
        max_length=400, blank=True, default="", db_default="", verbose_name="sama fail"
    )
    status = models.CharField(
        max_length=16,
        choices=ProposalStatus.choices,
        default=ProposalStatus.PENDING,
        db_index=True,
        verbose_name="olek",
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="otsustaja",
    )
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="otsustatud")

    class Meta:
        verbose_name = "uudise sidumise ettepanek"
        verbose_name_plural = "uudiste sidumise ettepanekud"
        ordering = ["-published_on", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=ProposalStatus.values),
                name="ai_helpers_news_match_status",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.address} {self.status}"


class OpinionListing(BaseModel):
    """That one sent opinion's proposals were listed (docs/adr/0264 §1): asked once per text.

    ``digest`` is the sent text's; an opinion whose text is unchanged is never read twice,
    whether it held proposals or none.
    """

    submission = models.OneToOneField(
        "submissions.Submission",
        on_delete=models.CASCADE,
        related_name="+",
        verbose_name="arvamus",
    )
    digest = models.CharField(max_length=64, blank=True, verbose_name="teksti räsi")
    state = models.CharField(
        max_length=8,
        choices=ListingState.choices,
        default=ListingState.DONE,
        verbose_name="olek",
    )
    attempts = models.PositiveSmallIntegerField(default=0, verbose_name="katseid")
    error = models.CharField(max_length=300, blank=True, verbose_name="viga")
    model = models.CharField(max_length=80, blank=True, verbose_name="mudel")
    mocked = models.BooleanField(default=False, verbose_name="näidis")

    class Meta:
        verbose_name = "arvamuse ettepanekute lugemine (AI)"
        verbose_name_plural = "arvamuste ettepanekute lugemised (AI)"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(state__in=ListingState.values),
                name="ai_helpers_listing_state",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.submission_id} {self.state}"


class KodaProposal(BaseModel):
    """One concrete proposal koda made in a sent opinion: a row of the ledger (ADR 0264 §1).

    ``quote`` is the opinion's own passage the proposal rests on, found in its text word
    for word; a proposal without one is REJECTED and never shown. Owner, 19.12.2026: a
    proposal that passes the check is ACCEPTED at once, without a person; a lawyer may
    set one aside (DISMISSED) or reword it (``proposed_text`` keeps the model's wording).
    """

    submission = models.ForeignKey(
        "submissions.Submission",
        on_delete=models.CASCADE,
        related_name="+",
        verbose_name="arvamus",
    )
    #: The opinion's Teema, kept here for the Teema's tab and for Statistika.
    matter = models.ForeignKey(
        "matters.Matter", on_delete=models.CASCADE, related_name="+", verbose_name="teema"
    )
    #: The proposal's place in the opinion, from 1.
    position = models.PositiveSmallIntegerField(verbose_name="järjekord")
    text = models.CharField(max_length=500, verbose_name="ettepanek")
    proposed_text = models.CharField(max_length=500, blank=True, verbose_name="mudeli sõnastus")
    provision = models.CharField(max_length=200, blank=True, verbose_name="säte")
    quote = models.TextField(blank=True, verbose_name="tsitaat arvamusest")
    status = models.CharField(
        max_length=16,
        choices=ProposalStatus.choices,
        default=ProposalStatus.ACCEPTED,
        db_index=True,
        verbose_name="olek",
    )
    rejected_why = models.CharField(max_length=300, blank=True, verbose_name="miks tagasi")
    model = models.CharField(max_length=80, blank=True, verbose_name="mudel")
    mocked = models.BooleanField(default=False, verbose_name="näidis")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="otsustaja",
    )
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="otsustatud")
    #: The lawyer's mark and their own words (owner, 20.12.2026). Empty: not marked yet.
    verdict = models.CharField(
        max_length=8, choices=Verdict.choices, blank=True, default="", verbose_name="hinnang"
    )
    note = models.TextField(blank=True, verbose_name="juristi märkus")
    marked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="märkija",
    )
    marked_at = models.DateTimeField(null=True, blank=True, verbose_name="märgitud")
    #: The pointer kept as the place that shows the lawyer's answer.
    chosen_outcome = models.ForeignKey(
        "ProposalOutcome",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="valitud allikas",
    )
    #: A proposal merged into another («Ühenda»): it leaves the ledger (DISMISSED) and its
    #: passages and pointers are shown with the one it was merged into.
    merged_into = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="merged",
        verbose_name="ühendatud ettepanekuga",
    )
    #: The listing's guess that this proposal repeats another of the same opinion.
    repeats = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="võimalik kordus",
    )
    #: Added by a lawyer, not found by the model («Lisa ettepanek»).
    by_hand = models.BooleanField(default=False, verbose_name="käsitsi lisatud")
    #: Two readings of the sources differed, or one was unsure: a person answers it on its
    #: own, never with others in one press (ADR 0283 §4). Written by `ledger.flag`.
    look_again = models.BooleanField(default=False, db_default=False, verbose_name="vaata üle")
    #: What the second reading answered; empty when it could not tell or agreed.
    second_reading = models.CharField(
        max_length=8,
        choices=Verdict.choices,
        blank=True,
        default="",
        db_default="",
        verbose_name="teine lugemine",
    )

    class Meta:
        verbose_name = "koja ettepanek (AI)"
        verbose_name_plural = "koja ettepanekud (AI)"
        ordering = ["submission_id", "position"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=ProposalStatus.values),
                name="ai_helpers_koda_proposal_status",
            ),
            models.UniqueConstraint(
                fields=["submission", "position"], name="ai_helpers_koda_proposal_place"
            ),
            models.CheckConstraint(
                condition=models.Q(verdict__in=["", *Verdict.values]),
                name="ai_helpers_koda_proposal_verdict",
            ),
            models.CheckConstraint(
                condition=models.Q(second_reading__in=["", *Verdict.values]),
                name="ai_helpers_koda_proposal_second",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.submission_id} #{self.position} {self.status}"


class ProposalOutcome(BaseModel):
    """What one source shows became of one proposal at one stage (docs/adr/0264 §2–§4).

    Written only by `app.ai_helpers.outcomes.record`. ``quote`` is the source's own
    passage, found in it word for word. ``official``: an official document names koda's
    proposal and the decision (a ministry's comment table, the lead committee's list of
    amendments); anything read by comparing texts is at most ALIGNMENT and never says
    koda caused the change (ADR 0227 §6). One ``current`` row per proposal and stage;
    a different later reading replaces it and the old row is kept, not current.

    A person confirms or sets aside (``status``). Statistika counts an official row
    unless it was set aside, and any other row only once confirmed
    (`outcomes.counted`; owner, 19.12.2026).
    """

    proposal = models.ForeignKey(
        KodaProposal, on_delete=models.CASCADE, related_name="outcomes", verbose_name="ettepanek"
    )
    stage = models.CharField(max_length=12, choices=ProposalStage.choices, verbose_name="etapp")
    #: The stage in the source's own words when it has them («II lugemine»).
    stage_label = models.CharField(max_length=120, blank=True, verbose_name="etapi nimetus")
    outcome = models.CharField(max_length=16, choices=Outcome.choices, verbose_name="tulemus")
    evidence_level = models.CharField(
        max_length=12, choices=EvidenceLevel.choices, verbose_name="tõendi tugevus"
    )
    official = models.BooleanField(default=False, verbose_name="ametlik tõend")
    quote = models.TextField(blank=True, verbose_name="tsitaat allikast")
    explanation = models.CharField(max_length=1000, blank=True, verbose_name="selgitus")
    #: The model's own explanation once a person reworded it (ADR 0283 §3). A later reading
    #: with the same result never writes over a reworded one (`outcomes.record`).
    proposed_explanation = models.CharField(
        max_length=1000, blank=True, default="", db_default="", verbose_name="mudeli selgitus"
    )
    explanation_edited = models.BooleanField(
        default=False, db_default=False, verbose_name="selgitus muudetud"
    )
    source_title = models.CharField(max_length=500, blank=True, verbose_name="allikas")
    source_url = models.URLField(max_length=1000, blank=True, verbose_name="allika aadress")
    #: The source document's own id (a Riigikogu file's uuid, a register document's id).
    source_document = models.CharField(max_length=120, blank=True, verbose_name="allika tunnus")
    source_digest = models.CharField(max_length=64, blank=True, verbose_name="allika räsi")
    bill = models.ForeignKey(
        "riigikogu.Bill",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="eelnõu",
    )
    analysis = models.ForeignKey(
        "riigikogu.Analysis",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="analüüs",
    )
    current = models.BooleanField(default=True, db_index=True, verbose_name="kehtiv")
    status = models.CharField(
        max_length=16,
        choices=ProposalStatus.choices,
        default=ProposalStatus.PENDING,
        db_index=True,
        verbose_name="olek",
    )
    model = models.CharField(max_length=80, blank=True, verbose_name="mudel")
    mocked = models.BooleanField(default=False, verbose_name="näidis")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="otsustaja",
    )
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="otsustatud")

    class Meta:
        verbose_name = "ettepaneku tulemus (AI)"
        verbose_name_plural = "ettepanekute tulemused (AI)"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(stage__in=ProposalStage.values),
                name="ai_helpers_outcome_stage",
            ),
            models.CheckConstraint(
                condition=models.Q(outcome__in=Outcome.values),
                name="ai_helpers_outcome_outcome",
            ),
            models.CheckConstraint(
                condition=models.Q(evidence_level__in=EvidenceLevel.values),
                name="ai_helpers_outcome_evidence",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=ProposalStatus.values),
                name="ai_helpers_outcome_status",
            ),
            models.UniqueConstraint(
                fields=["proposal", "stage"],
                condition=models.Q(current=True),
                name="ai_helpers_outcome_one_current",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.proposal_id} {self.stage} {self.outcome}"


class ProposalChange(BaseModel):
    """One thing a person did to a proposal of the ledger, kept for good (owner, 20.12.2026).

    ``before`` and ``after`` hold what changed (wording, mark, note, the proposal merged into),
    so an edit, a merge or a removal can always be read back and undone by hand.
    """

    proposal = models.ForeignKey(
        KodaProposal, on_delete=models.CASCADE, related_name="changes", verbose_name="ettepanek"
    )
    action = models.CharField(max_length=8, choices=ProposalAction.choices, verbose_name="tegevus")
    before = models.JSONField(default=dict, blank=True, verbose_name="enne")
    after = models.JSONField(default=dict, blank=True, verbose_name="pärast")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="tegija",
    )

    class Meta:
        verbose_name = "ettepaneku muudatus"
        verbose_name_plural = "ettepanekute muudatused"
        ordering = ["created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(action__in=ProposalAction.values),
                name="ai_helpers_proposal_change_action",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.proposal_id} {self.action}"


class StageCheck(BaseModel):
    """When a stage step of «Koja ettepanekute arvestamine», or «Teiste seisukohad»
    (`POSITIONS_CHECK`), last read one bill through.

    A night reads at most its batch of bills per stage: the bills never checked first,
    then the longest unchecked (`outcomes.in_check_order`), so every followed bill comes
    round. Written only by `outcomes.mark_checked`, after a bill was finished without a
    failed read and without the spending limit stopping it. The Riigikogu step, which
    reads the bill as sent and its readings at once, keeps its checks under READING.
    """

    bill = models.ForeignKey(
        "riigikogu.Bill", on_delete=models.CASCADE, related_name="+", verbose_name="eelnõu"
    )
    stage = models.CharField(max_length=12, choices=CHECK_CHOICES, verbose_name="etapp")
    checked_at = models.DateTimeField(verbose_name="kontrollitud")

    class Meta:
        verbose_name = "eelnõu etapi kontroll (AI)"
        verbose_name_plural = "eelnõude etappide kontrollid (AI)"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(stage__in=[value for value, _ in CHECK_CHOICES]),
                name="ai_helpers_stage_check_stage",
            ),
            models.UniqueConstraint(fields=["bill", "stage"], name="ai_helpers_stage_check_once"),
        ]

    def __str__(self) -> str:
        return f"{self.bill_id} {self.stage} {self.checked_at:%Y-%m-%d}"


class FindingDecision(BaseModel):
    """A person's «Jäta kõrvale» on a finding kept inside an analysis; earlier, also «Kinnita».

    «Teiste seisukohad» keeps its findings in an `riigikogu.Analysis` row that is replaced
    when a new opinion arrives, so a decision is tied to the finding itself:
    ``fingerprint`` is the SHA-256 of the source document and the quoted passage
    (`outcomes.fingerprint`), and it is kept per Teema.
    """

    helper = models.CharField(max_length=16, choices=Helper.choices, verbose_name="abiline")
    matter = models.ForeignKey(
        "matters.Matter", on_delete=models.CASCADE, related_name="+", verbose_name="teema"
    )
    fingerprint = models.CharField(max_length=64, verbose_name="leiu sõrmejälg")
    status = models.CharField(max_length=16, choices=ProposalStatus.choices, verbose_name="olek")
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="otsustaja",
    )
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="otsustatud")

    class Meta:
        verbose_name = "leiu otsus (AI)"
        verbose_name_plural = "leidude otsused (AI)"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=["ACCEPTED", "DISMISSED"]),
                name="ai_helpers_finding_decision_status",
            ),
            models.UniqueConstraint(
                fields=["helper", "matter", "fingerprint"], name="ai_helpers_finding_decision_once"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.helper} {self.matter_id} {self.status}"


class PositionSeen(BaseModel):
    """One person has seen another organisation's opinion under «Teiste seisukohad» on a Teema.

    Presentation state of the account, like `RegisterNoteSeen`: the dot by the section and the
    tab's number are for the opinions this person has not seen there (ADR 0264, 31.12.2026).
    ``document`` is the opinion, not a quote from it, so comparing again asks nobody again.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="+",
        verbose_name="kasutaja",
    )
    matter = models.ForeignKey(
        "matters.Matter", on_delete=models.CASCADE, related_name="+", verbose_name="teema"
    )
    document = models.CharField(max_length=100, verbose_name="arvamus")

    class Meta:
        verbose_name = "nähtud arvamus (AI)"
        verbose_name_plural = "nähtud arvamused (AI)"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "matter", "document"], name="ai_helpers_position_seen_once"
            )
        ]


class PastPositions(BaseModel):
    """«Varasemad seisukohad» for one Teema: koda's earlier opinions the model kept (ADR 0265).

    One row per Teema, replaced when the Teema's own words change (``digest``). ``items``
    are the kept opinions, best first, each ``{submission, matter, why, quote, differs,
    differs_quote, fingerprint}``; ``candidates`` the opinions that were sent; ``rejected``
    the answers that failed the word-for-word check, with why. A person's «Kinnita» or
    «Jäta kõrvale» is a `FindingDecision` on the item's fingerprint, so it outlives a re-ask.
    """

    matter = models.OneToOneField(
        "matters.Matter", on_delete=models.CASCADE, related_name="+", verbose_name="teema"
    )
    #: SHA-256 of the Teema's own words the search started from.
    digest = models.CharField(max_length=64, verbose_name="lähteteksti sõrmejälg")
    status = models.CharField(
        max_length=16, choices=ListingState.choices, db_index=True, verbose_name="olek"
    )
    items = models.JSONField(default=list, blank=True, verbose_name="leitud arvamused")
    candidates = models.JSONField(default=list, blank=True, verbose_name="saadetud arvamused")
    rejected = models.JSONField(default=list, blank=True, verbose_name="kontrolli ei läbinud")
    attempts = models.PositiveSmallIntegerField(default=0, verbose_name="katseid")
    model = models.CharField(max_length=80, blank=True, verbose_name="mudel")
    asked_at = models.DateTimeField(null=True, blank=True, verbose_name="küsitud")

    class Meta:
        verbose_name = "varasemad seisukohad (AI)"
        verbose_name_plural = "varasemad seisukohad (AI)"
        ordering = ["-asked_at", "-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=ListingState.values),
                name="ai_helpers_past_positions_status",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.matter_id} {self.status} {len(self.items or [])}"


class SuggestionChange(BaseModel):
    """One thing a person did to a prepared suggestion, kept for good (docs/adr/0283 §3).

    `ProposalChange` is the same for the ledger of koda's proposals; this is for the kinds
    without a history of their own, and for «Pole kindel» of every kind. ``item`` is the
    suggestion's own id: the kinds live in different tables. ``before`` and ``after`` hold
    what changed, so «Võta tagasi» knows what an acceptance wrote.
    """

    kind = models.CharField(max_length=8, choices=SuggestionKind.choices, verbose_name="liik")
    item = models.UUIDField(verbose_name="ettepanek")
    matter = models.ForeignKey(
        "matters.Matter", on_delete=models.CASCADE, related_name="+", verbose_name="teema"
    )
    action = models.CharField(
        max_length=8, choices=SuggestionAction.choices, verbose_name="tegevus"
    )
    before = models.JSONField(default=dict, blank=True, verbose_name="enne")
    after = models.JSONField(default=dict, blank=True, verbose_name="pärast")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="tegija",
    )

    class Meta:
        verbose_name = "ettepaneku otsuse ajalugu"
        verbose_name_plural = "ettepanekute otsuste ajalugu"
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["kind", "item", "-created_at"], name="ai_helpers_suggchange_item")
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind__in=SuggestionKind.values),
                name="ai_helpers_suggchange_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(action__in=SuggestionAction.values),
                name="ai_helpers_suggchange_action",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.item} {self.action}"


class UnsureMark(BaseModel):
    """«Pole kindel»: somebody looked at a waiting suggestion and could not say (ADR 0283 §2).

    The suggestion keeps waiting and counts nowhere; it only moves to its own filter. Not the
    verdict «Ei tea» the owner removed on 20.12.2026: nothing is answered.
    """

    kind = models.CharField(max_length=8, choices=SuggestionKind.choices, verbose_name="liik")
    item = models.UUIDField(verbose_name="ettepanek")
    matter = models.ForeignKey(
        "matters.Matter", on_delete=models.CASCADE, related_name="+", verbose_name="teema"
    )
    marked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="märkija",
    )

    class Meta:
        verbose_name = "ettepanek, milles pole kindel"
        verbose_name_plural = "ettepanekud, milles pole kindel"
        constraints = [
            models.UniqueConstraint(fields=["kind", "item"], name="ai_helpers_unsure_one"),
            models.CheckConstraint(
                condition=models.Q(kind__in=SuggestionKind.values), name="ai_helpers_unsure_kind"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.item}"
