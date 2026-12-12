"""Read the questionnaires' response counts from LimeSurvey (docs/adr/0246).

    manage.py fetch_survey_stats [--dry-run] [--pause 1.0] [--outcome-json]

For every live `Kaasamine` whose `Küsimustiku link` is a koda LimeSurvey address,
asks LimeSurvey how many responses the survey has and keeps the answer beside the
round. Does nothing, and says so, while the host secrets
`JURISTID_LIMESURVEY_USER` / `JURISTID_LIMESURVEY_PASSWORD` are unset.
``--dry-run`` lists the surveys it would ask about and asks nothing.
``--outcome-json`` ends with one machine line the nightly cycle reads (ADR 0246 amendment).
"""

from __future__ import annotations

import json
import time
from typing import Any

from django.core.management.base import BaseCommand
from django.utils import timezone

from app.matters import limesurvey
from app.matters.models import EngagementSurveyStat, MatterEngagement

MAX_SURVEYS = 200


class Command(BaseCommand):
    help = "Loeb küsimustike vastuste arvud LimeSurve'ist."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--pause", type=float, default=1.0, help="seconds between surveys")
        parser.add_argument("--outcome-json", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        if not limesurvey.configured():
            self.stdout.write("LimeSurvey ei ole seadistatud: midagi ei küsita.")
            self._outcome(options, "OFF", 0, 0)
            return
        wanted: dict[tuple[str, int], list[MatterEngagement]] = {}
        rows = (
            MatterEngagement.objects.live()
            .filter(matter__deleted_at__isnull=True)
            .exclude(alchemer_url="")
            .order_by("pk")
        )
        for engagement in rows:
            ref = limesurvey.survey_ref(engagement.alchemer_url)
            if ref is not None:
                wanted.setdefault(ref, []).append(engagement)
        refs = list(wanted)[:MAX_SURVEYS]
        if options["dry_run"]:
            for host, survey_id in refs:
                self.stdout.write(
                    f"{host} {survey_id} ({len(wanted[(host, survey_id)])} kaasamist)"
                )
            self.stdout.write(f"Kuivjooks: {len(refs)} küsimustikku, midagi ei küsitud.")
            return
        if not refs:
            self.stdout.write("Küsimustikke ei ole: midagi ei küsitud.")
            self._outcome(options, "NONE", 0, 0)
            return
        read = failed = inactive = 0
        for number, (host, survey_id) in enumerate(refs):
            if number:
                time.sleep(max(options["pause"], 0))
            try:
                counts = limesurvey.fetch(host, survey_id)
            except limesurvey.SurveyNotActive as error:
                # Asked and answered: the survey is not open. Not a failed read; the
                # last good count (if any) stays and the stat says why it is old.
                read += 1
                inactive += 1
                self._store(wanted[(host, survey_id)], survey_id, None, str(error))
                continue
            except limesurvey.SurveyError as error:
                failed += 1
                self._store(wanted[(host, survey_id)], survey_id, None, str(error))
                continue
            read += 1
            self._store(wanted[(host, survey_id)], survey_id, counts, "")
        self.stdout.write(
            f"Loetud {read} (neist mitteaktiivseid {inactive}), ebaõnnestus {failed}."
        )
        status = "OK" if not failed else ("FAILED" if not read else "PARTIAL")
        self._outcome(options, status, read, failed)

    def _outcome(self, options: dict[str, Any], status: str, read: int, failed: int) -> None:
        """The machine line the cycle's outcome reader takes (like fetch_ecb_rates)."""
        if options.get("outcome_json"):
            line = {"status": status, "read": read, "failed": failed}
            self.stdout.write("OUTCOME-JSON " + json.dumps(line))

    @staticmethod
    def _store(
        engagements: list[MatterEngagement],
        survey_id: int,
        counts: limesurvey.Counts | None,
        error: str,
    ) -> None:
        for engagement in engagements:
            stat, _ = EngagementSurveyStat.objects.get_or_create(
                engagement=engagement, defaults={"survey_id": survey_id}
            )
            stat.survey_id = survey_id
            stat.error = error[:200]
            fields = ["survey_id", "error", "updated_at"]
            if counts is not None:
                stat.completed, stat.incomplete = counts.completed, counts.incomplete
                stat.read_at = timezone.now()
                fields += ["completed", "incomplete", "read_at"]
            stat.save(update_fields=fields)
