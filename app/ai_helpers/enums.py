"""The three helpers and the states of what they prepare (docs/adr/0255)."""

from __future__ import annotations

from django.db import models


class Helper(models.TextChoices):
    VALDKOND = "VALDKOND", "Valdkonna ja menetlusliigi ettepanekud"
    KODA_SAID = "KODA_SAID", "Mida koda ütles"
    BILL_CHANGES = "BILL_CHANGES", "Mis eelnõus muutus"
    SURVEY_MATCH = "SURVEY_MATCH", "Küsimustike sidumine kaasamisega"
    #: Empty «Adressaadid» of a sent opinion, from its letter (owner, 17.12.2026).
    ADDRESSEES = "ADDRESSEES", "Arvamuse adressaadid"


class ProposalStatus(models.TextChoices):
    PENDING = "PENDING", "Ootab otsust"
    ACCEPTED = "ACCEPTED", "Kinnitatud"
    DISMISSED = "DISMISSED", "Kõrvale jäetud"
    #: The model's answer failed a check (a value outside the vocabulary, a quote
    #: not in the source): kept for the administrator to see why, never offered.
    REJECTED = "REJECTED", "Kontrolli ei läbinud"
