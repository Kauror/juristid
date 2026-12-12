"""Ask the model whether the waiting updates are needed (docs/adr/0256, amendment 12.12.2026).

    docker exec --env-file …/register-watch.env juristid-main-web \
        python manage.py assess_software_updates [--force]

Does nothing while the switch in Haldus → Tarkvara versioonid is off, and nothing when the newest
reading has been assessed already and no new assessment was asked for. `--force` assesses the newest
reading anyway (an operator's run; the switch must still be on). The last line is the one the host
monitor forwards: «ASSESSMENT: <state>: <line>».
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from app.software_updates import assess


class Command(BaseCommand):
    help = "Assess the waiting software updates with the model, if switched on and due."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--force", action="store_true", help="assess even if not due")

    def handle(self, *args: Any, **options: Any) -> None:
        outcome = assess.run(force=options["force"])
        line = f"ASSESSMENT: {outcome.state}: {outcome.line}"
        self.stdout.write(self.style.WARNING(line) if outcome.state == "failed" else line)
