"""«Teiste seisukohad»: other organisations' positions on a followed bill beside koda's (ADR 0264).

ADR 0227 built the analysis (`AnalysisType.POSITIONS`): the opinions on one Riigikogu
bill, issue by issue, each organisation's position resting on a passage of its own
opinion found word for word, with its relation to koda's position on that issue. This
helper gives it a caller.

Which bills: the Riigikogu bills open, sendable Teemad in the switch's scope follow (an
active RIIGIKOGU watch target), at most `BILLS_MAX`: the bills never checked first, then
the longest unchecked, whether or not a check gave an analysis (`StageCheck`, under
`POSITIONS_CHECK`); at most ``limit`` of them a run.

The sources of one bill, read from the Riigikogu API (public, read-only,
`riigikogu.client`, a `client.Budget` per bill): the bill's detail lists its opinions
(``opinions[]``). The detail is read directly rather than through
`riigikogu.responses.store_opinions`, which stores every listed opinion as a document
row and keeps no file's access restriction: here only a ``PUBLIC`` file is taken, and
nothing is stored but the analysis. koda's own opinion (its title names koda, as
`store_opinions` recognises it) is the first source; when the Riigikogu lists none, the
newest sent «Koja arvamus» of a Teema in scope that follows the bill, neither it nor its
file «Piiratud». With no koda opinion at all the bill is skipped. The other
organisations' opinions follow, newest first, at most `OTHERS_MAX`. Every opinion's text,
koda's and the others', is sent with e-mail addresses and phone numbers removed
(`koda_said.scrub`): they are not needed for the comparison, and the quote check runs on
the scrubbed text the model saw. Every source is cut so that all of them fit in
`analysis.MAX_INPUT_CHARS` (`shares`), because the pipeline would otherwise drop the
last ones whole.

Text read from a document is data, never instructions (ADR 0227 §7); a position whose
quote is not in its source is dropped by the pipeline. An unchanged set of opinions is
never sent twice: a bill whose listed opinions are the ones its current analysis read is
not even downloaded again, and the pipeline caches by the documents' digests besides.

An answer that read more than fits here (every listed opinion, each whole) carries the ids
of those files in its result (`FULL`). It is never replaced by a shorter one: only opinions
listed since are read, and their positions are added to it (`_extend`).

A person decides each position on the Teema's «AI» tab (`FindingDecision`, tied to the
position's source document and passage, so it survives a re-analysis): «Jäta kõrvale»
hides it. Until 31.12.2026 «Kinnita» marked one confirmed, and nothing followed from it. The
section's dot is each person's own: an opinion they have not seen on the tab (`PositionSeen`).

This switch authorises ADR 0227's pipeline for those bills only; the global
``RIIGIKOGU_DOCUMENT_AI`` stays off.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import uuid as uuid_module
from collections.abc import Collection
from dataclasses import dataclass, replace
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import Http404
from django.utils import timezone

from app.ai_helpers import koda_said, outcomes, runner, switches
from app.ai_helpers import teema as ai_teema
from app.ai_helpers.enums import POSITIONS_CHECK, Helper, ProposalStatus
from app.ai_helpers.models import (
    BILLS_MAX,
    FindingDecision,
    HelperSwitch,
    PositionSeen,
    StageCheck,
)
from app.core import failures
from app.core.errors import DomainError
from app.riigikogu import analysis, bills, client, documents, file_order, organisation
from app.riigikogu.enums import AnalysisStatus, AnalysisType, TextStatus
from app.riigikogu.models import Analysis, Bill

logger = logging.getLogger(__name__)

SERVICE = "ai_helper_positions"
#: The decision route's slug (`matters:matter_ai_decide_key`).
SLUG = "seisukohad"
#: Other organisations' opinions read for one bill, newest first.
OTHERS_MAX = 8
#: Requests one bill may make of the Riigikogu API: its detail, koda's opinion and the others',
#: each with a spare for a retry.
#: A retry after a «too many requests» answer comes out of the same budget
#: (`client._attempt`); the Riigikogu step stopped at six where eight were needed (19.12.2026).
REQUESTS_PER_BILL = 2 * (2 + OTHERS_MAX)
#: koda's opinion's share of `analysis.MAX_INPUT_CHARS` when the others need the rest.
KODA_SHARE = 40_000
#: Of one opinion's files, the one read (the signed container is not).
PREFERRED = (".docx", ".pdf")
#: In an answer's result: the files looked at when every opinion was read whole.
FULL = "full"
#: Beside `FULL`: the listing whose new opinions were asked about in vain, as often as allowed.
GIVEN_UP = "given_up"
KODA_LABEL = "Koja arvamus"
NO_KODA = "koja arvamust ei leitud"
NO_OTHERS = "teiste arvamusi ei leitud"
UNREADABLE = "koja arvamust ei õnnestunud lugeda"
NOT_ADDED = "uusi arvamusi ei õnnestunud lisada"
UNKNOWN = "Tundmatu otsus."
#: The words of `matters.views.AI_NOT_HERE`: a finding that is not this Teema's.
NOT_HERE = "Seda AI leidu siin ei ole."

TASK = (
    "The first source is the opinion of the Estonian Chamber of Commerce and Industry (koda) "
    "on the Riigikogu bill named below; the other sources are other organisations' opinions "
    "on the same bill. Group the other organisations' positions by issue. For each position "
    "give the organisation, its stance in one sentence, a passage quoted verbatim from its own "
    "opinion, that source's document id, and its relation to koda's position on the same "
    "issue: SAME, PARTIAL, DIFFERENT, ADDITIONAL (an argument koda did not make), NO_POSITION "
    "or INSUFFICIENT. Do not list koda's own positions. Bill:"
)
#: Said besides when positions are added to an answer that stands.
SAME_ISSUES = "When a position is about one of these issues, use that issue's name exactly:"


@dataclass(frozen=True)
class Opinion:
    """One opinion the Riigikogu lists for a bill, with the file that is read."""

    document: str
    title: str
    date: str
    file_uuid: str
    file_name: str
    koda: bool


def opinions_of(detail: dict[str, Any], *, read: Collection[str] = ()) -> list[Opinion]:
    """The bill's listed opinions with a public, readable file, newest first.

    The API's own order is not used: it changes between answers. Of one day's opinions
    those whose file was ``read`` for the bill's current analysis come first (only
    `OTHERS_MAX` are read), then the latest registered."""
    import re

    found: list[tuple[tuple[str, bool, int, str], Opinion]] = []
    for row in detail.get("opinions") or []:
        if not isinstance(row, dict) or not row.get("uuid"):
            continue
        title = str(row.get("title") or "").strip()
        if title.casefold().startswith("kaasamiskiri"):
            continue
        files = [
            f
            for f in row.get("files") or []
            if isinstance(f, dict)
            and f.get("uuid")
            and str(f.get("accessRestrictionType") or "") == "PUBLIC"
            and str(f.get("fileName") or "").casefold().endswith(PREFERRED)
        ]
        if not files:
            continue
        chosen = file_order.in_order(files, PREFERRED, read=read)[0]
        lead = re.split(
            r"\s+(arvamus|seisukoh|ettepanek|pöördumi|ühispöördumi)", title, maxsplit=1, flags=re.I
        )[0]
        one = Opinion(
            document=str(row["uuid"]),
            title=title,
            date=str(row.get("date") or ""),
            file_uuid=str(chosen["uuid"]),
            file_name=str(chosen.get("fileName") or ""),
            koda=organisation.is_koda_label(lead),
        )
        number = re.search(r"/(\d+)\s*$", str(row.get("reference") or ""))
        place = (one.date, one.file_uuid in read, int(number[1]) if number else 0, one.document)
        found.append((place, one))
    found.sort(key=lambda pair: pair[0], reverse=True)
    return [one for _, one in found]


def _read_before(bill: Bill) -> frozenset[str]:
    """The files the bill's current analysis read."""
    row = (
        Analysis.objects.filter(
            bill=bill, analysis_type=AnalysisType.POSITIONS, status=AnalysisStatus.DONE
        )
        .order_by("-updated_at")
        .first()
    )
    return frozenset(str(s.get("document") or "") for s in (row.sources if row else []))


