"""The helpers and the states of what they prepare (docs/adr/0255, docs/adr/0264)."""

from __future__ import annotations

from django.db import models


class Helper(models.TextChoices):
    VALDKOND = "VALDKOND", "Valdkonna ja menetlusliigi ettepanekud"
    KODA_SAID = "KODA_SAID", "Mida koda ütles"
    BILL_CHANGES = "BILL_CHANGES", "Mis eelnõus muutus"
    SURVEY_MATCH = "SURVEY_MATCH", "Küsimustike sidumine kaasamisega"
    #: Empty «Adressaadid» of a sent opinion, from its letter (owner, 17.12.2026).
    ADDRESSEES = "ADDRESSEES", "Arvamuse adressaadid"
    #: ADR 0227's two analyses, switched on for followed bills (owner, 19.12.2026; ADR 0264).
    POSITIONS = "POSITIONS", "Teiste seisukohad"
    #: Koda's proposals and what became of them at each stage (ADR 0264).
    OUTCOMES = "OUTCOMES", "Koja ettepanekute arvestamine"
    #: Koda's earlier opinions on the same act or subject as a new Teema (owner, 20.12.2026;
    #: ADR 0265).
    PAST_POSITIONS = "PAST_POSITIONS", "Varasemad seisukohad"


class ProposalStatus(models.TextChoices):
    PENDING = "PENDING", "Ootab otsust"
    ACCEPTED = "ACCEPTED", "Kinnitatud"
    DISMISSED = "DISMISSED", "Kõrvale jäetud"
    #: The model's answer failed a check (a value outside the vocabulary, a quote
    #: not in the source): kept for the administrator to see why, never offered.
    REJECTED = "REJECTED", "Kontrolli ei läbinud"


class ProposalStage(models.TextChoices):
    """Where a proposal's outcome was read from, in procedural order (ADR 0264 §2)."""

    MINISTRY = "MINISTRY", "Ministeeriumi vastus"
    SUBMITTED = "SUBMITTED", "Riigikogule esitatud eelnõu"
    READING = "READING", "Riigikogu lugemine"
    ADOPTED = "ADOPTED", "Vastuvõetud õigusakt"


#: `ProposalStage` values, earliest first: a later stage's outcome is the newer one.
STAGE_ORDER = (
    ProposalStage.MINISTRY,
    ProposalStage.SUBMITTED,
    ProposalStage.READING,
    ProposalStage.ADOPTED,
)


class Outcome(models.TextChoices):
    """What became of a proposal (ADR 0227 §5; the words of `riigikogu/_outcomes.html`)."""

    REFLECTED = "REFLECTED", "Arvestatud"
    PARTIAL = "PARTIAL", "Osaliselt"
    NOT_REFLECTED = "NOT_REFLECTED", "Ei arvestatud"
    REVERSED = "REVERSED", "Hiljem tagasi võetud"
    INSUFFICIENT = "INSUFFICIENT", "Tõendeid napib"


class EvidenceLevel(models.TextChoices):
    """How strong the evidence of an outcome is (ADR 0227 §6)."""

    DIRECT = "DIRECT", "Otsene tõend"
    SHARED = "SHARED", "Ühine panus"
    ALIGNMENT = "ALIGNMENT", "Sisuline kokkulangevus"
    INSUFFICIENT = "INSUFFICIENT", "Tõendeid napib"


class Verdict(models.TextChoices):
    """A lawyer's mark on a proposal (owner, 20.12.2026): what became of it, in their judgement.

    The model only points to where an answer may be (`ProposalOutcome`); nothing counts in
    Statistika until a lawyer has marked the proposal. The buttons answer «Kas arvestati?»
    (owner, 20.12.2026: «Ei tea» removed)."""

    YES = "YES", "Jah"
    PARTLY = "PARTLY", "Osaliselt"
    NO = "NO", "Ei"


#: `Verdict` values in the order the buttons and Statistika show them.
VERDICT_ORDER = (Verdict.YES, Verdict.PARTLY, Verdict.NO)


class ProposalAction(models.TextChoices):
    """What a person did to a proposal of the ledger (`ProposalChange`)."""

    MARK = "MARK", "Märkis"
    EDIT = "EDIT", "Muutis"
    MERGE = "MERGE", "Ühendas"
    REMOVE = "REMOVE", "Eemaldas"
    RESTORE = "RESTORE", "Taastas"
    ADD = "ADD", "Lisas"
    SOURCE = "SOURCE", "Valis allika"


class ListingState(models.TextChoices):
    """Whether a sent opinion's proposals have been listed."""

    DONE = "DONE", "Loetud"
    FAILED = "FAILED", "Ebaõnnestus"
