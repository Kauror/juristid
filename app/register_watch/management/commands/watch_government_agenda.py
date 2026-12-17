"""Read the Government's commented session agenda for «Valitsuse info» (ADR 0219).

    manage.py watch_government_agenda [--weeks N] [--no-ai] [--dry-run] [--outcome-json]

Run every night by the nightly cycle (ADR 0229), in the agenda lane from 01:00 Tallinn
time; there is no daytime reading. A week whose agenda is already stored reads nothing, so the other
nights of that week cost one query. A person may run it by hand to recover a week
(an authorised manual run). ``--weeks 4`` also reads the three weeks before (once,
at release). ``--dry-run`` does the whole run and rolls it back. ``--outcome-json``
ends the output with one machine line, ``OUTCOME-JSON {...}`` (counts only), which
the nightly cycle reads instead of the human summary (`app.core.nightly_outcome`).

Exit 0 when the run finished, even if valitsus.ee could not be read (the errors are
printed); exit 1 when reading is off.
"""

from __future__ import annotations

import json
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from app.register_watch import agenda, agenda_auto


class _RollBack(Exception):
    pass


class Command(BaseCommand):
    help = "Loeb valitsuse istungi kommenteeritud päevakorra ja hindab selle punkte."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--weeks", type=int, default=1)
        parser.add_argument("--no-ai", action="store_true")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--outcome-json", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        if not agenda.enabled():
            raise CommandError("reading is off (JURISTID_REGISTER_WATCH_FETCH)")
        weeks = max(1, min(int(options["weeks"]), 12))
        if not options["dry_run"]:
            outcome = agenda.run(weeks=weeks, use_ai=not options["no_ai"])
            self._report("DONE", outcome)
            if not options["no_ai"] and agenda_auto.enabled() and agenda_auto.due():
                # Tuesday and Thursday night (owner, 17.12.2026): the sure ones onto
                # their Teemad. Its own line; the machine line is unchanged.
                auto = agenda_auto.run()
                self.stdout.write(
                    f"AUTO asked={auto.asked} added={auto.added} dated={auto.dated} "
                    f"below={auto.below} ai_calls={auto.usage.calls} "
                    f"failures={len(auto.failures)}"
                )
            if options["outcome_json"]:
                self._machine_line(outcome)
            return
        try:
            with transaction.atomic():
                self._report("DRY-RUN", agenda.run(weeks=weeks, use_ai=False))
                raise _RollBack
        except _RollBack:
            return

    def _machine_line(self, outcome: Any) -> None:
        from app.register_watch.sources import valitsus

        counts: dict[str, Any] = {
            "stored": len(outcome.stored),
            "judged": outcome.judged,
            "errors": len(outcome.errors),
            "ai_calls": outcome.usage.calls,
            "ai_failures": outcome.usage.failures,
            # r95: a page not yet published is waiting, not an error; the rest say why.
            "not_published": outcome.count(valitsus.NOT_PUBLISHED),
            "inaccessible": outcome.count(valitsus.INACCESSIBLE),
            "unconfirmed": outcome.count(valitsus.UNCONFIRMED),
            "missing": int(outcome.missing),
            # r95: the Government changed a stored agenda; the site's listings unread.
            "revised": len(outcome.revised),
            "discovery_failed": int(outcome.discovery_failed),
            # SEC-010: the step's deadline stopped the run (also counted in errors).
            "out_of_time": int(outcome.out_of_time),
            # The session day and HTTP status of the newest week without an agenda.
            "note": outcome.note(),
        }
        self.stdout.write("OUTCOME-JSON " + json.dumps(counts, sort_keys=True))

    def _report(self, mode: str, outcome: Any) -> None:
        stored = (
            ", ".join(f"{a.session_date} ({a.items.count()} punkti)" for a in outcome.stored) or "-"
        )
        u = outcome.usage
        self.stdout.write(
            f"{mode} stored={stored} judged={outcome.judged} errors={len(outcome.errors)} "
            f"ai_model={u.model or '-'} ai_calls={u.calls} ai_failures={u.failures} "
            f"ai_tokens={u.input_tokens}/{u.output_tokens} "
            f"letters_left_out={u.letters_left_out} topics_left_out={u.topics_left_out}"
        )
        for error in outcome.errors[:10]:
            self.stdout.write(f"  ERROR {error}")
        for revision in outcome.revised:
            self.stdout.write(
                f"  REVISED {revision.agenda.session_date} +{revision.added} "
                f"~{revision.changed} -{revision.removed}"
            )
        for check in outcome.checks:
            if check.state in ("STORED", "ALREADY_STORED", "REVISED"):
                continue
            day = check.session_date or check.week
            status = f" HTTP {check.http_status}" if check.http_status else ""
            missing = " MISSING (the week's last nightly reading)" if check.missing else ""
            self.stdout.write(f"  WEEK {check.week} {check.state} {day}{status}{missing}")
        if u.failures:
            self.stdout.write(f"  AI {u.last_failure}")
