"""Loading Postipoiss letters, and pairing each with its Teema (docs/adr/0216).

Three operations and one rule.

**Load** stores a sealed package — letters, their files, and the Teema the
offline matching proposed — and decides nothing. A letter whose proposed Teema
this database does not have keeps the proposal as text and waits like any other.

**Apply** turns a pairing into what a Teema shows: the files linked as archive
letters of that Teema and, where the letter has its file and a date, a sent
`Koja arvamus` dated with the letter's own date. It goes through the opinion
archive's evidence path — the Matter lock, the existing version when the Teema
already holds these exact bytes, `create_document` + `add_evidence_version`
otherwise — so nothing here is a second way of filing evidence.

**Decide** is a lawyer accepting the proposal, choosing another Teema, or
leaving the letter as background. Every decision names its person.

**The seven-day rule** (owner, 2026-11-17): a Teema that already holds a sent
opinion within seven days of the letter is the same act. The letter is attached
to it rather than written as a second opinion, and Statistika counts it once.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from app.core.errors import DomainError
from app.core.request_params import digits_or_none
from app.legacy_import.opinion_binary import OpinionArchiveBinary, OpinionArchiveMatterLink
from app.legacy_import.opinion_enums import ArchiveLinkBasis
from app.legacy_import.postipoiss_corrections import Corrections, load_corrections
from app.legacy_import.postipoiss_models import (
    PairingBasis,
    PairingState,
    PairingTier,
    PostipoissLetter,
    PostipoissLetterFile,
    PostipoissPairing,
)
from app.legacy_import.postipoiss_removed import REMOVED_KIRJA_IDS

#: The same window Statistika uses to treat two records as one opinion.
SAME_ACT_DAYS = 7
#: Tiers the automatic phase may apply. Calibrated in docs/adr/0216 §3.
AUTOMATIC_TIERS = frozenset({PairingTier.A})
MANIFEST = "manifest.json"
SOURCE_PREFIX = "postipoiss"
_MIME_BY_SUFFIX = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".rtf": "application/rtf",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".jpg": "image/jpeg",
    ".png": "image/png",
}


# ---------------------------------------------------------------------------
# The package
# ---------------------------------------------------------------------------


@dataclass
class Package:
    root: Path
    sha256: str
    letters: list[dict[str, Any]]


def read_package(root: str | Path, *, expected_sha256: str = "") -> Package:
    """The manifest, its digest, and a refusal if it is not the reviewed one."""
    base = Path(root)
    path = base / MANIFEST
    if not path.is_file():
        raise DomainError(f"Paketis puudub {MANIFEST}.")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 and digest != expected_sha256:
        raise DomainError(f"Pakett ei ole ülevaadatud pakett ({digest[:12]}…).")
    data = json.loads(raw.decode("utf-8"))
    letters = list(data.get("letters") or [])
    if not letters:
        raise DomainError("Paketis ei ole ühtegi kirja.")
    return Package(root=base, sha256=digest, letters=letters)


def _reference(text: str) -> tuple[int, int] | None:
    # ASCII digits only: «²» passes `isdigit()` and raises in `int()`.
    numbers = [digits_or_none(part) for part in (text or "").strip().split("_")]
    if len(numbers) != 2 or numbers[0] is None or numbers[1] is None:
        return None
    return numbers[0], numbers[1]


def _matters_by_reference(references: Iterable[str]) -> dict[str, Any]:
    from app.matters.models import Matter

    wanted = {ref: pair for ref in references if (pair := _reference(ref))}
    if not wanted:
        return {}
    query = Q()
    for year, number in wanted.values():
        query |= Q(reference_year=year, reference_number=number)
    found = {
        (matter.reference_year, matter.reference_number): matter
        for matter in Matter.objects.filter(query)
    }
    return {ref: found[pair] for ref, pair in wanted.items() if pair in found}


@dataclass
class LoadReport:
    package_sha256: str = ""
    letters_created: int = 0
    letters_already: int = 0
    #: Files for a letter loaded earlier without one (Postipoiss gained the
    #: attachment later, e.g. V2026-0164 on 30.11). Its own pairing is not
    #: touched here; `complete_applied` finishes an applied one.
    files_added_later: int = 0
    files_created: int = 0
    binaries_created: int = 0
    binaries_reused: int = 0
    proposals_resolved: int = 0
    proposals_unresolved: int = 0
    by_tier: dict[str, int] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    #: Archive search rows the load wrote for its files (docs/adr/0041).
    search_rows_written: int = 0
    #: Letters not loaded: the owner removed them, or they are service letters
    #: (kinnituskiri, liikmelisuse tõend, ATA), which are not legal work (9.12).
    skipped_removed: int = 0
    skipped_service: list[str] = field(default_factory=list)
    #: Letters whose text names another Kirja ID's number or year in its own
    #: heading — a row carrying another letter's file (20.12.2026). Loaded
    #: anyway: most are typos in the letter, and a person decides.
    number_mismatches: list[str] = field(default_factory=list)

    def as_text(self) -> str:
        tiers = ", ".join(f"{k}={v}" for k, v in sorted(self.by_tier.items()))
        lines = [
            f"pakett {self.package_sha256}",
            f"kirjad: uued {self.letters_created}, juba olemas {self.letters_already}",
            f"failid varem failita kirjadele: {self.files_added_later}",
            f"failid: uued {self.files_created}; baidid uued {self.binaries_created}, "
            f"taaskasutatud {self.binaries_reused}",
            f"ettepanekud: teema leitud {self.proposals_resolved}, "
            f"teemat pole {self.proposals_unresolved}",
            f"arhiiviotsingu read: {self.search_rows_written}",
            f"kindlus: {tiers}",
            f"vahele jäetud: eemaldatud {self.skipped_removed}, "
            f"teenuskirjad {len(self.skipped_service)}",
        ]
        lines += [f"teenuskiri, ei laeta: {item}" for item in self.skipped_service]
        lines += [f"KONTROLLI: {item}" for item in self.number_mismatches]
        lines += [f"PROBLEEM: {problem}" for problem in self.problems]
        return "\n".join(lines)


def _date(value: Any) -> datetime.date | None:
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _store_files(
    letter: PostipoissLetter,
    files: list[tuple[dict[str, Any], str, bytes]],
    package: Package,
    storage: Any,
    report: LoadReport,
    touched: set[Any],
) -> None:
    """File a letter's bytes as archive binaries, bytes before rows."""
    from app.legacy_import.opinion_materialize import storage_key_for

    for ordinal, (spec, sha, data) in enumerate(files):
        binary = OpinionArchiveBinary.objects.filter(sha256=sha).first()
        if binary is None:
            key = storage_key_for(sha)
            if not storage.exists(key):
                # Bytes before the row, as the archive does it.
                storage.save(key, ContentFile(data))
            filename = str(spec.get("filename") or sha)[:255]
            binary = OpinionArchiveBinary.objects.create(
                sha256=sha,
                size_bytes=len(data),
                mime_type=_MIME_BY_SUFFIX.get(
                    Path(filename).suffix.lower(), "application/octet-stream"
                ),
                storage_key=key,
                source_archive_sha256=package.sha256,
                materialized_at=timezone.now(),
            )
            report.binaries_created += 1
        else:
            report.binaries_reused += 1
        touched.add(binary.pk)
        PostipoissLetterFile.objects.get_or_create(
            letter=letter,
            binary=binary,
            defaults={
                "filename": str(spec.get("filename") or sha)[:255],
                "ordinal": ordinal,
            },
        )
        report.files_created += 1


