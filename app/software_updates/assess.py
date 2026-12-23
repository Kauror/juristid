"""The optional model assessment of the waiting updates (docs/adr/0256 §Amendment, 12.12.2026).

Off by default. A verified technical administrator switches it on in Haldus → Tarkvara versioonid.
While it is on, `manage.py assess_software_updates` (run by the host monitor right after the daily
hand-over, with the register watch's environment file, which is where the model key lives) asks the
model once per change of the update watch's findings, or when the administrator asked for a new
assessment on the page. Without a change or a request it sends nothing.

What the model is given: component names, versions, the kind of each update, advisory ids, the held
lines and their reasons, and the project's standing rules (below). Nothing else: no business data,
no host detail, no secret. What it answers is advice, shown labelled as the model's, and stored
with the reading it judged. Nothing is updated because of it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from django.db import transaction
from django.utils import timezone

from app.core import outbound
from app.register_watch import ai_call
from app.software_updates import reading
from app.software_updates.models import Assessment, AssessmentSetting, WatchReading

#: The model setting `ai_call.call_items` reads (default: the register watch's model).
MODEL_SETTING = "JURISTID_SOFTWARE_ASSESSMENT_MODEL"
SERVICE = "software_assessment"
TIMEOUT = 180.0
MAX_TOKENS = 6000
VERDICTS = {
    "now": "Uuenda kohe",
    "soon": "Uuenda järgmise väljalaskega",
    "wait": "Võib oodata",
    "no": "Ära uuenda",
}
RISKS = {"low": "väike", "medium": "keskmine", "high": "suur"}

RULES = """\
Standing rules of this project:
- Django stays on the 5.2 LTS line until the 6.2 LTS; 6.0 and 6.1 are not taken (owner decision).
- A dependency bump is a reviewed pull request with the full CI suite; nothing updates itself.
- Container images (PostgreSQL, Python base, cloudflared, the MCP tunnel client) change only in a
  maintenance window with a backup first; a PostgreSQL major is a dump-and-restore project.
- Production runs on one Unraid host for a small legal department; stability matters more than
  being on the newest release. Security fixes for what runs in production come first.