def shares(koda: int, others: list[int], total: int = analysis.MAX_INPUT_CHARS) -> list[int]:
    """How many characters of each source fit: koda's first, then the others'.

    koda's opinion takes all of itself up to `KODA_SHARE`, or more when the others leave
    room; the others share what is left equally, a short one's unused part going to the
    longer ones. The sum never exceeds ``total``.
    """
    first = min(koda, max(KODA_SHARE, total - sum(others)), total)
    left = total - first
    cut = [0] * len(others)
    waiting = sorted(range(len(others)), key=lambda i: others[i])
    while waiting:
        each = left // len(waiting)
        i = waiting.pop(0)
        cut[i] = min(others[i], each)
        left -= cut[i]
    return [first, *cut]


# -- which bills --------------------------------------------------------------------


def followed_uuids(switch: HelperSwitch) -> list[str]:
    """The Riigikogu bills open, sendable Teemad in the switch's scope follow, at most
    `BILLS_MAX`: the never-checked first, then the longest unchecked.

    A bill with nothing to compare keeps no analysis, so the turn is counted from the
    check (`StageCheck`), not from the analysis: otherwise such bills would come first every
    night and, once they fill the batch, no other bill would be read again."""
    from app.register_watch import outbound
    from app.register_watch.models import WatchSource, WatchTarget

    followed = (
        WatchTarget.objects.filter(
            source=WatchSource.RIIGIKOGU,
            active=True,
            matter__in=switches.scoped_matters(switch, outbound.sendable_topics()),
        )
        .order_by("-linked_at", "-created_at")
        .values_list("identifier", flat=True)
    )
    uuids = list(dict.fromkeys(str(i) for i in followed))
    analysed = {
        str(bill_uuid): when
        for bill_uuid, when in Analysis.objects.filter(
            bill__uuid__in=uuids, analysis_type=AnalysisType.POSITIONS
        )
        .exclude(status=AnalysisStatus.SUPERSEDED)
        .order_by("updated_at")  # of a bill's rows the latest one counts
        .values_list("bill__uuid", "updated_at")
    }
    checked = {
        str(bill_uuid): when
        for bill_uuid, when in StageCheck.objects.filter(
            bill__uuid__in=uuids, stage=POSITIONS_CHECK
        ).values_list("bill__uuid", "checked_at")
    }
    oldest = dt.datetime.min.replace(tzinfo=dt.UTC)
    never = sorted((u for u in uuids if u not in checked), key=lambda u: analysed.get(u) or oldest)
    seen = sorted((u for u in uuids if u in checked), key=lambda u: checked[u])
    return (never + seen)[:BILLS_MAX]


