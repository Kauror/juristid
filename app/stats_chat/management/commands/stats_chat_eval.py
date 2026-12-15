"""`manage.py stats_chat_eval`: the 30-question test set against the live model (ADR 0260 §6).

Without ``--send`` nothing reaches the model: the command lists the cases and each
reference call's numbers on this database, so the set can be checked for free. With
``--send`` each question goes to the model as the person named by ``--as`` (their
visibility, the department head's for the head-only cases), under the module's own key,
price and monthly cap, which are checked before every question. The questions do not
need the module switched on and are not stored as anybody's history; each request is in
the AI usage ledger under the service ``stats_chat`` with the run reference
``eval-<time>-<case>``.

The report (``--report``, JSON) holds the questions, the verdicts and the numbers, never
the model's text. Exit status 1 when the full set does not pass (at least 27 of 30
correct and no invented number).
"""

from __future__ import annotations

import json
import pathlib
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from app.stats_chat import access, evaluation, limits, loop


def _person(text: str) -> Any:
    from django.db.models import Q

    from app.accounts.models import User

    found = list(
        User.objects.filter(is_active=True).filter(
            Q(email__iexact=text) | Q(display_name__iexact=text)
        )[:2]
    )
    if len(found) != 1:
        raise CommandError("--as must name exactly one active person (e-mail or display name).")
    return found[0]


class Command(BaseCommand):
    help = "Score «Küsi andmetelt» on its 30-question test set (sends nothing without --send)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--as", dest="person", required=True)
        parser.add_argument("--only", default="", help="Case numbers, e.g. 1,5,28")
        parser.add_argument("--send", action="store_true", help="Ask the live model.")
        parser.add_argument("--report", default="", help="Write the JSON report here.")

    def handle(self, *args: Any, **options: Any) -> None:
        person = _person(options["person"])
        try:
            only = {int(n) for n in str(options["only"] or "").split(",") if n.strip()}
        except ValueError as error:
            raise CommandError("--only takes case numbers separated by commas.") from error
        today = timezone.localdate()

        if not options["send"]:
            self._list(person, today, only)
            return

        chat_settings = access.current_settings()
        stamp = timezone.now().strftime("%Y%m%dT%H%M%S")

        def before_each(case: evaluation.Case) -> str:
            return limits.money_refusal(chat_settings)

        def ask(case: evaluation.Case) -> Any:
            self.stdout.write(f"  {case.number:>2}. {case.question}")
            return loop.ask(person, case.question, run_ref=f"eval-{stamp}-{case.number}")

        report = evaluation.run_set(person, today, ask, only=only, before_each=before_each)
        for scored in report.scored:
            mark = "✓" if scored.correct else "✗"
            extra = f" puudu {', '.join(scored.missing)}" if scored.missing else ""
            invented = f" väljamõeldud {', '.join(scored.invented)}" if scored.invented else ""
            self.stdout.write(f"{mark} {scored.case.number:>2} {scored.why}{extra}{invented}")
        self.stdout.write(
            f"Õigeid {report.correct}/{len(report.scored)}, "
            f"väljamõeldud arve {report.invented}; "
            f"{'LÄBITUD' if report.passed else 'EI LÄBINUD'} "
            f"(vaja ≥{evaluation.PASS_CORRECT}/30 ja 0 väljamõeldud arvu)."
        )
        if options["report"]:
            pathlib.Path(options["report"]).write_text(
                json.dumps(report.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
            )
        if not only and not report.passed:
            raise SystemExit(1)

    def _list(self, person: Any, today: Any, only: set[int]) -> None:
        self.stdout.write(
            "Ei saadeta midagi (lisa --send). Juhtumid ja viitearvud selles andmebaasis:"
        )
        for case in evaluation.cases(today):
            if only and case.number not in only:
                continue
            line = f"{case.number:>2} [{case.kind}] {case.question}"
            if case.reference is not None:
                answered, numbers = evaluation.reference_numbers(person, case.reference)
                shown = (
                    ", ".join(str(n) for n in numbers) if answered else "viide keelatud → «ei saa»"
                )
                line += f"\n     {case.reference.tool}: {shown or '(arve pole)'}"
            self.stdout.write(line)