#: A letter's own heading: «Meie 10.01.2025 nr 4/2».
_OWN_NUMBER = re.compile(r"Meie\s*\d{1,2}\.\d{1,2}\.(\d{4})\s*nr\s*4\s*/\s*(\d{1,4})(?!\d)")
_KIRJA_NUMBER = re.compile(r"^V(\d{4})-(?:row)?0*(\d+)$")


def number_mismatch(kirja_id: str, body: str) -> str:
    """Why this letter's text looks like another letter's, or ``""``.

    The file's heading says which letter it is. Another number, or a year that
    is not the Kirja ID's year and not the one before it (a January letter dated
    by habit), is worth a person's look. In the whole register (20.12.2026) that
    is about two dozen letters: four carried another letter's file, the rest a typo.
    """
    own = _KIRJA_NUMBER.match(kirja_id.strip())
    if own is None:
        # «Vaaaa-nnnn (in yyyy list, row n)»: a number found in another year's
        # list. REG-PUUDUB-… rows have no number at all and are not flagged.
        return f"{kirja_id}: number teise aasta nimekirjas" if "(" in kirja_id else ""
    found = _OWN_NUMBER.search(body or "")
    if found is None:
        return ""
    year, number = int(found.group(1)), int(found.group(2))
    own_year, own_number = int(own.group(1)), int(own.group(2))
    if number != own_number or year not in (own_year, own_year - 1):
        return f"{kirja_id}: tekstis on «{found.group(1)} nr 4/{number}»"
    return ""


def load(package: Package, *, write: bool, corrections: Corrections | None = None) -> LoadReport:
    """Store the package's letters, files and proposals. Idempotent; decides nothing.

    With ``write=False`` every check runs and nothing is stored, so the report a
    reviewer reads is the report the real load will print.

    Per-row archive reindexing is suspended for the load: the letters' own
    signals (`opinion_search_signals`, 9.12) would refresh each file as it is
    filed, and the load owes — and reports — one bounded refresh at the end.
    """
    from app.legacy_import.opinion_search import suspend_archive_indexing

    with suspend_archive_indexing():
        return _load(package, write=write, corrections=corrections)


def _load(package: Package, *, write: bool, corrections: Corrections | None) -> LoadReport:
    from app.documents.services import evidence_storage

    report = LoadReport(package_sha256=package.sha256)
    existing = set(
        PostipoissLetter.objects.filter(
            kirja_id__in=[str(row.get("kirja_id")) for row in package.letters]
        ).values_list("kirja_id", flat=True)
    )
    matters = _matters_by_reference(
        str((row.get("suggestion") or {}).get("reference") or "") for row in package.letters
    )
    storage = evidence_storage()
    removed = REMOVED_KIRJA_IDS
    corrections = corrections if corrections is not None else load_corrections()
    renamed_from = corrections.renamed_from
    seen_ids: set[str] = set()
    #: Every archive file this load stored or reused: their search rows are
    #: refreshed at the end (QA26-OPS-03 — 831 files once stayed unfindable).
    touched: set[Any] = set()
    for row in package.letters:
        kirja_id = str(row.get("kirja_id") or "").strip()
        title = str(row.get("title") or "").strip()
        if not kirja_id or not title:
            report.problems.append("kiri ilma ID või pealkirjata")
            continue
        if kirja_id in seen_ids:
            report.problems.append(f"{kirja_id}: paketis kaks korda")
            continue
        seen_ids.add(kirja_id)
        if kirja_id in removed or kirja_id in renamed_from:
            report.skipped_removed += 1
            continue
        mismatch = number_mismatch(kirja_id, str(row.get("body") or ""))
        if mismatch:
            report.number_mismatches.append(mismatch)
        if kirja_id not in existing and is_service_letter(title):
            report.skipped_service.append(f"{kirja_id} {title[:60]}")
            continue
        suggestion = row.get("suggestion") or {}
        tier = str(suggestion.get("tier") or "F")
        if tier not in PairingTier.values:
            report.problems.append(f"{kirja_id}: tundmatu kindlus {tier!r}")
            continue
        report.by_tier[tier] = report.by_tier.get(tier, 0) + 1
        reference = str(suggestion.get("reference") or "")
        matter = matters.get(reference)
        if reference:
            if matter is None:
                report.proposals_unresolved += 1
            else:
                report.proposals_resolved += 1
        files = []
        for spec in row.get("files") or []:
            sha = str(spec.get("sha256") or "").lower()
            if corrections.is_wrong_file(kirja_id, sha):
                # Another letter's file, taken off this one (postipoiss_corrections).
                continue
            source = package.root / "files" / sha
            if len(sha) != 64 or not source.is_file():
                report.problems.append(f"{kirja_id}: fail {sha[:12]}… puudub paketist")
                continue
            data = source.read_bytes()
            if hashlib.sha256(data).hexdigest() != sha:
                report.problems.append(f"{kirja_id}: fail {sha[:12]}… ei vasta räsile")
                continue
            files.append((spec, sha, data))
        if kirja_id in existing:
            report.letters_already += 1
            earlier = PostipoissLetter.objects.get(kirja_id=kirja_id)
            if files and not earlier.files.exists():
                if write:
                    with transaction.atomic():
                        _store_files(earlier, files, package, storage, report, touched)
                report.files_added_later += len(files)
            continue
        if not write:
            report.letters_created += 1
            report.files_created += len(files)
            continue
        with transaction.atomic():
            letter = PostipoissLetter.objects.create(
                kirja_id=kirja_id,
                year=int(row.get("year") or 0),
                register_row=row.get("register_row") or None,
                registered_on=_date(row.get("registered_on")),
                letter_date=_date(row.get("letter_date")),
                title=title[:500],
                recipient=str(row.get("recipient") or "")[:400],
                department=str(row.get("department") or "")[:200],
                file_source=str(row.get("file_source") or "")[:80],
                body=str(row.get("body") or ""),
                package_sha256=package.sha256,
            )
            _store_files(letter, files, package, storage, report, touched)
            PostipoissPairing.objects.create(
                letter=letter,
                tier=tier,
                signals=[str(s)[:80] for s in suggestion.get("signals") or []][:20],
                suggested_reference=reference[:20],
                suggested_matter=matter,
            )
        report.letters_created += 1
    if write and touched:
        # The archive's search projection is written from canon, not by the
        # rows' own signals here: the bounded refresh a bulk writer owes
        # (docs/adr/0041, `opinion_search.refresh_archive_binaries`).
        from app.legacy_import.opinion_search import refresh_archive_binaries

        report.search_rows_written = refresh_archive_binaries(touched)
    return report


