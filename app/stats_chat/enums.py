"""Who may ask, and what became of a question (docs/adr/0260)."""

from __future__ import annotations

from django.db import models


class Audience(models.TextChoices):
    """Who may use the box while the module is on; a technical administrator sets it."""

    NOBODY = "NOBODY", "Mitte keegi"
    LISTED = "LISTED", "Ainult valitud inimesed"
    HEAD = "HEAD", "Osakonna juhataja ja valitud inimesed"
    EVERYONE = "EVERYONE", "Kõik kasutajad"


class QuestionStatus(models.TextChoices):
    RUNNING = "RUNNING", "Vastamisel"
    ANSWERED = "ANSWERED", "Vastatud"
    #: The model said the data cannot answer it; the card says so and suggests another question.
    CANNOT = "CANNOT", "Andmed ei vasta"
    #: A limit refused it before any request: nothing was sent to the model.
    REFUSED = "REFUSED", "Piirang"
    FAILED = "FAILED", "Ebaõnnestus"


class Feedback(models.TextChoices):
    USEFUL = "USEFUL", "Oli kasulik"
    WRONG = "WRONG", "Vale vastus"