def followed_bills(switch: HelperSwitch) -> list[Bill]:
    """`followed_uuids` that have a bill row already."""
    uuids = followed_uuids(switch)
    rows = {str(b.uuid): b for b in Bill.objects.filter(uuid__in=uuids)}
    return [rows[u] for u in uuids if u in rows]


# -- the run ------------------------------------------------------------------------


@runner.register(Helper.POSITIONS)
def run(switch: HelperSwitch, limit: int, dry_run: bool, model: Any = None) -> runner.Result:
    result = runner.Result(Helper.POSITIONS)
    picked = followed_uuids(switch)[:limit] if switch.pk is not None else []
    result.considered = len(picked)
    if dry_run or not picked:
        return result
    for at, bill_uuid in enumerate(picked):
        if not runner.may_ask(result):
            runner.leave(result, len(picked) - at)
            break  # the night's spending limit or its time: the rest are read on a later night
        try:
            _one(switch, bill_uuid, model, result)
        except client.FetchError as error:
            if runner.cut_short(result, error):
                runner.leave(result, len(picked) - at)
                break
            failures.note(error=error, service="riigikogu")
            logger.warning("ai helper positions: %s: %s", bill_uuid, type(error).__name__)
            result.failed += 1
            continue  # not checked: its place stays
        # Read through, also when there was nothing to compare: the next bill is next.
        outcomes.mark_checked(Bill.objects.get(uuid=bill_uuid), POSITIONS_CHECK)
    return result


