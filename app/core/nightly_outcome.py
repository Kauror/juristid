"""What each step of the nightly cycle actually did, from its own records (ADR 0229 §4).

An exit code of 0 is not success: the Lovable script exits 0 when it was paused,
not due or locked out, and the register commands exit 0 with registers they could
not read. So the cycle asks this module, once per step, after the step ended
(`manage.py nightly_outcome`), and records the answer, never a log line.

The sources are the steps' own ledgers:

* ``lovable`` — `LovableSyncRun` (trigger SCHEDULED, started since the cycle began):
  its status, error and aggregate counts; with no run, the control row (OFF or cut
  over is deliberate) and the night's run key (already ran tonight is deliberate);
* ``register-watch`` — `WatchRun` (`finished_at`, the ``katkes`` error, errors,
  targets checked, new findings, model failures);
* ``register-sweep`` — `SweepRun` (the same, with sources read and new candidates);
* ``government-agenda`` — it keeps no run ledger, so `watch_government_agenda
  --outcome-json` ends with one machine line of counts, handed over here
  (``reported``);
* ``riigikogu`` — `StageRun` (docs/adr/0224 §5), one row per stage of the cycle
  that began since the step started; the ANALYSIS stage is off under its own
  authorisation (docs/adr/0227) and never decides the outcome;
* ``ecb-fx`` — the ECB USD reference rate (`app.ai_usage.ecb`, ADR 0236 amendment
  30.11.2026): no run ledger either; `fetch_ecb_rates --outcome-json` ends with one
  machine line (``reported``). Source unavailable or answer refused = FAILED (nothing
  stored); a stored rate that differs from the ECB's = PARTIAL (refused, never
  rewritten); no new publication (weekend, holiday) = SUCCEEDED_NO_NEW;
* ``maintenance`` — the MCP call log's 90-day retention and expired sessions (audit A-05,
  `manage.py nightly_maintenance --outcome-json`): no run ledger; its machine line. A part that
  failed, a non-zero exit or no line at all = FAILED; koda.ee unread = FAILED on the third
  night in a row; nothing past its time = SUCCEEDED_NO_NEW;
* ``documents`` — the files added since the last night read into search (`manage.py
  nightly_read_documents --outcome-json`): no run ledger; its machine line. The file reader
  unavailable, an error, a non-zero exit or no line = FAILED; nothing waiting =
  SUCCEEDED_NO_NEW; an unreadable file is counted, never the step's failure.

Outcomes: SUCCEEDED, SUCCEEDED_NO_NEW, PARTIAL (ran, with source errors, model
failures or held writes), SKIPPED_DELIBERATE (off, paused or already done by
design), SKIPPED_UNEXPECTED (no record and no reason: a lock, a missing run),
FAILED, INTERRUPTED (a record that never finished). Counts only, never a title.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from typing import Any

SUCCEEDED = "SUCCEEDED"
SUCCEEDED_NO_NEW = "SUCCEEDED_NO_NEW"
PARTIAL = "PARTIAL"
SKIPPED_DELIBERATE = "SKIPPED_DELIBERATE"
SKIPPED_UNEXPECTED = "SKIPPED_UNEXPECTED"
FAILED = "FAILED"
INTERRUPTED = "INTERRUPTED"
OUTCOMES = (
    SUCCEEDED,
    SUCCEEDED_NO_NEW,
    PARTIAL,
    SKIPPED_DELIBERATE,
    SKIPPED_UNEXPECTED,
    FAILED,
    INTERRUPTED,
)
#: The outcomes the host's daily monitor reports (the others are a good night).
PROBLEMS = frozenset({PARTIAL, SKIPPED_UNEXPECTED, FAILED, INTERRUPTED})
STEPS = (
    "lovable",
    "register-watch",
    "riigikogu",
    "register-sweep",
    "government-agenda",
    "ecb-fx",
    "maintenance",
    "documents",
    "survey-stats",
    "ai-helpers",
)
#: Steps a host-script kit installs after the release that added them (ADR 0236 amendment):
#: a night before the step's first record does not count it as missing.
NEW_STEPS = frozenset({"ecb-fx", "maintenance", "documents", "survey-stats", "ai-helpers"})
#: How long that exemption may last for a step whose absence would go unnoticed (review of
#: audit A-05): from the day after this date a missing record counts as missing even if the
#: step has never run, so a release whose host script was never installed shows up as a
#: missing step on «Ööde ajalugu» and in the daily monitor instead of staying quiet.
NEW_STEP_GRACE_UNTIL: dict[str, dt.date] = {
    "maintenance": dt.date(2026, 12, 31),
    "documents": dt.date(2027, 1, 15),
    "survey-stats": dt.date(2027, 1, 31),
    "ai-helpers": dt.date(2027, 1, 31),
}
#: An unfinished run older than this was stopped from outside (as `WatchRun.aborted`).
ABANDONED_AFTER = dt.timedelta(hours=3)
#: The machine line's prefix, for the host script.
PREFIX = "NIGHTLY-OUTCOME "

#: The supervisor's exit codes (`app.core.nightly_bounded`, ADR 0231): the step was
#: stopped at its execution budget; its previous run was still alive, so it was not
#: started; its process group could not be verified gone.
RC_TIMEOUT = 124
RC_BUSY = 75
RC_STUCK = 70


def topics_left_out(reason: str) -> bool:
    """A step that succeeded and left Lovable topics out that nobody has decided on
    (or could not list them): never shown as a clean step (docs/adr/0213 §18)."""
    return "left out: " in reason and "left out: 0 undecided" not in reason


@dataclass(frozen=True)
class StepOutcome:
    step: str
    outcome: str
    reason: str = ""
    counts: dict[str, int] = field(default_factory=dict)

    def line(self) -> str:
        return PREFIX + json.dumps(
            {
                "step": self.step,
                "outcome": self.outcome,
                "reason": self.reason,
                "counts": self.counts,
            },
            sort_keys=True,
            # The host's script takes the reason out of this line as it stands.
            ensure_ascii=False,
        )


def classify(
    step: str,
    *,
    since: dt.datetime,
    rc: int,
    reported: dict[str, Any] | None = None,
    manual: bool = False,
) -> StepOutcome:
    """``manual``: the cycle was a person's recovery run (`--manual`), whose Lovable
    synchronisation is recorded with trigger MANUAL, not SCHEDULED.

    The supervisor's own exit codes (ADR 0231) decide before the step's record:
    a step stopped at its budget is FAILED (TIMEOUT) even when its record looks
    tidy — it did not finish its night — and a step not started because its
    previous run was still alive is SKIPPED_UNEXPECTED (BUSY). The record's counts
    are kept beside the verdict."""
    if step == "lovable":
        return _lovable(since, rc, manual=manual)
    if step == "register-watch":
        found = _watch(since, rc)
    elif step == "register-sweep":
        found = _sweep(since, rc)
    elif step == "government-agenda":
        found = _agenda(rc, reported)
    elif step == "riigikogu":
        found = _riigikogu(since, rc)
    elif step == "ecb-fx":
        found = _ecb_fx(rc, reported)
    elif step == "maintenance":
        found = _maintenance(since, rc, reported)
    elif step == "documents":
        found = _documents(rc, reported)
    elif step == "survey-stats":
        found = _survey_stats(rc, reported)
    elif step == "ai-helpers":
        found = _ai_helpers(since, rc, reported)
    else:
        raise ValueError(f"unknown step: {step}")
    return _supervised(found, rc)


def _supervised(found: StepOutcome, rc: int) -> StepOutcome:
    """The step's outcome, overridden by what the supervisor's exit code says."""
    if found.outcome == SKIPPED_DELIBERATE:
        return found
    if rc == RC_TIMEOUT:
        return StepOutcome(
            found.step,
            FAILED,
            "TIMEOUT: stopped at its execution budget; the rest is read next night",
            found.counts,
        )
    if rc == RC_BUSY:
        return StepOutcome(
            found.step,
            SKIPPED_UNEXPECTED,
            "BUSY: its previous run was still running in the container; not started",
            found.counts,
        )
    if rc == RC_STUCK:
        return StepOutcome(
            found.step,
            INTERRUPTED,
            "STUCK: its processes could not be verified gone after the budget",
            found.counts,
        )
    return found


def _lovable(since: dt.datetime, rc: int, *, manual: bool = False) -> StepOutcome:
    from django.utils import timezone

    from app.core import outbound
    from app.legacy_import import lovable_left_out, lovable_sync
    from app.legacy_import.lovable_sync_models import (
        LovableSyncRun,
        SyncMode,
        SyncRunStatus,
        SyncTrigger,
    )

    step = "lovable"
    # A recovery (`juristid-nightly-cycle.sh --manual`) runs the sync script with
    # --manual: its record is MANUAL and has no night key, so «already ran tonight»
    # does not apply to it. The newest such run since the cycle began is the
    # recovery's own; the runner's flock keeps an on-demand run from overlapping it.
    trigger = SyncTrigger.MANUAL if manual else SyncTrigger.SCHEDULED
    run = (
        LovableSyncRun.objects.filter(trigger=trigger, started_at__gte=since)
        .order_by("-started_at")
        .first()
    )
    if run is None:
        if outbound.is_closed():
            # The host's script ends at once there, without a record (docs/adr/0271 §8).
            return StepOutcome(step, SKIPPED_DELIBERATE, "not the live instance")
        ctl = lovable_sync.control()
        if ctl.cut_over:
            return StepOutcome(step, SKIPPED_DELIBERATE, "cut over: the nightly sync has ended")
        if ctl.mode == SyncMode.OFF:
            return StepOutcome(step, SKIPPED_DELIBERATE, "the sync is off (control mode OFF)")
        key = lovable_sync.run_key_for(SyncTrigger.SCHEDULED, timezone.now())
        if not manual and LovableSyncRun.objects.filter(run_key=key).exists():
            return StepOutcome(step, SKIPPED_DELIBERATE, f"already ran for {key}")
        if rc != 0:
            return StepOutcome(step, FAILED, f"exit {rc} with no run record")
        return StepOutcome(
            step, SKIPPED_UNEXPECTED, "no run record: the script skipped (a lock or not due)"
        )
    counts = run.counts or {}
    kept = {
        k: int(counts.get(k) or 0)
        for k in (
            "checked",
            "updated",
            "failed",
            "verify_failed",
            "new_topics_created",
            "new_topics_failed",
            "retired",
            "search_refresh_pending",
            # INTA-11/OPS-15: the night's use of its two Teemad breakers, kept beside the
            # verdict so the history shows the headroom (reporting only).
            "changed_source",
            "breaker_limit",
            "changed_handovers",
            "handover_limit",
        )
    }
    for key in ("left_out_undecided", "left_out_new"):
        if isinstance(counts.get(key), int):
            kept[key] = counts[key]
    # Topics nobody has decided on (docs/adr/0213 §18): said beside every verdict and
    # never one by itself. The monitor does not count such a night as clean.
    left = lovable_left_out.night_text(counts)

    def said(text: str) -> str:
        # `remember` keeps 200 characters: a long error is cut before this is.
        return "; ".join(part for part in (text[:150] if left else text, left) if part)

    if run.status == SyncRunStatus.RUNNING:
        return StepOutcome(step, INTERRUPTED, "the run never finished", kept)
    if run.status == SyncRunStatus.FAILED or rc != 0:
        return StepOutcome(step, FAILED, said(run.error or f"exit {rc}"), kept)
    if run.status == SyncRunStatus.REVIEW_ONLY:
        return StepOutcome(
            step, PARTIAL, said(run.error or "held for review: nothing written"), kept
        )
    if kept["failed"] or kept["verify_failed"] or kept["new_topics_failed"]:
        return StepOutcome(step, PARTIAL, said("some Teemad failed or did not verify"), kept)
    if kept["search_refresh_pending"]:
        return StepOutcome(step, PARTIAL, said("search rows left to refresh"), kept)
    side = _lovable_side_steps(since)
    if side:
        # OPS-09: the same night's retention (prune) or wider observation failed. The
        # sync script logs it and keeps the pilot's exit status; the step is PARTIAL.
        return StepOutcome(step, PARTIAL, said(side), kept)
    # INTA-11: said, never a problem by itself
    near = said(lovable_sync.near_limit_text(counts))
    if not (kept["updated"] or kept["new_topics_created"] or kept["retired"]):
        return StepOutcome(step, SUCCEEDED_NO_NEW, near, kept)
    return StepOutcome(step, SUCCEEDED, near, kept)


def _lovable_side_steps(since: dt.datetime) -> str:
    """Why the Lovable step's own side steps failed this night, or ``""``.

    The sync script runs `lovable_sync prune-observations` before the pilot run and
    `lovable_sync observe` after it, and logs their failure as a WARN only (OPS-09). Both
    keep a ledger row (`LovableRetentionRun`, `LovableObservationRun`); a row started
    since the step began that FAILED — or an observation still RUNNING when the step has
    ended (its process is gone: `ensure_gone`) — is the failure. A side step switched
    off, refused or already done leaves no new row and is not a failure. A side step
    killed before it wrote its row leaves no evidence here; the sync log's WARN and the
    `lovable_observation` health row still show it."""
    from app.legacy_import.lovable_observation_models import (
        LovableObservationRun,
        LovableRetentionRun,
        ObservationRunStatus,
        RetentionRunStatus,
    )

    problems = []
    retention = LovableRetentionRun.objects.filter(started_at__gte=since)
    if retention.filter(status=RetentionRunStatus.FAILED).exists():
        problems.append("retention failed")
    observation = LovableObservationRun.objects.filter(started_at__gte=since)
    if observation.filter(status=ObservationRunStatus.FAILED).exists():
        problems.append("observation failed")
    elif observation.filter(status=ObservationRunStatus.RUNNING).exists():
        problems.append("observation never finished")
    return "; ".join(problems)


#: A step's record keeps this much of a reason (`remember`).
REASON_LENGTH = 200


def _what_failed(errors: list[Any], ai_failures: int) -> str:
    """Which registers were not read, how many searches of each, and whether the model failed.

    Register names and counts only: a line's «allikas» goes on with the Teema's own
    search words («…dokumendiregister: 973 SE»), which stay in the run's log.
    """
    from collections import Counter

    from app.register_watch.models import WatchSource

    unread: Counter[str] = Counter()
    partly: Counter[str] = Counter()
    model = other = 0
    searches = False
    for error in errors:
        line = error if isinstance(error, dict) else {}
        name = str(line.get("allikas") or "")
        label = next((s.label for s in WatchSource if name.split(": ")[0] == s.label), "")
        if name == "Claude":
            model += 1
        elif label:
            searches = searches or name != label
            (partly if line.get("osaline") else unread)[label] += 1
        else:
            other += 1
    end = []
    # `ai_failures` counts the requests; the run's one «Claude» line stands for all of them.
    if model := max(model, ai_failures):
        end.append(f"AI ei vastanud: {model} {'päring' if model == 1 else 'päringut'}")
    if other:
        end.append(f"muid vigu: {other}")
    parts = []
    room = REASON_LENGTH - len("; ".join(end)) - 2
    for lead, registers in (("lugemata: ", unread), ("osaliselt loetud: ", partly)):
        if not registers:
            continue
        named = [
            f"{label} ({n} {'otsing' if n == 1 else 'otsingut'})" if searches else label
            for label, n in registers.most_common()
        ]
        # As many names as fit; the rest are counted.
        shown = len(named)
        text = lead + ", ".join(named)
        while len(text) > room and shown:
            shown -= 1
            rest = len(named) - shown
            text = lead + ", ".join([*named[:shown], f"veel {rest}" if shown else str(rest)])
        parts.append(text)
        room -= len(text) + 2
    return "; ".join([*parts, *end])


def _ledger(
    step: str,
    run: Any,
    rc: int,
    *,
    read: int,
    new: int,
    other_running: bool,
) -> StepOutcome:
    if run is None:
        if other_running:
            return StepOutcome(step, SKIPPED_UNEXPECTED, "another run held the lock")
        if rc != 0:
            return StepOutcome(step, FAILED, f"exit {rc} with no run record")
        return StepOutcome(step, SKIPPED_UNEXPECTED, "no run record")
    errors = list(run.errors or [])
    counts = {
        "read": read,
        "new": new,
        "errors": len(errors),
        "ai_failures": int(run.ai_failures or 0),
    }
    if any(isinstance(e, dict) and e.get("katkes") for e in errors):
        return StepOutcome(step, FAILED, "the run stopped before its end (katkes)", counts)
    if run.finished_at is None:
        return StepOutcome(step, INTERRUPTED, "the run never finished", counts)
    if rc != 0:
        return StepOutcome(step, FAILED, f"exit {rc}", counts)
    out_of_time = any(isinstance(e, dict) and e.get("ajapiir") for e in errors)
    if errors and read == 0:
        why = "read no source before its time limit" if out_of_time else "read no source"
        return StepOutcome(step, FAILED, why, counts)
    if out_of_time:
        # ADR 0231: what was read is kept; the rest is read next night.
        return StepOutcome(step, PARTIAL, "stopped at its time limit; the rest next night", counts)
    if errors or counts["ai_failures"]:
        return StepOutcome(step, PARTIAL, _what_failed(errors, counts["ai_failures"]), counts)
    if new == 0:
        return StepOutcome(step, SUCCEEDED_NO_NEW, "", counts)
    return StepOutcome(step, SUCCEEDED, "", counts)


def _watch(since: dt.datetime, rc: int) -> StepOutcome:
    from django.conf import settings

    from app.register_watch.models import WatchRun

    if not getattr(settings, "REGISTER_WATCH_FETCH", False):
        return StepOutcome("register-watch", SKIPPED_DELIBERATE, "reading is off")
    run = WatchRun.objects.filter(started_at__gte=since).order_by("-started_at").first()
    other = (
        run is None
        and WatchRun.objects.filter(
            started_at__lt=since, started_at__gte=since - ABANDONED_AFTER, finished_at__isnull=True
        )
        .exclude(errors__contains=[{"katkes": True}])
        .exists()
    )
    return _ledger(
        "register-watch",
        run,
        rc,
        read=int(run.targets_checked) if run else 0,
        new=int(run.findings_new) if run else 0,
        other_running=other,
    )


def _sweep(since: dt.datetime, rc: int) -> StepOutcome:
    from django.conf import settings

    from app.register_watch import candidates
    from app.register_watch.models import SweepRun

    if not candidates.enabled() or not getattr(settings, "REGISTER_WATCH_FETCH", False):
        return StepOutcome("register-sweep", SKIPPED_DELIBERATE, "the sweep is off")
    run = SweepRun.objects.filter(started_at__gte=since).order_by("-started_at").first()
    other = (
        run is None
        and SweepRun.objects.filter(
            started_at__lt=since, started_at__gte=since - ABANDONED_AFTER, finished_at__isnull=True
        )
        .exclude(errors__contains=[{"katkes": True}])
        .exists()
    )
    return _ledger(
        "register-sweep",
        run,
        rc,
        read=int(run.sources_read) if run else 0,
        new=int(run.candidates_new) if run else 0,
        other_running=other,
    )


#: A Riigikogu stage's counts that mean something new was recorded (app/riigikogu/*.Counts).
_RIIGIKOGU_NEW = ("new", "changed", "moved", "cancelled")


def _riigikogu(since: dt.datetime, rc: int) -> StepOutcome:
    """The Riigikogu cycle from its own stage records (integration of #723 and #726).

    `watch_riigikogu` exits 0 when the cycle ran even if a stage failed (the failure
    is in that stage's record), and 1 when another cycle holds its lock.
    """
    from app.riigikogu import cycle
    from app.riigikogu.enums import RunStatus, Stage
    from app.riigikogu.models import StageRun

    step = "riigikogu"
    if not cycle.enabled():
        return StepOutcome(step, SKIPPED_DELIBERATE, "the Riigikogu cycle is off")
    started = StageRun.objects.filter(started_at__gte=since).order_by("-started_at")
    latest = started.first()
    if latest is None:
        if rc == 1:
            return StepOutcome(step, SKIPPED_UNEXPECTED, "another Riigikogu cycle held the lock")
        if rc:
            return StepOutcome(step, FAILED, f"exit {rc} with no run record")
        return StepOutcome(step, SKIPPED_UNEXPECTED, "no run record")
    # One cycle, the one this step started (the newest since the step began; the
    # cycle's advisory lock keeps two from overlapping), judged on every stage a
    # nightly cycle runs (`cycle.ORDER`), not on whatever rows happen to exist.
    this_cycle = list(StageRun.objects.filter(cycle=latest.cycle))
    analysis = [run for run in this_cycle if run.stage == Stage.ANALYSIS]
    runs = [run for run in this_cycle if run.stage != Stage.ANALYSIS]
    expected = [stage for stage in cycle.ORDER if stage != Stage.ANALYSIS]
    missing = [stage for stage in expected if stage not in {run.stage for run in runs}]
    if not cycle.analysis_enabled() and any(run.status != RunStatus.DISABLED for run in analysis):
        return StepOutcome(step, FAILED, "document analysis ran while it is switched off")
    statuses = [run.status for run in runs]
    new = sum(
        int(value)
        for run in runs
        for key, value in (run.counts or {}).items()
        if isinstance(value, int) and any(word in key for word in _RIIGIKOGU_NEW)
    )
    counts = {
        "stages": len(runs),
        "missing": len(missing),
        "failed": statuses.count(RunStatus.FAILED),
        "partial": statuses.count(RunStatus.PARTIAL),
        "new": new,
        "requests": sum(int(run.requests or 0) for run in runs),
    }
    if RunStatus.RUNNING in statuses:
        return StepOutcome(step, INTERRUPTED, "a stage never finished", counts)
    if missing:
        return StepOutcome(step, INTERRUPTED, "stages not recorded: " + ", ".join(missing), counts)
    if all(status == RunStatus.FAILED for status in statuses):
        return StepOutcome(step, FAILED, "every stage failed", counts)
    if counts["failed"] or counts["partial"]:
        return StepOutcome(step, PARTIAL, "a stage failed or read its source in part", counts)
    if rc:
        return StepOutcome(step, FAILED, f"exit {rc}", counts)
    if not new:
        return StepOutcome(step, SUCCEEDED_NO_NEW, "", counts)
    return StepOutcome(step, SUCCEEDED, "", counts)


def _agenda(rc: int, reported: dict[str, Any] | None) -> StepOutcome:
    from app.register_watch import agenda

    step = "government-agenda"
    if not agenda.enabled():
        return StepOutcome(step, SKIPPED_DELIBERATE, "reading is off")
    if reported is None:
        if rc != 0:
            return StepOutcome(step, FAILED, f"exit {rc} with no outcome line")
        return StepOutcome(step, SKIPPED_UNEXPECTED, "no outcome line")
    keys = (
        "stored",
        "judged",
        "errors",
        "ai_failures",
        "not_published",
        "inaccessible",
        "unconfirmed",
        "missing",
        "revised",
        "discovery_failed",
        "out_of_time",
    )
    counts = {k: int(reported.get(k) or 0) for k in keys}
    # The session day and status of the week still waiting (r95): evidence, not a count.
    note = str(reported.get("note") or "")[:60]
    where = f" ({note})" if note else ""
    if rc != 0:
        return StepOutcome(step, FAILED, f"exit {rc}", counts)
    if counts["missing"]:
        # Friday's cycle was the week's last reading and nothing was stored: said
        # first, whatever else went wrong.
        return StepOutcome(
            step,
            PARTIAL,
            f"this week's agenda missing after its last nightly reading{where}",
            counts,
        )
    if counts["out_of_time"]:
        # ADR 0231: the step's deadline stopped reading or judging; what was stored
        # is kept, the rest is read next night — never «not yet published».
        return StepOutcome(
            step, PARTIAL, f"stopped at its time limit; the rest next night{where}", counts
        )
    # r95: a source failure is reported even in a run that stored the agenda, and a
    # model failure is never a clean classification (items stay «Hindamata»).
    if counts["errors"]:
        return StepOutcome(step, PARTIAL, f"valitsus.ee could not be read in full{where}", counts)
    if counts["ai_failures"]:
        return StepOutcome(step, PARTIAL, "model failures: agenda items left unjudged", counts)
    if counts["unconfirmed"]:
        return StepOutcome(step, PARTIAL, f"agenda publication unconfirmed{where}", counts)
    if counts["inaccessible"]:
        return StepOutcome(
            step, PARTIAL, f"a past session's agenda address is inaccessible{where}", counts
        )
    if not (counts["stored"] or counts["judged"] or counts["revised"]):
        if counts["not_published"]:
            return StepOutcome(
                step, SUCCEEDED_NO_NEW, f"agenda likely not yet published{where}", counts
            )
        return StepOutcome(step, SUCCEEDED_NO_NEW, "", counts)
    return StepOutcome(step, SUCCEEDED, "", counts)


def _ecb_fx(rc: int, reported: dict[str, Any] | None) -> StepOutcome:
    """The ECB USD rate from the command's own machine line (`app.ai_usage.ecb`)."""
    from app.ai_usage import ecb

    step = "ecb-fx"
    if not ecb.enabled():
        return StepOutcome(step, SKIPPED_DELIBERATE, "automatic ECB rate retrieval is off")
    if reported is None:
        if rc != 0:
            return StepOutcome(step, FAILED, f"exit {rc} with no outcome line")
        return StepOutcome(step, SKIPPED_UNEXPECTED, "no outcome line")
    counts = {k: int(reported.get(k) or 0) for k in ("stored", "already", "conflicts")}
    status = str(reported.get("status") or "")
    published = str(reported.get("published") or "")[:10]
    where = f" (newest ECB date {published})" if published else ""
    if status == ecb.UNAVAILABLE:
        return StepOutcome(step, FAILED, f"ECB source unavailable; nothing stored{where}", counts)
    if status == ecb.MALFORMED:
        return StepOutcome(step, FAILED, f"ECB answer refused; nothing stored{where}", counts)
    if status == ecb.OFF:
        return StepOutcome(step, SKIPPED_DELIBERATE, "automatic ECB rate retrieval is off")
    if status == ecb.CONFLICT:
        return StepOutcome(
            step, PARTIAL, f"a stored rate differs from the ECB's; not rewritten{where}", counts
        )
    if rc != 0:
        return StepOutcome(step, FAILED, f"exit {rc}", counts)
    if status == ecb.STORED:
        return StepOutcome(step, SUCCEEDED, where.strip(" ()"), counts)
    if status == ecb.NO_NEW:
        return StepOutcome(step, SUCCEEDED_NO_NEW, f"no new ECB publication{where}", counts)
    return StepOutcome(step, FAILED, f"unknown status {status[:20]!r}", counts)


#: What the maintenance step counts as deleted.
RETENTION_COUNTS = (
    "mcp_calls_deleted",
    "sessions_deleted",
    "failures_deleted",
    "connections_deleted",
    "sign_ins_deleted",
    "pictures_deleted",
    "save_marks_deleted",
)


def _maintenance(since: dt.datetime, rc: int, reported: dict[str, Any] | None) -> StepOutcome:
    """The retention step from its own machine line; never a success it cannot show."""
    step = "maintenance"
    if reported is None:
        return StepOutcome(step, FAILED, f"exit {rc} with no outcome line")
    counts = {k: int(reported.get(k) or 0) for k in RETENTION_COUNTS}
    # The Lovable comparison and the koda.ee suggestions are kept, and never a deletion.
    suggested = ("koda_news_suggested", "koda_overviews_suggested")
    kept = ("lovable_parity_recorded", *suggested)
    counts_kept = {k: int(reported[k] or 0) for k in kept if k in reported}
    done = any(counts.values()) or any(counts_kept.get(k) for k in suggested)
    counts |= counts_kept
    # Somebody else's server that did not answer: the alarm is for several nights of it.
    unread = [str(name)[:20] for name in reported.get("unread") or []]
    counts |= {f"unread_{name}": 1 for name in unread}
    long_unread = [
        name for name in unread if _nights_with(step, f"unread_{name}", since) >= NIGHTS_IN_A_ROW
    ]
    failed = [str(name)[:20] for name in reported.get("failed") or []]
    if failed or reported.get("status") != "ok":
        return StepOutcome(step, FAILED, "failed: " + (", ".join(failed) or "unknown"), counts)
    if rc != 0:
        return StepOutcome(step, FAILED, f"exit {rc}", counts)
    if long_unread:
        reason = f"not read for {NIGHTS_IN_A_ROW} nights: " + ", ".join(long_unread)
        return StepOutcome(step, FAILED, reason, counts)
    skipped = [str(name)[:20] for name in reported.get("skipped") or []]
    said = [
        "" if done else "nothing past its time",
        "skipped, nothing to work on: " + ", ".join(skipped) if skipped else "",
        "not read: " + ", ".join(unread) if unread else "",
    ]
    outcome = SUCCEEDED if done else SUCCEEDED_NO_NEW
    return StepOutcome(step, outcome, "; ".join(filter(None, said)), counts)


def _documents(rc: int, reported: dict[str, Any] | None) -> StepOutcome:
    """The nightly reading of new files, from its own machine line.

    A file the parsers cannot read is that file's state (``failed_files``), not the step's
    failure; the reader being unavailable or the loop stopping on an error is FAILED. Files
    left for the next night after the limit or the deadline are a normal night."""
    step = "documents"
    if reported is None:
        return StepOutcome(step, FAILED, f"exit {rc} with no outcome line")
    keys = ("read", "done", "not_applicable", "failed_files", "pending_left")
    counts = {k: int(reported.get(k) or 0) for k in keys}
    stopped = str(reported.get("stopped") or "")[:20]
    if reported.get("status") != "ok":
        return StepOutcome(step, FAILED, f"stopped: {stopped or 'unknown'}", counts)
    if rc != 0:
        return StepOutcome(step, FAILED, f"exit {rc}", counts)
    if not counts["read"]:
        return StepOutcome(step, SUCCEEDED_NO_NEW, "no new files", counts)
    note = f"{counts['pending_left']} left for the next night" if counts["pending_left"] else ""
    return StepOutcome(step, SUCCEEDED, note, counts)


def _survey_stats(rc: int, reported: dict[str, Any] | None) -> StepOutcome:
    """The questionnaires' response counts from LimeSurvey (ADR 0246 amendment): the
    command's own machine line; with no LimeSurvey user on the host the step is a
    deliberate skip, never a failure."""
    step = "survey-stats"
    if reported is None:
        if rc != 0:
            return StepOutcome(step, FAILED, f"exit {rc} with no outcome line")
        return StepOutcome(step, SKIPPED_UNEXPECTED, "no outcome line")
    counts = {k: int(reported.get(k) or 0) for k in ("read", "failed")}
    status = str(reported.get("status") or "")
    if status == "OFF":
        return StepOutcome(step, SKIPPED_DELIBERATE, "LimeSurvey is not configured on the host")
    if rc != 0:
        return StepOutcome(step, FAILED, f"exit {rc}", counts)
    if status == "NONE":
        return StepOutcome(step, SUCCEEDED_NO_NEW, "no questionnaire links to read", counts)
    if status == "OK":
        return StepOutcome(step, SUCCEEDED, f"{counts['read']} questionnaires read", counts)
    if status == "PARTIAL":
        return StepOutcome(
            step,
            PARTIAL,
            f"{counts['failed']} of {counts['read'] + counts['failed']} not read",
            counts,
        )
    if status == "FAILED":
        return StepOutcome(step, FAILED, "LimeSurvey answered none of the questionnaires", counts)
    return StepOutcome(step, FAILED, f"unknown status {status[:20]!r}", counts)


#: The same helper out of time, or the same source unread, this many nights in a row is a
#: night the monitor reports.
NIGHTS_IN_A_ROW = 3


def _nights_with(step: str, count: str, since: dt.datetime) -> int:
    """How many nights in a row ``step`` has recorded ``count``, tonight's included, from the
    counts the earlier nights' records keep (at most `NIGHTS_IN_A_ROW`)."""
    from app.core.models import NightlyStepRecord

    nights = 1
    earlier = NightlyStepRecord.objects.filter(
        step=step,
        manual=False,
        cycle_start__lt=since,
        cycle_start__gte=since - dt.timedelta(days=NIGHTS_IN_A_ROW - 1, hours=12),
    ).order_by("-cycle_start")
    before = since
    for record in earlier[: NIGHTS_IN_A_ROW - 1]:
        gap = before - record.cycle_start  # a night with no record breaks the row
        if gap > dt.timedelta(hours=36) or count not in (record.counts or {}):
            break
        before = record.cycle_start
        nights += 1
    return nights


def _ai_helpers(since: dt.datetime, rc: int, reported: dict[str, Any] | None) -> StepOutcome:
    """The AI helpers that are switched on in Haldus (ADR 0255 amendment 15.12.2026): the
    command's own machine line. Every helper off is a deliberate skip; a helper that
    raised, or a model that answered none of the requests sent, is a failure; the night's
    spending limit stopping them is a good night (the rest waits for the next).

    The step's time running out is said, with how many items wait, and is a good night too
    until the same helper has run out `NIGHTS_IN_A_ROW` nights in a row: then PARTIAL."""
    step = "ai-helpers"
    if reported is None:
        if rc != 0:
            return StepOutcome(step, FAILED, f"exit {rc} with no outcome line")
        return StepOutcome(step, SKIPPED_UNEXPECTED, "no outcome line")
    helpers = [h for h in reported.get("helpers") or [] if isinstance(h, dict)]
    counts = {
        k: sum(int(h.get(k) or 0) for h in helpers)
        for k in ("considered", "sent", "kept", "rejected", "failed")
    }
    on = [h for h in helpers if h.get("state") != "väljas"]
    if not on:
        return StepOutcome(step, SKIPPED_DELIBERATE, "every helper is switched off", counts)
    broken = [str(name) for name in reported.get("failed") or []]
    stopped = " (spending limit reached; the rest next night)" if reported.get("stopped") else ""
    waiting = {str(h)[:20]: int(n or 0) for h, n in (reported.get("out_of_time") or {}).items()}
    counts.update({f"waiting_{h}": n for h, n in waiting.items()})
    long = [
        h for h in waiting if _nights_with("ai-helpers", f"waiting_{h}", since) >= NIGHTS_IN_A_ROW
    ]
    waits = ""
    if waiting:
        names = ", ".join(f"{h} {n}" for h, n in waiting.items())
        waits = f"; out of time, waiting for the next night: {names}"
    stopped += waits
    if broken:
        outcome = PARTIAL if len(broken) < len(on) else FAILED
        # A record keeps 200 characters: the names of the failed give way, not who waits.
        room = max(0, min(120, 200 - len("failed: ") - len(waits)))
        return StepOutcome(step, outcome, f"failed: {', '.join(broken)[:room]}{waits}", counts)
    if rc != 0:
        return StepOutcome(step, FAILED, f"exit {rc}", counts)
    if counts["sent"] and counts["failed"] >= counts["sent"]:
        return StepOutcome(step, FAILED, "the model answered none of the requests", counts)
    if counts["failed"]:
        return StepOutcome(
            step, PARTIAL, f"{counts['failed']} of {counts['sent']} not answered{stopped}", counts
        )
    if long:
        return StepOutcome(
            step,
            PARTIAL,
            f"out of time {NIGHTS_IN_A_ROW} nights in a row: {', '.join(long)}{stopped}",
            counts,
        )
    if not counts["sent"] and not waiting:
        return StepOutcome(step, SUCCEEDED_NO_NEW, f"nothing new to ask about{stopped}", counts)
    return StepOutcome(
        step, SUCCEEDED, f"{counts['sent']} asked, {counts['kept']} proposals{stopped}", counts
    )


# -- what Haldus shows ------------------------------------------------------------------

#: One cache entry per step (the database cache, `core_cache`): the host's cycle
#: records each verdict as it is given, so Haldus shows a timed-out, busy or stuck
#: step that left no run record of its own (ADR 0231). The host's state files stay
#: the cycle's own ledger; this is the application's view of the last night.
CACHE_KEY = "nightly-step:{step}"
REMEMBER_SECONDS = 14 * 24 * 3600


def remember(
    result: StepOutcome,
    *,
    rc: int,
    seconds: int | None = None,
    night: str = "",
    cycle_start: dt.datetime | None = None,
    manual: bool = False,
) -> None:
    """Keep ``result`` as the step's last verdict (counts and codes, never a title)."""
    from django.core.cache import cache
    from django.utils import timezone

    cache.set(
        CACHE_KEY.format(step=result.step),
        {
            "step": result.step,
            "outcome": result.outcome,
            "reason": result.reason[:200],
            "counts": result.counts,
            "rc": rc,
            "seconds": seconds,
            "night": night[:40],
            "at": timezone.now().isoformat(),
        },
        REMEMBER_SECONDS,
    )
    if cycle_start is not None:
        _keep_history(result, rc, seconds, cycle_start, manual)


def _keep_history(
    result: StepOutcome, rc: int, seconds: int | None, cycle_start: dt.datetime, manual: bool
) -> None:
    """The durable per-night row (`NightlyStepRecord`). Best effort: the cache entry and the
    host's own ledger already hold the verdict, so a failure here only costs history."""
    import logging

    from django.utils import timezone

    from app.core.models import NightlyStepRecord

    try:
        # `manual` is part of the key: a recovery run never overwrites the scheduled verdict.
        NightlyStepRecord.objects.update_or_create(
            cycle_start=cycle_start,
            step=result.step,
            manual=manual,
            defaults={
                "outcome": result.outcome,
                "reason": result.reason[:200],
                "counts": result.counts,
                "rc": rc,
                "seconds": seconds,
                "recorded_at": timezone.now(),
            },
        )
    except Exception:
        logging.getLogger(__name__).warning("nightly history: could not keep a step record")


def remembered() -> list[dict[str, Any]]:
    """Every step's last recorded verdict, in the cycle's order; a step never recorded
    is left out. ``problem`` marks the outcomes the daily monitor reports."""
    from django.core.cache import cache

    found = cache.get_many([CACHE_KEY.format(step=step) for step in STEPS])
    rows = []
    for step in STEPS:
        row = found.get(CACHE_KEY.format(step=step))
        if isinstance(row, dict):
            rows.append({**row, "problem": row.get("outcome") in PROBLEMS})
    return rows