# ---------------------------------------------------------------------------
# Letters that are not legal work (owner, 9.12.2026)
# ---------------------------------------------------------------------------

#: Service letters the Chamber registers in Postipoiss beside its opinions:
#: confirmations for embassies and customs, membership certificates, ATA
#: carnet correspondence. Matched at the start of the title only, so an opinion
#: that merely mentions a certificate is never caught. The other removed
#: classes (grant contracts, sponsorship, Koda's own administration,
#: nominations) are held by Kirja ID in `postipoiss_removed`, not by a
#: title rule: their wording overlaps real opinions too much to guess.
SERVICE_LETTER = re.compile(
    r"^\s*(kinnituskiri|letter of confirmation|confirmation letter|liikmelisuse tõend"
    r"|membership certificate|ATA\b)",
    re.IGNORECASE,
)


def is_service_letter(title: str) -> bool:
    match = SERVICE_LETTER.match(title or "")
    if match is None:
        return False
    # «ATA» is an acronym and is matched in capitals only.
    return match.group(1).lower() != "ata" or match.group(1) == "ATA"


@dataclass
class RemoveReport:
    letters_removed: list[str] = field(default_factory=list)
    files_removed: int = 0
    binaries_removed: int = 0
    bytes_removed: int = 0
    refused: list[str] = field(default_factory=list)
    already_removed: list[str] = field(default_factory=list)
    not_listed: list[str] = field(default_factory=list)

    def as_text(self) -> str:
        lines = [
            f"kirju eemaldatud: {len(self.letters_removed)}",
            f"faile eemaldatud: {self.files_removed}; arhiivibaite {self.binaries_removed}, "
            f"salvestatud objekte {self.bytes_removed}",
            f"juba eemaldatud: {len(self.already_removed)}",
        ]
        lines += [f"EEMALDATUD: {item}" for item in self.letters_removed]
        lines += [f"KEELDUTUD: {item}" for item in self.refused]
        lines += [f"EI OLE NIMEKIRJAS (postipoiss_removed): {item}" for item in self.not_listed]
        return "\n".join(lines)


def _removal_refusal(letter: PostipoissLetter) -> str:
    """Why this letter may not be removed, or "" when nothing else holds it."""
    from app.legacy_import.opinion_archive import OpinionArchiveItem
    from app.related_materials.models import (
        MatterBackgroundMaterial,
        RelatedSuggestionDismissal,
    )

    pairing = PostipoissPairing.objects.filter(letter=letter).first()
    if pairing is not None and (
        pairing.state == PairingState.APPLIED
        or pairing.matter_id is not None
        or pairing.submission_id is not None
    ):
        return "kiri on teemaga seotud"
    binary_ids = list(letter.files.values_list("binary_id", flat=True))
    if (
        PostipoissLetterFile.objects.filter(binary_id__in=binary_ids)
        .exclude(letter=letter)
        .exists()
    ):
        return "sama fail on ka teise kirja juures"
    if OpinionArchiveItem.objects.filter(binary_id__in=binary_ids).exists():
        return "fail on ka arvamuste arhiivis"
    if OpinionArchiveMatterLink.objects.filter(binary_id__in=binary_ids).exists():
        return "fail on teemaga seotud"
    if MatterBackgroundMaterial.objects.filter(archive_binary_id__in=binary_ids).exists():
        return "fail on teema taustamaterjal"
    if RelatedSuggestionDismissal.objects.filter(
        candidate_archive_binary_id__in=binary_ids
    ).exists():
        return "failil on soovituse tagasilükkamine"
    return ""


def remove_letters(kirja_ids: Iterable[str], *, write: bool) -> RemoveReport:
    """Delete these letters, their files, archive bytes and search rows.

    Only numbers in `REMOVED_KIRJA_IDS` may be removed: the list in code is what
    keeps them out of every later load, so a number missing from it would come
    back with the next package. A number already gone is reported, not an error.
    All or nothing: if any listed letter is refused, nothing is removed, so a
    list that turns out to hold a real opinion stops whole rather than half
    done. The stored objects are deleted only after the transaction commits,
    because bytes cannot be rolled back. ``write=False`` runs every check and
    the deletes, then rolls back and keeps the bytes.
    """
    from app.legacy_import.opinion_search import suspend_archive_indexing

    with suspend_archive_indexing():
        return _remove_letters(kirja_ids, write=write)