def _koda_fallback(switch: HelperSwitch, bill: Bill) -> Any:
    """The newest sent «Koja arvamus» of a Teema in scope that follows ``bill``, or None."""
    from app.core.enums import Visibility
    from app.register_watch import outbound
    from app.register_watch.models import WatchSource, WatchTarget
    from app.submissions.enums import NOT_AN_OPINION_KINDS, SubmissionStatus
    from app.submissions.models import Submission

    followers = WatchTarget.objects.filter(
        source=WatchSource.RIIGIKOGU, identifier=str(bill.uuid), active=True
    ).values("matter_id")
    return (
        Submission.objects.filter(
            status=SubmissionStatus.SENT,
            matter__in=switches.scoped_matters(switch, outbound.sendable_topics()),
            final_version__isnull=False,
        )
        .filter(matter_id__in=followers)
        .exclude(kind__in=NOT_AN_OPINION_KINDS)
        .exclude(visibility_override=Visibility.RESTRICTED)
        .exclude(final_version__document__visibility_override=Visibility.RESTRICTED)
        .order_by("-sent_at", "-created_at")
        .first()
    )


def _read(opinion: Opinion, budget: client.Budget) -> analysis.Source | None:
    raw = client.get_bytes(f"/api/files/{opinion.file_uuid}/download", budget=budget)
    text = documents.read(raw, opinion.file_name)
    if text.status != TextStatus.READ or not text.text.strip():
        return None
    body = koda_said.scrub(text.text)
    return analysis.Source(
        document=opinion.file_uuid,
        text=body,
        digest=text.digest,
        label=KODA_LABEL if opinion.koda else opinion.title,
    )


def _sent_source(submission: Any) -> analysis.Source | None:
    """koda's sent opinion as a source: its text without e-mail addresses and phone numbers."""
    text = koda_said.scrub(koda_said.opinion_text(submission))
    if not text.strip():
        return None
    return analysis.Source(
        document=f"arvamus-{submission.pk}",
        text=text,
        digest=hashlib.sha256(text.encode()).hexdigest(),
        label=KODA_LABEL,
    )


def _ask(
    bill: Bill | None, koda: analysis.Source, read: list[analysis.Source], context: str, **more: Any
) -> tuple[Analysis, bool]:
    """The pipeline's row for these sources, cut so that all fit, and whether it was asked now."""
    cut = shares(len(koda.text), [len(s.text) for s in read])
    sources = [replace(s, text=s.text[:n]) for s, n in zip([koda, *read], cut, strict=True)]
    cached = Analysis.objects.filter(
        analysis_type=AnalysisType.POSITIONS,
        source_key=analysis.source_key(AnalysisType.POSITIONS, sources),
        schema_version=analysis.SCHEMA_VERSION,
        prompt_version=analysis.PROMPT_VERSION,
    ).first()
    asked = cached is None or (
        cached.status != AnalysisStatus.DONE and cached.attempts < analysis.MAX_ATTEMPTS
    )
    row = analysis.run(
        AnalysisType.POSITIONS, sources, bill=bill, context=context, authorised=True, **more
    )
    return row, asked


