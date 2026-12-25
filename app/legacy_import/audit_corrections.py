"""Corrections the data-correctness audit of 20.12.2026 found, as one act.

The audit (owner KO, read-only, 20.12) compared every archive letter and sent
opinion with its own file, with Lovable and with the Teema it stands on. The
owner approved the fixes on 21.12. Each kind goes through the service a person
would use on the page, so the history shows the same events:

* ``void`` — a sent opinion whose file is about another subject: «Registreeriti
  ekslikult» (`void_mistaken_registration`). The Postipoiss letter behind it
  stays on the Teema without an opinion (``letter: keep``), goes to background
  (``letter: background``), or there is none.
* ``move_letter`` — an applied letter that belongs to another Teema: its
  opinion is voided on the wrong Teema (unless the letter only joined an opinion
  that was already there) and the letter is filed on the right one the way
  «Vali teema» files it (`postipoiss.choose`).
* ``sent_dates`` — `Muuda` on a recorded opinion (`correct_sent_opinion`):
  only the date moves.
* ``received_dates`` — `Saabunud` (`set_matter_dates`).
* ``record_without_file`` — a letter applied to its Teema whose file nobody
  has (owner decision 21.12): Koda sent something, the content is unknown. The
  sent opinion is recorded on the letter's date with a short text file in place
  of the letter, saying exactly that, so the send counts and the gap shows.
* ``recipients`` — the addressee named outright (`set_recipients`).
* ``recipients_from_letters`` — every sent opinion with no addressee whose
  Postipoiss letter names one that resolves exactly, or through the reviewed
  ``aliases`` the file gives (raw spelling → organisation name).
* ``move_documents`` — a file that is about another subject (owner 22.12): the
  same bytes go to the Teema it belongs to, unless that Teema already holds
  them, and the copy leaves the wrong one (`remove_misfiled_document`). With no
  ``to`` the file only leaves. Rows run in the order given, after ``void``.
* ``lovable_errors`` — a value Lovable has wrong and Juristid keeps as received
  (owner, 22.12): noted beside the Teema (`LovableFieldError`). ``field`` is
  ``title`` (``wrong`` is the wrong words), ``legal_act`` or ``received``
  (``YYYY-MM-DD``). A value the Teema does not carry is refused.

**The list is data about real letters, so it is not in the repository** (the
repository is public). It is a JSON file on the host::

    {"void": [{"submission": "<uuid>", "reason": "...", "letter": "keep"}],
     "move_letter": [{"kirja_id": "...", "to": "2023_148", "reason": "..."}],
     "sent_dates": [{"submission": "<uuid>", "sent_on": "YYYY-MM-DD", "reason": "..."}],
     "received_dates": [{"teema": "2023_26", "received_on": "YYYY-MM-DD", "reason": "..."}],
     "record_without_file": [{"kirja_id": "..."}],
     "recipients": [{"submission": "<uuid>", "organisations": ["..."]}],
     "recipients_from_letters": {"aliases": {"MKM": "..."}},
     "move_documents": [{"document": "<uuid>", "to": "2024_170", "reason": "..."}],
     "lovable_errors": [{"teema": "...", "field": "title", "wrong": "...", "right": "..."}]}

All or nothing: one refused row and nothing is written.
"""

from __future__ import annotations

import datetime
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.db import transaction
from django.utils import timezone

from app.core.errors import DomainError

LETTER_CHOICES = {"keep", "background", "none"}