def _remove_letters(kirja_ids: Iterable[str], *, write: bool) -> RemoveReport:
    from app.documents.models import DocumentVersion
    from app.documents.services import _discard_stored_object, evidence_storage
    from app.legacy_import.opinion_binary import OpinionArchiveText
    from app.legacy_import.opinion_search_models import OpinionArchiveSearchDocument

    report = RemoveReport()
    keys: list[str] = []
    wanted = [kirja_id.strip() for kirja_id in kirja_ids if kirja_id.strip()]
    report.not_listed = [kirja_id for kirja_id in wanted if kirja_id not in REMOVED_KIRJA_IDS]
    if report.not_listed:
        return report
    with transaction.atomic():
        sid = transaction.savepoint()
        letters = {
            letter.kirja_id: letter
            for letter in PostipoissLetter.objects.select_for_update().filter(kirja_id__in=wanted)
        }
        for kirja_id in wanted:
            letter = letters.get(kirja_id)
            if letter is None:
                # Listed and absent: removed by an earlier run.
                report.already_removed.append(kirja_id)
                continue
            refusal = _removal_refusal(letter)
            if refusal:
                report.refused.append(f"{kirja_id}: {refusal}")
        if report.refused:
            transaction.savepoint_rollback(sid)
            return report
        for kirja_id in wanted:
            letter = letters.get(kirja_id)
            if letter is None:
                continue
            binaries = list(
                OpinionArchiveBinary.objects.filter(postipoiss_files__letter=letter).distinct()
            )
            files = letter.files.count()
            letter.files.all().delete()
            for binary in binaries:
                OpinionArchiveSearchDocument.objects.filter(binary=binary).delete()
                OpinionArchiveText.objects.filter(binary=binary).delete()
                keys.append(binary.storage_key)
                binary.delete()
            PostipoissPairing.objects.filter(letter=letter).delete()
            letter.delete()
            report.letters_removed.append(f"{kirja_id} {letter.title[:70]}")
            report.files_removed += files
            report.binaries_removed += len(binaries)
        if not write:
            transaction.savepoint_rollback(sid)
            return report
    storage = evidence_storage()
    for key in keys:
        if (
            not OpinionArchiveBinary.objects.filter(storage_key=key).exists()
            and not DocumentVersion.objects.filter(storage_key=key).exists()
        ):
            _discard_stored_object(storage, key)
            report.bytes_removed += 1
    return report


# ---------------------------------------------------------------------------
# Rows whose facts are wrong (KO, 20.12.2026)
# ---------------------------------------------------------------------------


@dataclass
class CorrectionReport:
    renamed: list[str] = field(default_factory=list)
    files_taken_off: list[str] = field(default_factory=list)
    already_done: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    search_rows_written: int = 0

    def as_text(self) -> str:
        lines = [
            f"ümber nimetatud: {len(self.renamed)}",
            f"vale fail kirjalt eemaldatud: {len(self.files_taken_off)}",
            f"juba tehtud: {len(self.already_done)}",
            f"arhiiviotsingu read: {self.search_rows_written}",
        ]
        lines += [f"  {item}" for item in self.renamed + self.files_taken_off]
        lines += [f"  juba tehtud: {item}" for item in self.already_done]
        lines += [f"KEELDUTUD: {item}" for item in self.refused]
        return "\n".join(lines)


def apply_corrections(*, write: bool, corrections: Corrections | None = None) -> CorrectionReport:
    """Put right the rows `postipoiss_corrections` lists. All or nothing; rerunnable.

    A renamed letter keeps its row, file and pairing; its Kirja ID, title,
    recipient and date become the ones its file prints, the registration date
    (the day the row was overwritten) is cleared, and the Teema the wrong title
    had suggested is no longer suggested. A wrong file is taken off the letter
    only while the same bytes are still filed under the letter they belong to,
    and never off a letter already applied to a Teema. Bytes are never deleted.
    """
    corrections = corrections if corrections is not None else load_corrections()
    report = CorrectionReport()
    touched: set[Any] = set()
    with transaction.atomic():
        sid = transaction.savepoint()
        for item in corrections.renamed:
            letter = (
                PostipoissLetter.objects.select_for_update()
                .filter(kirja_id=item.old_kirja_id)
                .first()
            )
            if letter is None:
                # Done by an earlier run, or never loaded here: nothing to put right.
                done = PostipoissLetter.objects.filter(kirja_id=item.kirja_id).exists()
                report.already_done.append(
                    item.kirja_id if done else f"{item.old_kirja_id} (kirja ei ole)"
                )
                continue
            if PostipoissLetter.objects.filter(kirja_id=item.kirja_id).exists():
                report.refused.append(f"{item.old_kirja_id}: {item.kirja_id} on juba olemas")
                continue
            pairing = PostipoissPairing.objects.filter(letter=letter).first()
            if pairing is not None and pairing.state == PairingState.APPLIED:
                report.refused.append(f"{item.old_kirja_id}: seotud teemaga")
                continue
            letter.kirja_id = item.kirja_id
            letter.title = item.title
            letter.recipient = item.recipient
            letter.letter_date = item.letter_date
            letter.registered_on = None
            letter.save(
                update_fields=[
                    "kirja_id",
                    "title",
                    "recipient",
                    "letter_date",
                    "registered_on",
                    "updated_at",
                ]
            )
            if pairing is not None:
                pairing.suggested_reference = ""
                pairing.suggested_matter = None
                pairing.note = "\n".join(
                    part
                    for part in (
                        pairing.note,
                        f"Postipoisi rida parandatud (oli {item.old_kirja_id}). {item.evidence}",
                    )
                    if part
                )
                pairing.save(
                    update_fields=["suggested_reference", "suggested_matter", "note", "updated_at"]
                )
            touched.update(letter.files.values_list("binary_id", flat=True))
            report.renamed.append(f"{item.old_kirja_id} -> {item.kirja_id}")
        for wrong_file in corrections.wrong_files:
            kirja_id, sha256, owner_id = (
                wrong_file.kirja_id,
                wrong_file.sha256,
                wrong_file.belongs_to,
            )
            letter = PostipoissLetter.objects.select_for_update().filter(kirja_id=kirja_id).first()
            if letter is None:
                report.already_done.append(f"{kirja_id} (kirja ei ole)")
                continue
            wrong = letter.files.filter(binary__sha256=sha256).first()
            if wrong is None:
                report.already_done.append(kirja_id)
                continue
            if not PostipoissLetterFile.objects.filter(
                letter__kirja_id=owner_id, binary_id=wrong.binary_id
            ).exists():
                report.refused.append(f"{kirja_id}: fail ei ole kirja {owner_id} juures")
                continue
            pairing = PostipoissPairing.objects.filter(letter=letter).first()
            if pairing is not None and pairing.state == PairingState.APPLIED:
                report.refused.append(f"{kirja_id}: seotud teemaga")
                continue
            touched.add(wrong.binary_id)
            wrong.delete()
            letter.body = ""
            letter.save(update_fields=["body", "updated_at"])
            report.files_taken_off.append(f"{kirja_id}: fail jääb kirjale {owner_id}")
        if report.refused or not write:
            transaction.savepoint_rollback(sid)
            return report
    if touched:
        from app.legacy_import.opinion_search import refresh_archive_binaries

        report.search_rows_written = refresh_archive_binaries(touched)
    return report


