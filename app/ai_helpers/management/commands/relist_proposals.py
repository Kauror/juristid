"""`manage.py relist_proposals`: list koda's proposals again under the current request.

Owner, 20.12.2026: the first listing of 2026 counted an ask twice when the opinion's summary
restated it. This forgets the listing of every opinion sent since ``--since`` that no
person has touched (`proposal_listing.relist_candidates`), so the nightly helper lists it
again and finds its places again; nothing a person marked, chose, changed or set aside
moves. Without ``--apply`` it only counts. Prints counts only.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

from django.core.management.base import BaseCommand

from app.ai_helpers import proposal_listing


class Command(BaseCommand):
    help = "Forget the proposal listing of untouched opinions so the nightly lists them again."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--since", type=dt.date.fromisoformat, default=dt.date(2026, 1, 1))
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        found = proposal_listing.relist_candidates(options["since"])
        out: dict[str, Any] = {"since": options["since"].isoformat(), "candidates": len(found)}
        if options["apply"]:
            out["done"] = proposal_listing.relist(found)
        self.stdout.write(json.dumps(out, sort_keys=True))
