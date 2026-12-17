"""The helpers' switches and their change log (docs/adr/0255 §1–§2)."""

from __future__ import annotations

from django.conf import settings
from django.db import models

from app.ai_helpers.enums import Helper, ProposalStatus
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