# ---------------------------------------------------------------------------
# Applying a pairing
# ---------------------------------------------------------------------------


@dataclass
class ApplyOutcome:
    submission_created: bool = False
    joined_existing: bool = False
    #: The Lovable send (or a person's note-only «Vastatud») this letter was
    #: attached to, rather than standing beside it as a second act.
    answer_linked: bool = False
    files_linked: int = 0
    note: str = ""


def _sent_on(letter: PostipoissLetter) -> datetime.date | None:
    return letter.letter_date or letter.registered_on


def _same_act(matter: Any, sent_on: datetime.date) -> Any:
    """The sent opinion on this Teema this letter is, if one lies within seven days.

    **Never a «märkusteta» answer** (owner decision J-05 / audit FUNB-07, r104):
    an official «no comments» reply is a send but not an opinion
    (`NOT_AN_OPINION_KINDS`, docs/adr/0174 §4), so a letter joined to one wrote
    no opinion of its own and the sent-opinion reader counted 0 where Koda sent
    1. Such a letter now registers its own `Submission`. Letters already joined
    stay as they are; nothing is re-imported.
    """
    from app.submissions.enums import NOT_AN_OPINION_KINDS
    from app.submissions.models import Submission

    window = datetime.timedelta(days=SAME_ACT_DAYS)
    low = timezone.make_aware(datetime.datetime.combine(sent_on - window, datetime.time.min))
    high = timezone.make_aware(datetime.datetime.combine(sent_on + window, datetime.time.max))
    return (
        Submission.objects.filter(matter=matter, sent_at__range=(low, high))
        .historically_sent()
        .exclude(kind__in=NOT_AN_OPINION_KINDS)
        .order_by("sent_at")
        .first()
    )


def _opinion_was_deleted(pairing: PostipoissPairing) -> bool:
    """Whether this letter's opinion was registered on its Teema and then taken back.

    The pairing no longer names it after an audit correction, so the opinion the
    letter itself wrote is found by the reference it carries; a letter that had
    joined another opinion keeps `joined_existing`."""
    from app.submissions.enums import SubmissionStatus
    from app.submissions.models import Submission

    return (
        pairing.joined_existing
        or Submission.objects.filter(
            matter=pairing.matter_id,
            channel="Postipoiss",
            reference=pairing.letter.kirja_id[:200],
            status=SubmissionStatus.REGISTERED_IN_ERROR,
        ).exists()
    )


def _final_version(
    matter: Any, letter: PostipoissLetter, file: PostipoissLetterFile, actor: Any
) -> Any:
    from app.documents.enums import DocumentRole
    from app.documents.models import DocumentVersion
    from app.documents.services import add_evidence_version, create_document, evidence_storage

    binary = file.binary
    existing = (
        # A file taken off the Teema does not open: the letter then gets its own.
        DocumentVersion.objects.filter(
            document__matter=matter, document__removed_at__isnull=True, sha256=binary.sha256
        )
        .order_by("version_number")
        .first()
    )
    if existing is not None:
        return existing
    storage = evidence_storage()
    try:
        with storage.open(binary.storage_key, "rb") as handle:
            content = handle.read()
    except FileNotFoundError:
        return None
    document = create_document(
        matter=matter,
        title=letter.title[:400],
        role=DocumentRole.KODA_SUBMISSION_FINAL,
        created_by=actor,
        provenance_note=f"Postipoiss · {letter.kirja_id} · {file.filename}",
    )
    return add_evidence_version(
        document=document,
        content=content,
        original_filename=file.filename,
        mime_type=binary.mime_type,
        uploaded_by=actor,
        expected_sha256=binary.sha256,
        acquired_at=timezone.now(),
        source_identifier=f"{SOURCE_PREFIX}:{letter.kirja_id}",
    )


def _attach_recipient(submission: Any, raw: str) -> None:
    from app.legacy_import.resolution import MappingTables, resolve_organisation
    from app.submissions.enums import RecipientRole
    from app.submissions.models import SubmissionRecipient

    raw = raw.strip()
    if not raw:
        return
    resolution = resolve_organisation(raw, MappingTables.empty())
    if resolution.value is None:
        return
    SubmissionRecipient.objects.get_or_create(
        submission=submission,
        organisation=resolution.value,
        defaults={"role": RecipientRole.ADDRESSEE, "note": raw[:200]},
    )


def _attach_to_answer(matter: Any, submission: Any, *, actor: Any) -> bool:
    """Attach the letter to the send the Teema already shows (owner decision 9.12).

    The nightly synchronisation ends a request «Vastatud» from Lovable's
    `valja` before the letter exists in Juristid. The letter registered here is
    that send, so it claims that ending (`response_deadlines.claimable_answer`)
    the way a person names it in the «+ Koja arvamus» form, and the Teema and
    Statistika show one act. No 30-day follow-up is scheduled: an imported
    letter is history, not new work (owner decision 9.12). One candidate or
    none; two leave the letter for a person.
    """
    from app.matters.response_deadlines import claimable_answer, link_answer_to_opinion

    row = claimable_answer(matter, submission)
    if row is None:
        return False
    link_answer_to_opinion(locked=matter, answer_id=row.pk, submission=submission, actor=actor)
    return True


def _provenance(letter: PostipoissLetter, pairing: PostipoissPairing, basis: str) -> str:
    return (
        f"Postipoiss {letter.kirja_id}.\n"
        f"Teema alus: {PairingBasis(basis).label}; kindlus {pairing.tier}"
        f"{' (' + ', '.join(pairing.signals) + ')' if pairing.signals else ''}.\n"
        f"Kuupäev: {'kirja enda kuupäev' if letter.letter_date else 'registreerimise kuupäev'}.\n"
        f"Saaja Postipoisis: „{letter.recipient}“."
    )


