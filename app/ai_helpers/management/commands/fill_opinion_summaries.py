"""`manage.py fill_opinion_summaries`: the one-off step of the change to no accept step.

Owner, 16.12.2026: «Mida koda ütles» lines are accepted without a person. Every line
still waiting is accepted, and every accepted line fills its opinion's empty
Kokkuvõte (`koda_said.apply_waiting`). A Kokkuvõte a person wrote is never touched.
Prints counts only. Run once, in the release that makes the change.
"""

from __future__ import annotations

import json
from typing import Any

from django.core.management.base import BaseCommand

from app.ai_helpers import koda_said


class Command(BaseCommand):
    help = "Accept waiting «Mida koda ütles» lines and fill empty opinion summaries."

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write(json.dumps(koda_said.apply_waiting()))
