"""Read the questionnaires' response counts from LimeSurvey (docs/adr/0246).

    manage.py fetch_survey_stats [--dry-run] [--pause 1.0] [--outcome-json]

For every live `Kaasamine` whose `Küsimustiku link` is a koda LimeSurvey address,
asks LimeSurvey how many responses the survey has and keeps the answer beside the
round. Does nothing, and says so, while the host secrets
`JURISTID_LIMESURVEY_USER` / `JURISTID_LIMESURVEY_PASSWORD` are unset.
``--dry-run`` lists the surveys it would ask about and asks nothing.
``--outcome-json`` ends with one machine line the nightly cycle reads (ADR 0246 amendment).

After the counts, the same run lets AI helper 4 (survey matching, docs/adr/0255 §3.4)
look for surveys no Kaasamine names yet, when its switch is on in Haldus. The
LimeSurvey login lives only in the nightly jobs' environment (`register-watch.env`),
never in the web application's, so this is where helper 4 can read LimeSurvey. Its
outcome is its own line; it never changes this step's verdict.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from django.core.management.base import BaseCommand
from django.utils import timezone

from app.matters import limesurvey
from app.matters.models import EngagementSurveyStat, MatterEngagement

logger = logging.getLogger(__name__)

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
            # Newest first: past the limit it is the oldest rounds that wait.
            .order_by("-pk")
        )
        for engagement in rows:
            ref = limesurvey.survey_ref(engagement.alchemer_url)
            if ref is not None:
                wanted.setdefault(ref, []).append(engagement)
        refs = list(wanted)[:MAX_SURVEYS]
        if len(wanted) > len(refs):
            logger.warning("survey-stats: %d questionnaires not read", len(wanted) - len(refs))
        if options["dry_run"]:
            for host, survey_id in refs:
                self.stdout.write(
                    f"{host} {survey_id} ({len(wanted[(host, survey_id)])} kaasamist)"
                )
            self.stdout.write(f"Kuivjooks: {len(refs)} küsimustikku, midagi ei küsitud.")
            return
        if not refs:
            self.stdout.write("Küsimustikke ei ole: midagi ei küsitud.")
            self._match_surveys()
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
        self._match_surveys()
        self._outcome(options, status, read, failed)

    def _match_surveys(self) -> None:
        """AI helper 4 with the host's LimeSurvey login (docs/adr/0255 §3.4): only while
        its switch is on, at most its own partii; a failure is logged, never this step's."""
        from app.ai_helpers import runner
        from app.ai_helpers.enums import Helper

        try:
            result = runner.run_one(Helper.SURVEY_MATCH)
        except Exception:  # the helper's failure is never this step's (ADR 0255 amendment)
            logger.exception("survey-stats: AI helper 4 failed")
            self.stdout.write("Küsimustike sidumine: ebaõnnestus (vt logi)")
            return
        notes = f" ({'; '.join(result.notes)})" if result.notes else ""
        self.stdout.write(
            f"Küsimustike sidumine: {result.state}; vaadatud {result.considered}, "
            f"ettepanekuid {result.kept}, ebaõnnestus {result.failed}{notes}"
        )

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
            fields = ["survey_id", "error", "updated_at"]
            if stat.survey_id != survey_id:
                # The counts were the previous questionnaire's.
                stat.completed = stat.incomplete = stat.read_at = None
                fields += ["completed", "incomplete", "read_at"]
            stat.survey_id = survey_id
            stat.error = error[:200]
            if counts is not None:
                stat.completed, stat.incomplete = counts.completed, counts.incomplete
                stat.read_at = timezone.now()
                fields += ["completed", "incomplete", "read_at"]
            stat.save(update_fields=fields)