def _apply(
    pairing: PostipoissPairing,
    matter: Any,
    *,
    actor: Any,
    basis: str,
    completing: bool = False,
) -> ApplyOutcome:
    from app.matters.enums import MatterDataClass
    from app.matters.locks import lock_matter_for_evidence_integrity
    from app.matters.models import Matter
    from app.submissions.enums import SentAtPrecision, SubmissionKind, SubmissionStatus
    from app.submissions.models import Submission

    if pairing.state == PairingState.APPLIED and not (completing and pairing.submission_id is None):
        raise DomainError("See kiri on juba teemaga seotud.")
    try:
        matter = lock_matter_for_evidence_integrity(matter.pk)
    except Matter.DoesNotExist:
        # A Teema deleted after the proposal was made: this letter waits for a
        # person, and the rest of the run goes on (QA26-BUG-08).
        raise DomainError("Soovitatud teema on kustutatud.") from None
    if matter.data_class == MatterDataClass.TEST:
        raise DomainError("Testandmete teemaga ajaloolist kirja ei seota.")
    letter = pairing.letter
    files = list(letter.files.select_related("binary").order_by("ordinal"))
    sent_on = _sent_on(letter)
    outcome = ApplyOutcome()
    submission = _same_act(matter, sent_on) if sent_on else None
    if submission is not None:
        outcome.joined_existing = True
    elif files and sent_on:
        version = _final_version(matter, letter, files[0], actor)
        if version is None:
            raise DomainError(f"{letter.kirja_id}: faili ei ole salvestuses.")
        submission = Submission.objects.create(
            matter=matter,
            kind=SubmissionKind.FORMAL_OPINION,
            title=letter.title[:400],
            status=SubmissionStatus.SENT,
            sent_at=timezone.make_aware(datetime.datetime.combine(sent_on, datetime.time(0, 0))),
            sent_at_precision=SentAtPrecision.DATE,
            final_version=version,
            created_by=actor,
            channel="Postipoiss",
            reference=letter.kirja_id[:200],
            notes=_provenance(letter, pairing, basis),
        )
        _attach_recipient(submission, letter.recipient)
        outcome.submission_created = True
    else:
        outcome.note = "kirjal pole faili ega kuupäeva; seotud ilma arvamuseta"
    if submission is not None:
        outcome.answer_linked = _attach_to_answer(matter, submission, actor=actor)
    now = timezone.now()
    for file in files:
        _, created = OpinionArchiveMatterLink.objects.get_or_create(
            binary=file.binary,
            matter=matter,
            defaults={
                "basis": ArchiveLinkBasis.APPLIED_SUBMISSION
                # Joined by the program: it stands on that opinion, and nobody
                # reviewed it.
                if outcome.submission_created or (submission is not None and actor is None)
                else ArchiveLinkBasis.REVIEWED,
                "linked_by": actor,
                "linked_at": now,
                "note": f"Postipoiss {letter.kirja_id}",
            },
        )
        outcome.files_linked += int(created)
    pairing.state = PairingState.APPLIED
    pairing.basis = basis
    pairing.matter = matter
    pairing.submission = submission
    pairing.joined_existing = outcome.joined_existing
    pairing.decided_by = actor
    pairing.decided_at = now
    pairing.save(
        update_fields=[
            "state",
            "basis",
            "matter",
            "submission",
            "joined_existing",
            "decided_by",
            "decided_at",
            "updated_at",
        ]
    )
    return outcome


@dataclass
class AutoReport:
    applied: int = 0
    submissions_created: int = 0
    joined_existing: int = 0
    answers_linked: int = 0
    background: int = 0
    skipped: list[str] = field(default_factory=list)

    def as_text(self) -> str:
        lines = [
            f"seotud automaatselt: {self.applied}",
            f"uusi väljasaadetud arvamusi: {self.submissions_created}",
            f"liidetud olemasoleva arvamusega (±{SAME_ACT_DAYS} päeva): {self.joined_existing}",
            f"seotud Lovable'i saatmise või vastatud tähtajaga: {self.answers_linked}",
            f"teemata, jäetud taustaks: {self.background}",
            f"vahele jäetud: {len(self.skipped)}",
        ]
        return "\n".join(lines + [f"  {s}" for s in self.skipped[:50]])


def auto_apply(*, write: bool) -> AutoReport:
    """Apply every pending calibrated pairing. Without ``write`` it rolls back.

    A rehearsal runs the real path and rolls the database back. The evidence
    bytes it stored for new final versions are outside the transaction, so they
    are removed after the rollback — only those whose row did not survive — and
    the rehearsal leaves nothing behind, as it says (QA26-BUG-07).
    """
    from app.documents.models import DocumentVersion

    report = AutoReport()
    started = timezone.now()
    written_keys: list[str] = []
    with transaction.atomic():
        sid = transaction.savepoint()
        rows = (
            PostipoissPairing.objects.filter(
                state=PairingState.PENDING,
                tier__in=AUTOMATIC_TIERS,
                suggested_matter__isnull=False,
                # One a person put back to waiting is that person's to decide.
                decided_by__isnull=True,
            )
            .select_related("letter", "suggested_matter")
            .order_by("letter__year", "letter__register_row")
        )
        for row in rows:
            pairing = _lock(row)
            if pairing.state != PairingState.PENDING or pairing.decided_by_id is not None:
                continue  # decided while this run was going
            if not pairing.letter.files.exists():
                report.skipped.append(f"{pairing.letter.kirja_id}: faili pole")
                continue
            try:
                with transaction.atomic():
                    outcome = _apply(
                        pairing, pairing.suggested_matter, actor=None, basis=PairingBasis.AUTOMATIC
                    )
            except DomainError as refusal:
                report.skipped.append(f"{pairing.letter.kirja_id}: {refusal}")
                continue
            report.applied += 1
            report.submissions_created += int(outcome.submission_created)
            report.joined_existing += int(outcome.joined_existing)
            report.answers_linked += int(outcome.answer_linked)
        report.background = _background_unmatched()
        if write:
            transaction.savepoint_commit(sid)
        else:
            written_keys = list(
                DocumentVersion.objects.filter(
                    source_identifier__startswith=f"{SOURCE_PREFIX}:", created_at__gte=started
                ).values_list("storage_key", flat=True)
            )
            transaction.savepoint_rollback(sid)
    if written_keys:
        _discard_rehearsal_bytes(written_keys)
    return report


@dataclass
class CompleteReport:
    completed: int = 0
    submissions_created: int = 0
    joined_existing: int = 0
    answers_linked: int = 0
    skipped: list[str] = field(default_factory=list)

    def as_text(self) -> str:
        lines = [
            f"failita seotud kirjad, mis said nüüd faili: {self.completed}",
            f"uusi väljasaadetud arvamusi: {self.submissions_created}",
            f"liidetud olemasoleva arvamusega (±{SAME_ACT_DAYS} päeva): {self.joined_existing}",
            f"seotud Lovable'i saatmise või vastatud tähtajaga: {self.answers_linked}",
            f"vahele jäetud: {len(self.skipped)}",
        ]
        return "\n".join(lines + [f"  {s}" for s in self.skipped[:50]])


