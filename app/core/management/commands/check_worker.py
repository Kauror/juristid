"""Do the three helpers of the `worker` container do their work? (docs/adr/0284)

    python manage.py check_worker
    python manage.py check_worker intake-sweeper

The healthcheck of the `worker` service. Each helper is asked its own question,
the one that was its container's healthcheck, and all of them are asked even when
the first is red: the answer names every helper that is not well. A helper its
parent cannot keep up is red whatever its question says.
"""

from __future__ import annotations

from typing import Any

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from app.core import worker_processes


class Command(BaseCommand):
    help = "Exit non-zero if a helper of the worker container is not doing its work."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "helper",
            nargs="*",
            help=f"Only these ({', '.join(worker_processes.HELPERS)}). All of them by default.",
        )
        parser.add_argument(
            "--quiet",
            action="store_true",
            help="Say nothing on success. The healthcheck does not read stdout.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        names = options["helper"] or list(worker_processes.HELPERS)
        unknown = [name for name in names if name not in worker_processes.HELPERS]
        if unknown:
            raise CommandError(f"Unknown helper: {', '.join(unknown)}.")

        red = [name for name in names if not self._well(name)]
        if red:
            raise CommandError(f"Not well: {', '.join(red)}.")
        if not options["quiet"]:
            self.stdout.write(self.style.SUCCESS(f"Well: {', '.join(names)}."))

    def _well(self, name: str) -> bool:
        problem = worker_processes.failing(name)
        if problem:
            self.stderr.write(f"{name}: {problem}")
        question, *arguments = worker_processes.HELPERS[name].check
        try:
            call_command(question, *arguments, stdout=self.stdout, stderr=self.stderr)
        except SystemExit as stopped:
            return not problem and not stopped.code
        except Exception as error:
            # Any failure to answer is this helper's; the others are still asked.
            self.stderr.write(f"{name}: {type(error).__name__}: {error}")
            return False
        return not problem