@dataclass
class AuditCorrectionReport:
    voided: list[str] = field(default_factory=list)
    moved: list[str] = field(default_factory=list)
    sent_dates: list[str] = field(default_factory=list)
    received_dates: list[str] = field(default_factory=list)
    recipients: list[str] = field(default_factory=list)
    without_file: list[str] = field(default_factory=list)
    documents: list[str] = field(default_factory=list)
    lovable_errors: list[str] = field(default_factory=list)
    recipients_from_letters: int = 0
    unresolved_letter_recipients: dict[str, int] = field(default_factory=dict)
    refused: list[str] = field(default_factory=list)

    def as_text(self) -> str:
        lines = [
            f"ekslikuks märgitud arvamusi: {len(self.voided)}",
            f"õigele teemale viidud kirju: {len(self.moved)}",
            f"parandatud saatmiskuupäevi: {len(self.sent_dates)}",
            f"parandatud saabumiskuupäevi: {len(self.received_dates)}",
            f"failita arvamusi: {len(self.without_file)}",
            f"valelt teemalt võetud faile: {len(self.documents)}",
            f"nimetatud saajaid: {len(self.recipients)}",
            f"kirjast võetud saajaid: {self.recipients_from_letters}",
            f"märgitud vigu Lovable'is: {len(self.lovable_errors)}",
            f"lahendamata kirja saajaid: {sum(self.unresolved_letter_recipients.values())}",
            f"keeldutud: {len(self.refused)}",
        ]
        for label, rows in (
            ("ekslik", self.voided),
            ("viidud", self.moved),
            ("saadetud", self.sent_dates),
            ("saabunud", self.received_dates),
            ("failita", self.without_file),
            ("fail", self.documents),
            ("saaja", self.recipients),
            ("viga Lovable'is", self.lovable_errors),
        ):
            lines += [f"  {label}: {row}" for row in rows]
        top = sorted(self.unresolved_letter_recipients.items(), key=lambda kv: -kv[1])[:40]
        lines += [f"  lahendamata {count:>3}  {raw}" for raw, count in top]
        lines += [f"  KEELDUTUD {row}" for row in self.refused]
        return "\n".join(lines)


