"""Read the ECB's USD reference rate and store what is new, insert-only (ADR 0236 amendment,
owner decision J-12 option C, 30.11.2026). See `app.ai_usage.ecb` for every rule.

    manage.py fetch_ecb_rates                 # an operator's run, any time
    manage.py fetch_ecb_rates --outcome-json  # the nightly cycle's ``ecb-fx`` step

Never rewrites a stored rate. Exit 0 when the source was read (rates stored, nothing new, or a
conflicting value refused and reported); 1 when nothing could be stored because the source was
unavailable or its answer was refused. Switched off (``JURISTID_AI_FX_FETCH``): fetches nothing,
exit 0. The last line with ``--outcome-json`` is the machine line `nightly_outcome` reads.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from app.ai_usage import ecb


class Command(BaseCommand):
    help = "Store new ECB USD reference rates (insert-only; never rewrites a stored rate)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--outcome-json",
            action="store_true",
            help="end with one OUTCOME-JSON line for the nightly cycle",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        result = ecb.retrieve()
        line = f"{result.status}: {result.reason}"
        if result.status in ecb.NO_WRITE | {ecb.CONFLICT}:
            line = self.style.WARNING(line)
        self.stdout.write(line)
        if options["outcome_json"]:
            self.stdout.write(result.outcome_line())
        if result.status in (ecb.UNAVAILABLE, ecb.MALFORMED):
            raise SystemExit(1)
