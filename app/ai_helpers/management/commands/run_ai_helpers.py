"""`manage.py run_ai_helpers`: run every AI helper that is switched on (docs/adr/0255 §6).

``--helper`` runs one; ``--limit`` takes at most that many items (never more than
the switch's partii); ``--dry-run`` counts what would be sent and sends nothing;
``--outcome-json`` ends with one machine line of counts, never row content;
``--nightly`` is the nightly cycle's `ai-helpers` step (ADR 0255 amendment 15.12.2026):
the helpers that run there only, under the night's spending limit (`spend.Gate`).
"""

from __future__ import annotations

import contextlib
import json
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from app.ai_helpers import background, runner
from app.ai_helpers.enums import Helper

OUTCOME_PREFIX = "OUTCOME-JSON "


class Command(BaseCommand):
    help = "Run the AI helpers that are switched on in Haldus → AI abilised."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--helper", choices=Helper.values)
        parser.add_argument("--limit", type=int)
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--outcome-json", action="store_true")
        parser.add_argument("--nightly", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        if options.get("limit") is not None and options["limit"] < 1:
            raise CommandError("--limit must be at least 1")
        nightly = options.get("nightly", False)
        alone = background.night(self.stdout.write) if nightly else contextlib.nullcontext()
        with alone:
            results = runner.run(
                options.get("helper"),
                limit=options.get("limit"),
                dry_run=options["dry_run"],
                nightly=nightly,
            )
        for result in results:
            self.stdout.write(
                f"{result.helper}: {result.state}; vaadatud {result.considered}, "
                f"saadetud {result.sent}, ettepanekuid {result.kept}, "
                f"tagasi lükatud {result.rejected}, ebaõnnestus {result.failed}"
            )
            for note in result.notes:
                self.stdout.write(f"  {note}")
        if options["outcome_json"]:
            payload = {
                "dry_run": options["dry_run"],
                "helpers": [r.as_dict() for r in results],
                "failed": [r.helper for r in results if r.state == runner.FAILED],
                "stopped": [r.helper for r in results if r.stopped],
                "out_of_time": {r.helper: r.waiting for r in results if r.out_of_time},
            }
            self.stdout.write(OUTCOME_PREFIX + json.dumps(payload, sort_keys=True))
        if any(r.state == runner.FAILED for r in results):
            raise SystemExit(1)