def complete_applied(*, write: bool) -> CompleteReport:
    """Finish letters applied without a file once Postipoiss has the file.

    18.11 and 23.11 applied some letters to their Teema with no attachment
    («seotud ilma arvamuseta»); a later package files the attachment
    (`load`, `files_added_later`). The letter then becomes the opinion it is,
    on the Teema it was already applied to, through the same `_apply`. Without
    ``write`` it rolls back, bytes included.
    """
    from app.documents.models import DocumentVersion

    report = CompleteReport()
    started = timezone.now()
    written_keys: list[str] = []
    with transaction.atomic():
        sid = transaction.savepoint()
        rows = (
            PostipoissPairing.objects.filter(
                state=PairingState.APPLIED, submission__isnull=True, matter__isnull=False
            )
            .filter(letter__files__isnull=False)
            .distinct()
            .select_related("letter", "matter")
            .order_by("letter__year", "letter__register_row")
        )
        for row in rows:
            pairing = _lock(row)
            if pairing.state != PairingState.APPLIED or pairing.submission_id is not None:
                continue  # decided while this run was going
            if _opinion_was_deleted(pairing):
                report.skipped.append(f"{pairing.letter.kirja_id}: Sellel kirjal on juba otsus.")
                continue
            try:
                with transaction.atomic():
                    outcome = _apply(
                        pairing,
                        pairing.matter,
                        actor=pairing.decided_by,
                        basis=pairing.basis or PairingBasis.AUTOMATIC,
                        completing=True,
                    )
            except DomainError as refusal:
                report.skipped.append(f"{pairing.letter.kirja_id}: {refusal}")
                continue
            report.completed += 1
            report.submissions_created += int(outcome.submission_created)
            report.joined_existing += int(outcome.joined_existing)
            report.answers_linked += int(outcome.answer_linked)
        if write:
            transaction.savepoint_commit(sid)
        else:
            written_keys = list(
                DocumentVersion.objects.filter(
                    source_identifier__startswith=f"{SOURCE_PREFIX}:", created_at__gte=started
                ).values_list("storage_key", flat=True)
            )
            transaction.savepoint_rollback(sid)
    if written_keys:
        _discard_rehearsal_bytes(written_keys)
    return report


@dataclass
class AttachReport:
    attached: int = 0
    left: list[str] = field(default_factory=list)

    def as_text(self) -> str:
        lines = [
            f"Lovable'i saatmisega seotud varasemaid arvamusi: {self.attached}",
            f"jäetud inimesele (mitu kandidaati): {len(self.left)}",
        ]
        return "\n".join(lines + [f"  {s}" for s in self.left[:50]])


def attach_earlier(*, write: bool) -> AttachReport:
    """Tie opinions imported before 9.12 to the Lovable send they are (owner, 9.12).

    The synchronisation's own «Vastatud» ending names no opinion; where exactly
    one sent opinion on the Teema lies within `ANSWER_LINK_DAYS` of it, that
    opinion claims it, as a letter imported today would (`_attach_to_answer`).
    Two candidates are left for a person. Without ``write`` it rolls back.
    """
    from app.legacy_import.lovable_sync import is_sync_ending
    from app.matters.locks import lock_matter_for_evidence_integrity
    from app.matters.models import MatterResponseDeadline
    from app.matters.response_deadlines import ANSWER_LINK_DAYS, link_answer_to_opinion
    from app.submissions.enums import NOT_AN_OPINION_KINDS, SubmissionStatus
    from app.submissions.models import Submission

    report = AttachReport()
    with transaction.atomic():
        sid = transaction.savepoint()
        endings = (
            MatterResponseDeadline.objects.filter(
                outcome="ANSWERED", submission__isnull=True, ended_by__isnull=True
            )
            .select_related("matter")
            .order_by("matter_id", "pk")
        )
        for row in endings:
            if not is_sync_ending(ended_by_id=None, note=row.note, submission_id=None):
                continue
            day = row.answered_on or timezone.localdate(row.ended_at)
            window = datetime.timedelta(days=ANSWER_LINK_DAYS)
            candidates = [
                submission
                for submission in Submission.objects.filter(
                    matter_id=row.matter_id, status=SubmissionStatus.SENT, sent_at__isnull=False
                ).exclude(kind__in=NOT_AN_OPINION_KINDS)
                if abs(timezone.localdate(submission.sent_at) - day) <= window
                and not MatterResponseDeadline.objects.filter(submission=submission).exists()
            ]
            if not candidates:
                continue
            reference = f"{row.matter.reference_year}_{row.matter.reference_number}"
            if len(candidates) > 1:
                report.left.append(
                    f"{reference}: {len(candidates)} arvamust {ANSWER_LINK_DAYS} päeva sees"
                )
                continue
            matter = lock_matter_for_evidence_integrity(row.matter_id)
            link_answer_to_opinion(
                locked=matter, answer_id=row.pk, submission=candidates[0], actor=None
            )
            report.attached += 1
        if write:
            transaction.savepoint_commit(sid)
        else:
            transaction.savepoint_rollback(sid)
    return report


def _discard_rehearsal_bytes(keys: list[str]) -> None:
    """Remove the evidence objects a rolled-back rehearsal stored, and nothing else."""
    from app.documents.models import DocumentVersion
    from app.documents.services import _discard_stored_object, evidence_storage

    kept = set(
        DocumentVersion.objects.filter(storage_key__in=keys).values_list("storage_key", flat=True)
    )
    storage = evidence_storage()
    for key in keys:
        if key not in kept:
            _discard_stored_object(storage, key)


#: Why a tier-F letter is background without a person (docs/adr/0216 §7).
UNMATCHED_NOTE = "Teemat ei leitud; taustaks omaniku otsusega 18.11.2026."


def _background_unmatched() -> int:
    """Tier F — no Teema found — is background from the start (owner,
    2026-11-18). Only a pairing nobody has decided: one a lawyer took back from
    background stays waiting, and a rerun does not overrule that person."""
    return PostipoissPairing.objects.filter(
        state=PairingState.PENDING, tier=PairingTier.F, decided_at__isnull=True
    ).update(
        state=PairingState.BACKGROUND,
        basis=PairingBasis.AUTOMATIC,
        decided_at=timezone.now(),
        note=UNMATCHED_NOTE,
        updated_at=timezone.now(),
    )