def load_list(path: str | Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise DomainError("Parandusfail peab olema JSON-objekt.")
    known = {
        "void",
        "move_letter",
        "sent_dates",
        "received_dates",
        "record_without_file",
        "recipients",
        "recipients_from_letters",
        "move_documents",
        "lovable_errors",
    }
    unknown = set(data) - known
    if unknown:
        raise DomainError(f"Tundmatud võtmed parandusfailis: {sorted(unknown)}")
    return data


def _day(value: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(value)
    except (TypeError, ValueError):
        raise DomainError(f"Vigane kuupäev {value!r}.") from None


def _matter(reference: str) -> Any:
    from app.matters.enums import MatterDataClass
    from app.matters.models import Matter

    year, _, number = (reference or "").partition("_")
    if not (year.isdigit() and number.isdigit()):
        raise DomainError(f"Teema viide {reference!r} ei ole kujul aasta_number.")
    matter = (
        Matter.objects.filter(reference_year=int(year), reference_number=int(number))
        .exclude(data_class=MatterDataClass.TEST)
        .first()
    )
    if matter is None:
        raise DomainError(f"Teemat {reference} ei leitud.")
    return matter


def _submission(submission_id: str) -> Any:
    from app.submissions.models import Submission

    submission = Submission.objects.filter(pk=submission_id).select_related("matter").first()
    if submission is None:
        raise DomainError(f"Arvamust {submission_id} ei leitud.")
    return submission


def _ref(matter: Any) -> str:
    return f"{matter.reference_year}_{matter.reference_number}"


def _organisation(name: str) -> Any:
    from app.legacy_import.resolution import MappingTables, resolve_organisation
    from app.organisations.models import Organisation

    exact = list(Organisation.objects.filter(name__iexact=name.strip())[:2])
    if len(exact) == 1:
        return exact[0]
    resolution = resolve_organisation(name, MappingTables.empty())
    if resolution.value is None:
        raise DomainError(f"Asutust {name!r} ei leitud üheselt.")
    return resolution.value


def _addressees(submission: Any) -> list[Any]:
    from app.submissions.enums import RecipientRole

    return [
        row.organisation
        for row in submission.recipient_rows.filter(role=RecipientRole.ADDRESSEE).select_related(
            "organisation"
        )
    ]


def _detach_letter(pairing: Any, *, how: str, note: str, actor: Any) -> None:
    from app.legacy_import.opinion_binary import OpinionArchiveMatterLink
    from app.legacy_import.postipoiss_models import PairingState

    old_matter = pairing.matter
    pairing.submission = None
    pairing.decided_by = actor
    pairing.decided_at = timezone.now()
    pairing.note = (f"{pairing.note}\n{note}" if pairing.note else note)[:2000]
    if how == "background":
        OpinionArchiveMatterLink.objects.filter(
            matter=old_matter,
            binary__in=[f.binary_id for f in pairing.letter.files.all()],
            note=f"Postipoiss {pairing.letter.kirja_id}",
        ).delete()
        pairing.state = PairingState.BACKGROUND
        pairing.matter = None
        pairing.joined_existing = False
    pairing.save(
        update_fields=[
            "submission",
            "state",
            "matter",
            "joined_existing",
            "decided_by",
            "decided_at",
            "note",
            "updated_at",
        ]
    )


def _void(row: dict[str, Any], actor: Any, report: AuditCorrectionReport) -> None:
    from app.legacy_import.postipoiss_models import PostipoissPairing
    from app.submissions.services import void_mistaken_registration

    submission = _submission(row.get("submission", ""))
    reason = (row.get("reason") or "").strip()
    how = row.get("letter", "keep")
    if not reason:
        raise DomainError(f"{submission.pk}: põhjus puudub.")
    if how not in LETTER_CHOICES:
        raise DomainError(f"{submission.pk}: letter peab olema {sorted(LETTER_CHOICES)}.")
    pairings = list(
        PostipoissPairing.objects.filter(submission=submission).select_related("letter", "matter")
    )
    if how == "none" and pairings:
        raise DomainError(
            f"{submission.pk}: arvamuse taga on Postipoisi kiri; vali keep või background."
        )
    void_mistaken_registration(submission=submission, actor=actor, reason=reason)
    for pairing in pairings:
        _detach_letter(pairing, how=how, note=f"Audit 21.12: {reason}", actor=actor)
    report.voided.append(f"{_ref(submission.matter)} {submission.pk}")


def _move(row: dict[str, Any], actor: Any, report: AuditCorrectionReport) -> None:
    from app.legacy_import import postipoiss
    from app.legacy_import.opinion_binary import OpinionArchiveMatterLink
    from app.legacy_import.postipoiss_models import PairingState, PostipoissPairing
    from app.submissions.enums import SubmissionStatus
    from app.submissions.services import void_mistaken_registration

    kirja_id = (row.get("kirja_id") or "").strip()
    reason = (row.get("reason") or "").strip()
    pairing = (
        PostipoissPairing.objects.select_related("letter", "matter", "submission")
        .filter(letter__kirja_id=kirja_id)
        .first()
    )
    if pairing is None:
        raise DomainError(f"Kirja {kirja_id} ei leitud.")
    if pairing.state != PairingState.APPLIED:
        raise DomainError(f"{kirja_id}: kiri ei ole teemaga seotud; kasuta «Vali teema».")
    if not reason:
        raise DomainError(f"{kirja_id}: põhjus puudub.")
    target = _matter(row.get("to", ""))
    old = pairing.matter
    if old is None:
        raise DomainError(f"{kirja_id}: kirjal pole teemat.")
    if old.pk == target.pk:
        raise DomainError(f"{kirja_id}: kiri on juba teemal {_ref(target)}.")
    submission = pairing.submission
    if (
        submission is not None
        and not pairing.joined_existing
        and submission.status == SubmissionStatus.SENT
    ):
        void_mistaken_registration(submission=submission, actor=actor, reason=reason)
    OpinionArchiveMatterLink.objects.filter(
        matter=old,
        binary__in=[f.binary_id for f in pairing.letter.files.all()],
        note=f"Postipoiss {kirja_id}",
    ).delete()
    pairing.state = PairingState.PENDING
    pairing.matter = None
    pairing.submission = None
    pairing.joined_existing = False
    pairing.note = (
        f"{pairing.note}\nAudit 21.12: {reason}" if pairing.note else f"Audit 21.12: {reason}"
    )[:2000]
    pairing.save(
        update_fields=["state", "matter", "submission", "joined_existing", "note", "updated_at"]
    )
    postipoiss.choose(pairing, actor=actor, reference=_ref(target))
    report.moved.append(f"{kirja_id} {_ref(old)} -> {_ref(target)}")


def _sent_date(row: dict[str, Any], actor: Any, report: AuditCorrectionReport) -> None:
    from app.submissions.services import correct_sent_opinion

    submission = _submission(row.get("submission", ""))
    day = _day(row.get("sent_on", ""))
    if submission.sent_at is None:
        raise DomainError(f"{submission.pk}: arvamus ei ole saadetud.")
    before = timezone.localdate(submission.sent_at)
    if before == day:
        raise DomainError(f"{submission.pk}: kuupäev on juba {day}.")
    sent_at = timezone.make_aware(datetime.datetime.combine(day, datetime.time(0, 0)))
    correct_sent_opinion(
        submission=submission,
        sent_at=sent_at,
        sent_at_precision=submission.sent_at_precision,
        summary=submission.summary,
        kind=submission.kind,
        actor=actor,
    )
    report.sent_dates.append(f"{_ref(submission.matter)} {before} -> {day}")


def _received_date(row: dict[str, Any], actor: Any, report: AuditCorrectionReport) -> None:
    from app.matters.matter_edit_services import set_matter_dates

    matter = _matter(row.get("teema", ""))
    day = _day(row.get("received_on", ""))
    before = matter.received_date
    if before == day:
        raise DomainError(f"{_ref(matter)}: saabumiskuupäev on juba {day}.")
    set_matter_dates(matter=matter, received_date=day, actor=actor)
    report.received_dates.append(f"{_ref(matter)} {before} -> {day}")


#: How the source identifier of such a text file ends: «Mida koda ütles» does not ask about
#: an opinion that has nothing but this file (`ai_helpers.koda_said.eligible`).
MISSING_FILE_MARK = ":fail-puudub"

MISSING_FILE_TEXT = """Koja arvamus: fail puudub

Postipoisi kiri: {kirja_id}
Kuupäev: {day}
Saaja: {recipient}
Pealkiri: {title}

Kiri on Postipoisis registreeritud, aga selle faili ei ole Postipoisis ega
Juristides. Arvamus saadeti; selle sisu ei ole teada.
"""


def _record_without_file(row: dict[str, Any], actor: Any, report: AuditCorrectionReport) -> None:
    from app.documents.enums import DocumentRole
    from app.documents.services import add_evidence_version, create_document
    from app.legacy_import.postipoiss import (
        SOURCE_PREFIX,
        _attach_to_answer,
        _same_act,
        _sent_on,
    )
    from app.legacy_import.postipoiss_models import PairingState, PostipoissPairing
    from app.matters.locks import lock_matter_for_evidence_integrity
    from app.submissions.enums import SentAtPrecision, SubmissionKind, SubmissionStatus
    from app.submissions.models import Submission

    kirja_id = (row.get("kirja_id") or "").strip()
    pairing = (
        PostipoissPairing.objects.select_for_update(of=("self",))
        .select_related("letter", "matter")
        .filter(letter__kirja_id=kirja_id)
        .first()
    )
    if pairing is None:
        raise DomainError(f"Kirja {kirja_id} ei leitud.")
    letter = pairing.letter
    if pairing.state != PairingState.APPLIED or pairing.matter is None:
        raise DomainError(f"{kirja_id}: kiri ei ole teemaga seotud.")
    if pairing.submission_id is not None:
        raise DomainError(f"{kirja_id}: kirjal on juba arvamus.")
    if letter.files.exists():
        raise DomainError(f"{kirja_id}: kirjal on fail; kasuta complete-applied.")
    day = _sent_on(letter)
    if day is None:
        raise DomainError(f"{kirja_id}: kirjal pole kuupäeva.")
    matter = lock_matter_for_evidence_integrity(pairing.matter.pk)
    if _same_act(matter, day) is not None:
        raise DomainError(f"{kirja_id}: teemal on samal ajal saadetud arvamus juba olemas.")
    title = (letter.title or f"Postipoisi kiri {kirja_id}").strip()[:400]
    content = MISSING_FILE_TEXT.format(
        kirja_id=kirja_id,
        day=day.strftime("%d.%m.%Y"),
        recipient=letter.recipient.strip() or "-",
        title=title,
    ).encode("utf-8")
    document = create_document(
        matter=matter,
        title=title,
        role=DocumentRole.KODA_SUBMISSION_FINAL,
        created_by=actor,
        provenance_note=f"Postipoiss · {kirja_id} · fail puudub",
    )
    version = add_evidence_version(
        document=document,
        content=content,
        original_filename=f"{kirja_id} fail puudub.txt",
        mime_type="text/plain",
        uploaded_by=actor,
        acquired_at=timezone.now(),
        source_identifier=f"{SOURCE_PREFIX}:{kirja_id}{MISSING_FILE_MARK}",
    )
    submission = Submission.objects.create(
        matter=matter,
        kind=SubmissionKind.FORMAL_OPINION,
        title=title,
        status=SubmissionStatus.SENT,
        sent_at=timezone.make_aware(datetime.datetime.combine(day, datetime.time(0, 0))),
        sent_at_precision=SentAtPrecision.DATE,
        final_version=version,
        created_by=actor,
        channel="Postipoiss",
        reference=kirja_id[:200],
        notes=f"Postipoiss {kirja_id}: kirja faili ei ole; arvamus saadeti, sisu ei ole teada "
        "(andmeaudit, omaniku otsus 21.12.2026).",
    )
    _attach_to_answer(matter, submission, actor=actor)
    pairing.submission = submission
    pairing.save(update_fields=["submission", "updated_at"])
    report.without_file.append(f"{kirja_id} {_ref(matter)} {day}")


def _recipient(row: dict[str, Any], actor: Any, report: AuditCorrectionReport) -> None:
    from app.submissions.services import _for_information_of, set_recipients

    submission = _submission(row.get("submission", ""))
    names = row.get("organisations") or [row.get("organisation", "")]
    organisations = [_organisation(name) for name in names]
    keys = {o.pk for o in organisations}
    before = ", ".join(o.name for o in _addressees(submission)) or "-"
    set_recipients(
        submission=submission,
        addressees=organisations,
        for_information=[o for o in _for_information_of(submission) if o.pk not in keys],
        actor=actor,
    )
    after = ", ".join(o.name for o in organisations)
    report.recipients.append(f"{_ref(submission.matter)} {before} -> {after}")


MOVED_PREFIX = "teisaldatud"


def _move_document(row: dict[str, Any], actor: Any, report: AuditCorrectionReport) -> None:
    from app.documents.models import Document
    from app.documents.services import (
        add_evidence_version,
        create_document,
        evidence_storage,
        remove_misfiled_document,
    )
    from app.matters.locks import lock_matter_for_evidence_integrity

    document_id = row.get("document", "")
    document = (
        Document.objects.filter(pk=document_id).select_related("matter", "current_version").first()
    )
    if document is None:
        raise DomainError(f"Faili {document_id} ei leitud.")
    source = document.matter
    target = _matter(row["to"]) if row.get("to") else None
    version = document.current_version
    if target is not None:
        if target.pk == source.pk:
            raise DomainError(f"{document_id}: fail on juba teemal {_ref(target)}.")
        if version is None or document.versions.count() != 1:
            raise DomainError(f"{document_id}: viia saab ainult ühe versiooniga faili.")
    # Taken off first: a refusal must come before any bytes are written.
    remove_misfiled_document(
        document=document,
        reason=(row.get("reason") or ""),
        moved_to=_ref(target) if target is not None else "",
        actor=actor,
    )
    outcome = "eemaldatud"
    if target is not None and version is not None:
        lock_matter_for_evidence_integrity(target.pk)
        if Document.objects.filter(
            matter=target, removed_at__isnull=True, current_version__sha256=version.sha256
        ).exists():
            outcome = f"{_ref(target)} (oli seal juba olemas)"
        else:
            with evidence_storage().open(version.storage_key, "rb") as handle:
                content = handle.read()
            copy = create_document(
                matter=target,
                title=document.title,
                role=document.role,
                created_by=actor,
                visibility_override=document.visibility_override,
                provenance_note=f"Teemalt {_ref(source)}. {document.provenance_note}".strip(),
            )
            add_evidence_version(
                document=copy,
                content=content,
                original_filename=version.original_filename,
                mime_type=version.mime_type,
                uploaded_by=actor,
                expected_sha256=version.sha256,
                acquired_at=version.acquired_at,
                source_identifier=f"{MOVED_PREFIX}:{document.pk}",
            )
            outcome = _ref(target)
    report.documents.append(f"{_ref(source)} -> {outcome}: {document.title[:80]}")


def _lovable_error(row: dict[str, Any], actor: Any, report: AuditCorrectionReport) -> None:
    from app.legacy_import.lovable_errors import still_wrong
    from app.legacy_import.lovable_sync_models import LovableErrorField, LovableFieldError

    matter = _matter(row.get("teema", ""))
    kind = row.get("field", "")
    wrong = (row.get("wrong") or "").strip()
    right = (row.get("right") or "").strip()
    if kind not in LovableErrorField.values:
        raise DomainError(f"{_ref(matter)}: field peab olema {LovableErrorField.values}.")
    if not wrong or not right or wrong == right:
        raise DomainError(f"{_ref(matter)}: vale ja õige väärtus peavad olema antud ja erinevad.")
    if kind == LovableErrorField.RECEIVED:
        wrong, right = _day(wrong).isoformat(), _day(right).isoformat()
    if not still_wrong(matter, kind, wrong):
        raise DomainError(f"{_ref(matter)}: teemal ei ole praegu väärtust {wrong!r}.")
    LovableFieldError.objects.update_or_create(
        matter=matter, field=kind, wrong=wrong, defaults={"right": right}
    )
    report.lovable_errors.append(f"{_ref(matter)} {kind}")


def _recipients_from_letters(
    spec: dict[str, Any], actor: Any, report: AuditCorrectionReport
) -> None:
    from app.legacy_import.postipoiss_models import PairingState, PostipoissPairing
    from app.legacy_import.resolution import MappingTables, resolve_organisation
    from app.submissions.enums import RecipientRole, SubmissionStatus
    from app.submissions.services import _for_information_of, set_recipients

    aliases = {
        (raw or "").strip().casefold(): _organisation(name)
        for raw, name in (spec.get("aliases") or {}).items()
    }
    pairings = (
        PostipoissPairing.objects.filter(
            state=PairingState.APPLIED,
            submission__status=SubmissionStatus.SENT,
        )
        .exclude(submission__recipient_rows__role=RecipientRole.ADDRESSEE)
        .select_related("letter", "submission")
        .order_by("letter__year", "letter__register_row")
    )
    seen: set[Any] = set()
    for pairing in pairings:
        submission = pairing.submission
        if submission is None or submission.pk in seen:
            continue
        raw = (pairing.letter.recipient or "").strip()
        if not raw:
            continue
        organisation = aliases.get(raw.casefold())
        if organisation is None:
            organisation = resolve_organisation(raw, MappingTables.empty()).value
        if organisation is None:
            report.unresolved_letter_recipients[raw] = (
                report.unresolved_letter_recipients.get(raw, 0) + 1
            )
            continue
        seen.add(submission.pk)
        set_recipients(
            submission=submission,
            addressees=[organisation],
            for_information=[o for o in _for_information_of(submission) if o.pk != organisation.pk],
            actor=actor,
        )
        report.recipients_from_letters += 1


def apply(data: dict[str, Any], *, actor: Any, write: bool) -> AuditCorrectionReport:
    """Every row, in this order, in one transaction; rolled back unless ``write``."""
    from django.db.models import Q

    from app.documents.models import DocumentVersion
    from app.legacy_import.postipoiss import SOURCE_PREFIX, _discard_rehearsal_bytes

    report = AuditCorrectionReport()
    started = timezone.now()
    written_keys: list[str] = []
    steps = (
        ("void", _void),
        ("move_letter", _move),
        ("sent_dates", _sent_date),
        ("received_dates", _received_date),
        ("record_without_file", _record_without_file),
        ("recipients", _recipient),
        ("move_documents", _move_document),
        ("lovable_errors", _lovable_error),
    )
    with transaction.atomic():
        sid = transaction.savepoint()
        for key, step in steps:
            for row in data.get(key) or []:
                try:
                    with transaction.atomic():
                        step(row, actor, report)
                except DomainError as refusal:
                    report.refused.append(f"{key}: {refusal}")
        if data.get("recipients_from_letters") is not None:
            try:
                with transaction.atomic():
                    _recipients_from_letters(data["recipients_from_letters"], actor, report)
            except DomainError as refusal:
                report.refused.append(f"recipients_from_letters: {refusal}")
        if write and not report.refused:
            transaction.savepoint_commit(sid)
        else:
            written_keys = list(
                DocumentVersion.objects.filter(
                    Q(source_identifier__startswith=f"{SOURCE_PREFIX}:")
                    | Q(source_identifier__startswith=f"{MOVED_PREFIX}:"),
                    created_at__gte=started,
                ).values_list("storage_key", flat=True)
            )
            transaction.savepoint_rollback(sid)
    if written_keys:
        _discard_rehearsal_bytes(written_keys)
    return report
