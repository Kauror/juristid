"""`manage.py fill_opinion_summaries`: the one-off step of the change to no accept step.

Owner, 16.12.2026: «Mida koda ütles» lines are accepted without a person. Every line
still waiting is accepted, and every accepted line fills its opinion's empty
Kokkuvõte (`koda_said.apply_waiting`). A Kokkuvõte a person wrote is never touched.
Prints counts only. Run once, in the release that makes the change.

``--ask-open-teemad N`` (owner, 16.12.2026: «run it on all the active topics»): then asks
the model for at most N opinions of open Teemad that have no Kokkuvõte, outside the
nightly limits; ``--dry-run`` only counts them. Needs the helper switched on.
"""

from __future__ import annotations

import json
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from app.ai_helpers import koda_said, switches
from app.ai_helpers.enums import Helper
from app.core import outbound


class Command(BaseCommand):
    help = "Accept waiting «Mida koda ütles» lines and fill empty opinion summaries."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--ask-open-teemad", type=int, default=0)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        out: dict[str, Any] = {} if options["dry_run"] else koda_said.apply_waiting()
        limit = options["ask_open_teemad"]
        if limit > 0:
            switch = switches.switch_for(Helper.KODA_SAID)
            if not switch.enabled or outbound.is_closed():
                raise CommandError("«Mida koda ütles» is switched off.")
            result = koda_said.ask(switch, limit, options["dry_run"], open_only=True)
            out["asked"] = result.as_dict()
        self.stdout.write(json.dumps(out, sort_keys=True))