- Development-only tools (ruff, mypy, pytest, django-stubs) never reach production."""

SYSTEM = (
    "You advise the maintainer of a Django 5.2 web application on which software updates to take. "
    "Answer in Estonian, plainly, one item per component listed under «Updates». For each: "
    "verdict (now = take it in the next small release; soon = in the next ordinary release; "
    "wait = no reason to hurry; no = do not take it), why in one or two sentences, what the "
    "update would change for this application (breaking changes, migrations, behaviour) in one or "
    "two sentences, and the risk of taking it. Say plainly when you do not know a release's "
    "contents. Add one item with component «Kokkuvõte»: the order to take them in."
)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "component": {"type": "string"},
                    "verdict": {"type": "string", "enum": sorted(VERDICTS)},
                    "why": {"type": "string"},
                    "changes": {"type": "string"},
                    "risk": {"type": "string", "enum": sorted(RISKS)},
                },
                "required": ["component", "verdict", "why", "changes", "risk"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}


def setting() -> AssessmentSetting:
    found, _ = AssessmentSetting.objects.get_or_create(pk=1)
    return found


def prompt_for(watch: WatchReading) -> str:
    """Names, versions and decisions only (see the module docstring)."""
    data = watch.data or {}
    lines = ["Updates:"]
    for row in data.get("packages", []):
        lines.append(
            f"- Python package {row['package']} {row['current']} -> {row['newest']} ({row['kind']})"
        )
    for row in data.get("vendored", []):
        lines.append(
            f"- browser library {row['name']} {row['current']} -> {row['newest']} ({row['kind']})"
        )
    for row in data.get("images", []):
        lines.append(f"- container image {row['image']}: {row['kind']} {row['detail']}")
    lines.append("Security advisories:")
    lines += [
        f"- {a['package']} {a['version']}: {a['id']} (fixed in {a['fixed']})"
        for a in data.get("advisories", [])
    ] or ["- none known"]
    lines.append("Held by decision:")
    lines += [
        f"- {h['package']} {h['current']} (not {h['newest']}): {h['reason']}"
        for h in data.get("held", [])
    ] or ["- none"]
    return "\n".join(lines) + "\n\n" + RULES


@dataclass(frozen=True)
class Outcome:
    state: str  # off, nothing, done, failed
    line: str
    assessment: Assessment | None = None


def due(watch: WatchReading | None, switch: AssessmentSetting) -> bool:
    """Something to judge, not judged yet, or asked for again since the last assessment."""
    if not switch.enabled or watch is None or not watch.readable:
        return False
    if not (watch.updates or watch.security):
        return False
    last = Assessment.objects.filter(succeeded=True).order_by("-created_at").first()
    if last is None or last.fingerprint != watch.fingerprint:
        return True
    return bool(switch.requested_at and switch.requested_at > last.created_at)


def run(*, client: Any = None, force: bool = False) -> Outcome:
    """Assess the newest reading if it is due (or `force`, the operator's own run)."""
    switch = setting()
    watch = reading.latest()
    if not switch.enabled:
        return Outcome("off", "the assessment is switched off in Haldus")
    if outbound.is_closed():
        return Outcome("off", "only the live instance asks a model")
    if not force and not due(watch, switch):
        return Outcome("nothing", "nothing new to assess")
    if watch is None or not watch.readable:
        return Outcome("nothing", "no readable update watch to assess")
    usage = ai_call.Usage()
    answer = ai_call.call_items(
        setting=MODEL_SETTING,
        system=SYSTEM,
        prompt=lambda: prompt_for(watch),
        schema=SCHEMA,
        max_tokens=MAX_TOKENS,
        timeout=TIMEOUT,
        key=lambda row: str(row.get("component", ""))[:120],
        usage=usage,
        client=client,
        service=SERVICE,
    )
    with transaction.atomic():
        if isinstance(answer, ai_call.Failure):
            stored = Assessment.objects.create(
                reading=watch,
                fingerprint=watch.fingerprint,
                model=usage.model,
                succeeded=False,
                problem=answer.reason[:200],
            )
            return Outcome("failed", f"the model gave no usable answer: {answer.reason}", stored)
        items = [clean_item(row) for row in answer.values()]
        stored = Assessment.objects.create(
            reading=watch,
            fingerprint=watch.fingerprint,
            model=usage.model,
            succeeded=True,
            items=[i for i in items if i],
        )
        AssessmentSetting.objects.filter(pk=switch.pk).update(requested_at=None)
    return Outcome("done", summary_line(stored), stored)


def clean_item(row: Any) -> dict[str, str] | None:
    if not isinstance(row, dict) or row.get("verdict") not in VERDICTS:
        return None
    return {
        "component": ai_call.clean_line(row.get("component"))[:120],
        "verdict": row["verdict"],
        "why": ai_call.clean_line(row.get("why")),
        "changes": ai_call.clean_line(row.get("changes")),
        "risk": row.get("risk") if row.get("risk") in RISKS else "medium",
    }


def summary_line(assessment: Assessment) -> str:
    """One ASCII-safe line for the monitor's message: which to take now and soon."""
    now = [i["component"] for i in assessment.items if i["verdict"] == "now"]
    soon = [i["component"] for i in assessment.items if i["verdict"] == "soon"]
    parts = []
    if now:
        parts.append("now: " + ", ".join(now))
    if soon:
        parts.append("next release: " + ", ".join(soon))
    return "; ".join(parts) or "nothing urgent"


def request_new(actor: Any) -> None:
    AssessmentSetting.objects.filter(pk=setting().pk).update(requested_at=timezone.now())


def switch(enabled: bool, actor: Any) -> None:
    found = setting()
    found.enabled = enabled
    found.changed_at = timezone.now()
    found.changed_by = actor if getattr(actor, "pk", None) else None
    found.save(update_fields=["enabled", "changed_at", "changed_by"])


def latest() -> Assessment | None:
    """The newest assessment; the page says whether it judged the reading now shown."""
    return Assessment.objects.order_by("-created_at").first()