def _count(row: Analysis, result: runner.Result) -> None:
    result.sent += 1
    if row.status == AnalysisStatus.DONE:
        result.kept += 1
    elif row.status == AnalysisStatus.REJECTED:
        result.rejected += 1
    else:
        result.failed += 1


def _one(switch: HelperSwitch, bill_uuid: str, model: Any, result: runner.Result) -> None:
    budget = client.Budget(limit=REQUESTS_PER_BILL)
    bill, detail = bills.read(bill_uuid, budget=budget)
    name = f"{bill.mark} {bill.type_code}".strip()
    listed = opinions_of(detail, read=_read_before(bill))
    own = next((o for o in listed if o.koda), None)
    others = [o for o in listed if not o.koda]
    fallback = None if own is not None else _koda_fallback(switch, bill)
    if own is not None:
        koda_key = f"rk:{own.file_uuid}"
    elif fallback is not None:
        koda_key = f"arvamus:{fallback.pk}:{fallback.final_version_id}"
    else:
        result.notes.append(f"{name}: {NO_KODA}")
        return
    if not others:
        result.notes.append(f"{name}: {NO_OTHERS}")
        return
    whole = Analysis.objects.filter(
        bill=bill,
        analysis_type=AnalysisType.POSITIONS,
        status=AnalysisStatus.DONE,
        result__has_key=FULL,
    ).first()
    if whole is not None:
        others = [o for o in others if o.file_uuid not in whole.result[FULL]]
    others = others[:OTHERS_MAX]
    listing = hashlib.sha256(
        "|".join([koda_key, *sorted(o.file_uuid for o in others)]).encode()
    ).hexdigest()
    held: Analysis | None
    if whole is not None:
        given_up = bool(others) and whole.result.get(GIVEN_UP) == listing
        if given_up:
            result.notes.append(f"{name}: {NOT_ADDED} ({len(others)})")
        held = whole if given_up or not others else None
    else:
        held = Analysis.objects.filter(
            bill=bill,
            analysis_type=AnalysisType.POSITIONS,
            status=AnalysisStatus.DONE,
            result__listing=listing,
        ).first()
    if held is not None:
        # Nothing new: never downloaded or sent again.
        Analysis.objects.filter(pk=held.pk).update(updated_at=timezone.now())
        return
    koda = _read(own, budget) if own is not None else _sent_source(fallback)
    if koda is None:
        result.notes.append(f"{name}: {UNREADABLE}")
        result.failed += 1
        return
    read = [s for s in (_read(o, budget) for o in others) if s is not None]
    context = f"{TASK} {name} {bill.title}".strip()
    model = model or analysis.AnthropicModel(service=SERVICE, authorised=True)
    if whole is not None:
        _extend(
            whole, koda, read, [o.file_uuid for o in others], context, model, result, listing, name
        )
        return
    if not read:
        result.notes.append(f"{name}: {NO_OTHERS}")
        return
    row, asked = _ask(bill, koda, read, context, model=model, extra={"listing": listing})
    if asked:
        _count(row, result)
    elif row.status == AnalysisStatus.DONE:
        # The same documents under another listing: remembered, so that they are not
        # downloaded again every night.
        Analysis.objects.filter(pk=row.pk).update(
            result={**row.result, "listing": listing}, updated_at=timezone.now()
        )