# ---------------------------------------------------------------------------
# A lawyer's decisions
# ---------------------------------------------------------------------------


def pairings_for(user: Any) -> QuerySet[PostipoissPairing]:
    """Every pairing; a Teema the reader may not see is not shown on the row.

    The letters are the department's own outgoing correspondence and are read
    like the opinion archive. What the reader may not see is the *Teema*: the
    page renders a suggested or chosen Teema only through `visible_matter`.
    """
    return PostipoissPairing.objects.select_related(
        "letter", "suggested_matter", "matter", "submission", "decided_by"
    ).prefetch_related("letter__files__binary")


def visible_matter(user: Any, matter: Any) -> Any:
    from app.matters.models import Matter

    if matter is None:
        return None
    return Matter.objects.visible_to(user).filter(pk=matter.pk).first()


def visible_matter_ids(user: Any, matters: Any) -> set[Any]:
    """Which of ``matters`` the reader may see, in one read (PERF-06).

    The list page's answer for a whole page of rows: `visible_matter` asked per
    row was one statement per suggested and per chosen Teema. The predicate is
    the same `visible_to`, so a row shows exactly what `visible_matter` showed.
    """
    from app.matters.models import Matter

    ids = {matter.pk for matter in matters if matter is not None}
    if not ids:
        return set()
    return set(Matter.objects.visible_to(user).filter(pk__in=ids).values_list("pk", flat=True))


def matter_by_reference(user: Any, reference: str) -> Any:
    from app.matters.enums import MatterDataClass
    from app.matters.models import Matter

    named = Matter.reference_q(reference)
    if named is None:
        raise DomainError("Teema viide on kujul aasta_number, näiteks 2014_85.")
    matter = (
        Matter.objects.visible_to(user)
        .filter(named)
        .exclude(data_class=MatterDataClass.TEST)
        .first()
    )
    if matter is None:
        raise DomainError(f"Teemat {reference} ei leitud.")
    return matter


def opinion_deleted(pairing: PostipoissPairing) -> bool:
    """Whether the opinion this letter stands as was deleted on its Teema."""
    from app.submissions.enums import SubmissionStatus

    submission = pairing.submission
    return submission is not None and submission.status == SubmissionStatus.REGISTERED_IN_ERROR


def remove_letter_links(letter: PostipoissLetter, matter: Any) -> set[Any]:
    """The archive's links between this letter's files and a Teema it leaves.

    Whatever the link's own note says. Kept where another letter with the same
    file, or an opinion imported from it, still stands on that Teema. Answers the
    files whose links were taken off."""
    from app.legacy_import.opinion_archive import OpinionSubmissionImport

    binaries = set(letter.files.values_list("binary_id", flat=True))
    binaries -= set(
        PostipoissLetterFile.objects.filter(
            binary__in=binaries,
            letter__pairing__state=PairingState.APPLIED,
            letter__pairing__matter=matter,
        )
        .exclude(letter=letter)
        .values_list("binary_id", flat=True)
    )
    binaries -= set(
        OpinionSubmissionImport.objects.filter(
            item__binary__in=binaries, submission__matter=matter
        ).values_list("item__binary_id", flat=True)
    )
    OpinionArchiveMatterLink.objects.filter(matter=matter, binary__in=binaries).delete()
    return binaries


def _lock(pairing: PostipoissPairing) -> PostipoissPairing:
    return PostipoissPairing.objects.select_for_update().select_related("letter").get(pk=pairing.pk)


@transaction.atomic
def accept(pairing: PostipoissPairing, *, actor: Any) -> ApplyOutcome:
    locked = _lock(pairing)
    if locked.state != PairingState.PENDING:
        raise DomainError("Sellel kirjal on juba otsus.")
    matter = visible_matter(actor, locked.suggested_matter)
    if matter is None:
        raise DomainError("Pakutud teemat ei ole; vali teema viitega.")
    return _apply(locked, matter, actor=actor, basis=PairingBasis.ACCEPTED)


@transaction.atomic
def choose(pairing: PostipoissPairing, *, actor: Any, reference: str) -> ApplyOutcome:
    locked = _lock(pairing)
    if locked.state == PairingState.APPLIED:
        raise DomainError("See kiri on juba teemaga seotud.")
    matter = matter_by_reference(actor, reference)
    return _apply(locked, matter, actor=actor, basis=PairingBasis.CHOSEN)


@transaction.atomic
def leave_as_background(pairing: PostipoissPairing, *, actor: Any, note: str = "") -> None:
    locked = _lock(pairing)
    if locked.state != PairingState.PENDING:
        raise DomainError("Sellel kirjal on juba otsus.")
    locked.state = PairingState.BACKGROUND
    locked.decided_by = actor
    locked.decided_at = timezone.now()
    locked.note = note[:2000]
    locked.save(update_fields=["state", "decided_by", "decided_at", "note", "updated_at"])


@transaction.atomic
def reopen(pairing: PostipoissPairing, *, actor: Any) -> None:
    """Background back to waiting. An applied pairing is not reopened here while
    its opinion stands: taking that back is the Teema page's own act. Once the
    opinion has been deleted there, the letter leaves that Teema and waits again,
    so it can be tied to the right one. The file the import put under Dokumendid
    leaves too, unless something else on that Teema uses it (owner, 26.12.2026)."""
    from app.documents.services import remove_files_of_letter_taken_back
    from app.matters.locks import lock_matter_for_evidence_integrity

    locked = _lock(pairing)
    if locked.state == PairingState.APPLIED and opinion_deleted(locked):
        matter = lock_matter_for_evidence_integrity(locked.matter_id)
        left = remove_letter_links(locked.letter, matter)
        remove_files_of_letter_taken_back(
            submission=locked.submission,
            matter=matter,
            sha256s=set(
                OpinionArchiveBinary.objects.filter(pk__in=left).values_list("sha256", flat=True)
            ),
            imported_as=f"{SOURCE_PREFIX}:",
            actor=actor,
        )
        locked.matter = None
        locked.submission = None
        locked.joined_existing = False
        locked.basis = ""
    elif locked.state != PairingState.BACKGROUND:
        raise DomainError("Tagasi saab võtta ainult taustaks jäetud kirja.")
    locked.state = PairingState.PENDING
    locked.decided_by = actor
    locked.decided_at = timezone.now()
    locked.save(
        update_fields=[
            "state",
            "matter",
            "submission",
            "joined_existing",
            "basis",
            "decided_by",
            "decided_at",
            "updated_at",
        ]
    )