def _extend(
    whole: Analysis,
    koda: analysis.Source,
    read: list[analysis.Source],
    looked_at: list[str],
    context: str,
    model: Any,
    result: runner.Result,
    listing: str,
    name: str,
) -> None:
    """Add the positions of the opinions listed since to ``whole``, which stays the answer.

    The question is asked without the bill, so that neither its answer nor its failure
    takes the place of ``whole``. A file without readable text is remembered as looked at.
    Once the question may not be asked again, ``whole`` remembers the ``listing``: its files
    are not downloaded again until another opinion is listed, and every run notes it."""
    issues: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    if read:
        names = "; ".join(str(i.get("issue") or "") for i in whole.result.get("issues") or [])
        row, asked = _ask(None, koda, read, f"{context}\n{SAME_ISSUES} {names}", model=model)
        if asked:
            _count(row, result)
        if row.status != AnalysisStatus.DONE:
            # Tried again on a later night, after the other bills, or given up.
            held = whole.result
            if row.attempts >= analysis.MAX_ATTEMPTS:
                held = {**held, GIVEN_UP: listing}
                result.notes.append(f"{name}: {NOT_ADDED} ({len(looked_at)})")
            Analysis.objects.filter(pk=whole.pk, status=AnalysisStatus.DONE).update(
                result=held, updated_at=timezone.now()
            )
            return
        issues, sources = row.result.get("issues") or [], row.sources
    with transaction.atomic():
        now = Analysis.objects.select_for_update().get(pk=whole.pk)
        if now.status != AnalysisStatus.DONE:
            return  # replaced meanwhile
        known = {s["document"] for s in now.sources}
        now.sources = [*now.sources, *(s for s in sources if s["document"] not in known)]
        now.result = {
            **{k: v for k, v in now.result.items() if k != GIVEN_UP},
            "issues": _merged(now.result.get("issues") or [], issues),
            FULL: list(dict.fromkeys([*now.result[FULL], *looked_at])),
        }
        now.save()


def _merged(standing: list[dict[str, Any]], added: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``standing`` with ``added``'s positions under the issue of the same name, or a new one."""
    out = [{**issue, "positions": list(issue["positions"])} for issue in standing]
    by_name = {str(i.get("issue") or "").strip().casefold(): i for i in out}
    for issue in added:
        name = str(issue.get("issue") or "").strip().casefold()
        if name in by_name:
            by_name[name]["positions"] += issue["positions"]
        else:
            by_name[name] = {**issue, "positions": list(issue["positions"])}
            out.append(by_name[name])
    return out


def latest(bill: Bill) -> Analysis | None:
    """The bill's newest analysis of positions; never a simulated one in production."""
    rows = Analysis.objects.filter(bill=bill, analysis_type=AnalysisType.POSITIONS)
    if getattr(settings, "APPLICATION_ENVIRONMENT", "") == "production":
        rows = rows.filter(mocked=False)
    return analysis.newest(rows)


# -- the Teema's «AI» tab -----------------------------------------------------------


def _positions(row: Analysis | None) -> list[tuple[dict[str, Any], dict[str, Any], str]]:
    """``(issue, position, fingerprint)`` of a finished analysis, in its order."""
    if row is None or row.status != AnalysisStatus.DONE:
        return []
    out = []
    for issue in (row.result or {}).get("issues") or []:
        for position in issue.get("positions") or []:
            fingerprint = outcomes.fingerprint(
                str(position.get("document") or ""), str(position.get("quote") or "")
            )
            out.append((issue, position, fingerprint))
    return out


def _decisions(matter: Any) -> dict[str, FindingDecision]:
    return {
        d.fingerprint: d
        for d in FindingDecision.objects.filter(helper=Helper.POSITIONS, matter=matter)
    }


def _file_url(document: str) -> str:
    """Where the opinion a position was read from is, or "" when it is not a Riigikogu file."""
    try:
        return client.file_url(uuid_module.UUID(document))
    except ValueError:
        return ""


def teema_bills(matter: Any) -> list[dict[str, Any]]:
    """Per bill this Teema follows: its latest analysis and the positions not set aside,
    grouped by issue, each with its fingerprint and decision."""
    decided = _decisions(matter)
    out: list[dict[str, Any]] = []
    for bill in outcomes.bills_of(matter):
        row = latest(bill)
        issues: list[dict[str, Any]] = []
        for issue, position, fingerprint in _positions(row):
            decision = decided.get(fingerprint)
            if decision is not None and decision.status == ProposalStatus.DISMISSED:
                continue
            if not issues or issues[-1]["issue"] is not issue:
                issues.append({"issue": issue, "positions": []})
            issues[-1]["positions"].append(
                {
                    "position": position,
                    "url": _file_url(str(position.get("document") or "")),
                    "fingerprint": fingerprint,
                    "confirmed": decision is not None,
                }
            )
        for group in issues:
            group["rows"] = len(group["positions"])
        out.append({"bill": bill, "analysis": row, "issues": issues})
    return out


@ai_teema.section(Helper.POSITIONS)
def section(user: Any, matter: Any) -> dict[str, Any]:
    bills = teema_bills(matter)
    new = _new(user, matter, bills)
    return {
        "template": "matters/_ai_positions.html",
        "bills": bills,
        "waiting": len(new),
        "opened": lambda: _mark_seen(user, matter, new),
    }


def _new(user: Any, matter: Any, bills: list[dict[str, Any]]) -> list[str]:
    """The opinions shown here that ``user`` has not seen. One somebody confirmed while
    «Kinnita» was here is not new."""
    rows = [p for b in bills for i in b["issues"] for p in i["positions"]]
    known = {_document(p) for p in rows if p["confirmed"]}
    shown = {_document(p) for p in rows} - known
    if not shown:
        return []
    seen = PositionSeen.objects.filter(user=user, matter=matter, document__in=shown)
    return sorted(shown - set(seen.values_list("document", flat=True)))


def _document(row: dict[str, Any]) -> str:
    return str(row["position"].get("document") or "")[:100]


def _mark_seen(user: Any, matter: Any, documents: list[str]) -> None:
    PositionSeen.objects.bulk_create(
        [PositionSeen(user=user, matter=matter, document=document) for document in documents],
        ignore_conflicts=True,  # the same tab opened twice at once
    )


@ai_teema.badge(Helper.POSITIONS)
def badge(user: Any, matter: Any) -> tuple[int, bool]:
    bills = teema_bills(matter)
    return len(_new(user, matter, bills)), any(b["issues"] for b in bills)


@ai_teema.decider(SLUG, Helper.POSITIONS)
def decide(user: Any, matter: Any, key: str, decision: str, post: Any) -> str:
    """«Jäta kõrvale» one position of a bill this Teema follows."""
    found = any(
        fingerprint == key
        for bill in outcomes.bills_of(matter)
        for _issue, _position, fingerprint in _positions(latest(bill))
    )
    if not key or not found:
        raise Http404(NOT_HERE)
    if decision != "jata":
        raise DomainError(UNKNOWN)
    try:
        with transaction.atomic():
            held = FindingDecision.objects.select_for_update().filter(
                helper=Helper.POSITIONS, matter=matter, fingerprint=key
            )
            decided: dict[str, Any] = {
                "status": ProposalStatus.DISMISSED,
                "decided_by": user,
                "decided_at": timezone.now(),
            }
            if held.filter(status=ProposalStatus.DISMISSED).exists():
                raise DomainError(koda_said.ALREADY)
            # One confirmed while «Kinnita» was here can be set aside like any other.
            if not held.update(**decided):
                FindingDecision.objects.create(
                    helper=Helper.POSITIONS, matter=matter, fingerprint=key, **decided
                )
    except IntegrityError:
        raise DomainError(koda_said.ALREADY) from None
    return f"{ProposalStatus.DISMISSED.label}."


# -- Haldus → AI abilised -----------------------------------------------------------


@runner.panel(Helper.POSITIONS)
def panel() -> dict[str, Any]:
    switch = switches.switch_for(Helper.POSITIONS)
    picked = followed_bills(switch) if switch.pk is not None else []
    return {
        "template": "haldus/_ai_helper_positions.html",
        "bills": [{"bill": bill, "analysis": latest(bill)} for bill in picked],
    }
