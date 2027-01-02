"""Closed archive Teemad for OneNote pages no Teema has (docs/adr/0285).

A reviewed list names each Teema's title and its one or several page GUIDs, or a
``source`` key instead, for a finished subject known only from the department's file
folders. Each becomes one Teema: ``origin=LEGACY_ONENOTE``, ``ARCHIVE``, closed, with
no number, owner, received date, reporting year or source era, so nothing says a date
nobody knows. A year or date the list gives is kept as evidence on the import record only.

**The import record is the mark.** `EvidencePilotRecord` rows under
`ONENOTE_ARCHIVE_IMPORT` — one ``MATTER`` per Teema and one ``PAGE`` per GUID
(``record_key`` ``page:<GUID>``) — are what `MatterQuerySet.without_onenote_archive`
reads; older OneNote-only Teemad share the origin and carry no such record.

`create` and `undo` rehearse unless ``apply``: the same writes, rolled back. Both
are all or nothing. A write needs the approved list and plan digests, the typed
intent and a proven backup set (the OneNote capture import's own check), and
`create` leaves a journal, written before the commit, that `undo` takes back
exactly. No page row is made here: the capture import writes the page, its text
and files, and would keep an empty page row it found.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import OperationalError, connection, transaction
from django.utils import timezone

from app.legacy_import.integrity import (
    IntegrityError,
    canonical_sha256,
    hold_tables,
    require_digest,
)
from app.legacy_import.limits import SourceLimitExceeded, load_json_document
from app.legacy_import.lovable_sync import backup_set_problem, run_lock
from app.matters.enums import ONENOTE_ARCHIVE_IMPORT, DataQualityTier, MatterOrigin, RecordMode

LIST_FORMAT = "juristid.onenote-archive-teemad/1"
JOURNAL_FORMAT = "juristid.onenote-archive-teemad-journal/1"
IMPORT_VERSION = "1"
OPERATOR_INTENT = "onenote-archive-teemad"
UNDO_INTENT = "onenote-archive-teemad-undo"
TITLE_LIMIT = 500

KIND_MATTER = "MATTER"
KIND_PAGE = "PAGE"

#: «set/key». The slash keeps it from ever reading as a page's GUID.
_SOURCE = re.compile(r"[a-z0-9-]{1,40}/[a-z0-9-]{1,80}")
_GUID = re.compile(r"[0-9A-F]{8}(?:-[0-9A-F]{4}){3}-[0-9A-F]{12}")

#: What the import itself, search and the audit trail own on such a Teema.
OWN_ROWS = frozenset(
    {
        "legacy_import.EvidencePilotRecord",
        "legacy_import.MatterSourcePage",
        "search.SearchDocument",
        "audit.ChangeEvent",
    }
)
#: What the OneNote capture import and text extraction add with a page's files.
FILE_ROWS = frozenset(
    {
        "documents.Document",
        "documents.DocumentVersion",
        "documents.DocumentDerivative",
        "documents.DocumentTextFragment",
        "documents.EmailAttachmentLink",
        "legacy_import.LegacySourceResourceImport",
        "legacy_import.OneNoteResourceRevision",
    }
)


class ArchiveTeemadError(Exception):
    """A refusal. Nothing was written."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ListedTeema:
    title: str
    pages: tuple[str, ...]
    year: int | None = None
    date: str = ""
    #: What names it where there is no page: a key of the reviewed list's own.
    source: str = ""

    @property
    def key(self) -> str:
        """Stable in the list whatever its order: named by its source or the first page."""
        return f"teema:{self.source or self.pages[0]}"


@dataclass(frozen=True)
class ArchiveList:
    teemad: tuple[ListedTeema, ...]
    sha256: str

    @property
    def page_count(self) -> int:
        return sum(len(one.pages) for one in self.teemad)


@dataclass
class Result:
    state: str
    applied: bool = False
    package_sha256: str = ""
    plan_sha256: str = ""
    teemad: int = 0
    pages: int = 0
    pages_linked: int = 0
    #: Titles a live Teema outside this archive already has: worth a look, no refusal.
    same_title: int = 0
    files: int = 0
    journal: str = ""
    problems: list[str] = field(default_factory=list)


# -- the list ------------------------------------------------------------------------


def page_guid(value: Any) -> str:
    """A OneNote page GUID as the page row spells it: upper case, no braces, or ``""``."""
    text = value.strip().strip("{}").upper() if isinstance(value, str) else ""
    return text if _GUID.fullmatch(text) else ""


def _listed(number: int, row: Any, problems: list[str]) -> ListedTeema | None:
    where = f"row {number}"
    if not isinstance(row, dict) or set(row) - {"title", "pages", "source", "year", "date"}:
        problems.append(
            f"{where}: is an object of title, pages or source, and optional year or date."
        )
        return None
    before = len(problems)
    title = " ".join(row["title"].split()) if isinstance(row.get("title"), str) else ""
    if not title or len(title) > TITLE_LIMIT or not title.isprintable():
        problems.append(f"{where}: needs a title of 1 to {TITLE_LIMIT} plain characters.")
    raw = row.get("pages")
    guids = [page_guid(one) for one in raw] if isinstance(raw, list) else []
    source = row.get("source", "")
    if "source" in row:
        if "pages" in row or not isinstance(source, str) or not _SOURCE.fullmatch(source):
            problems.append(f"{where}: source is «set/key» in small letters, and has no pages.")
    elif not guids or not all(guids):
        problems.append(f"{where}: needs a list of one or several page GUIDs.")
    year, day = row.get("year"), row.get("date")
    if year is not None and (type(year) is not int or not 1990 <= year <= 2100):
        problems.append(f"{where}: year is a whole number from 1990 to 2100.")
    if day is not None:
        try:
            day = dt.date.fromisoformat(day).isoformat()
        except (TypeError, ValueError):
            problems.append(f"{where}: date is YYYY-MM-DD.")
    if len(problems) > before:
        return None
    return ListedTeema(title, tuple(guids), year, day or "", source)


def load_list(path: str | Path) -> ArchiveList:
    """The reviewed list, checked whole. Messages name rows by number, never a title."""
    try:
        document = load_json_document(Path(path).read_bytes(), what="The list")
    except (OSError, ValueError, SourceLimitExceeded) as error:
        raise ArchiveTeemadError("LIST_UNREADABLE", f"The list cannot be read: {error}") from error
    if (
        not isinstance(document, dict)
        or document.get("format") != LIST_FORMAT
        or set(document) - {"format", "expected_count", "teemad"}
        or not isinstance(document.get("teemad"), list)
    ):
        raise ArchiveTeemadError(
            "LIST_SHAPE", f"The list is an object: format {LIST_FORMAT}, expected_count, teemad."
        )
    rows = document["teemad"]
    problems: list[str] = []
    expected = document.get("expected_count")
    if type(expected) is not int or expected != len(rows) or not rows:
        problems.append(f"expected_count is {expected!r}; the list holds {len(rows)}.")
    found = [_listed(number, row, problems) for number, row in enumerate(rows, 1)]
    first: dict[str, int] = {}
    sources: dict[str, int] = {}
    for number, one in enumerate(found, 1):
        for guid in one.pages if one else ():
            if guid in first:
                problems.append(f"row {number}: a page of row {first[guid]} again.")
            first.setdefault(guid, number)
        if one and one.source and sources.setdefault(one.source, number) != number:
            problems.append(f"row {number}: the source of row {sources[one.source]} again.")
    if problems:
        raise ArchiveTeemadError("LIST_SHAPE", _lines("The list is refused:", problems))
    return ArchiveList(tuple(one for one in found if one), canonical_sha256(document))


def _lines(head: str, problems: list[str]) -> str:
    more = [f"… and {len(problems) - 30} more."] if len(problems) > 30 else []
    return "\n  ".join([head, *problems[:30], *more])


# -- the gates -----------------------------------------------------------------------


def _hold(*models: Any) -> None:
    """The tables, or a refusal soon: people saving wait behind this lock too."""
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL lock_timeout = '15s'")
    try:
        hold_tables(*models)
    except OperationalError as error:
        raise ArchiveTeemadError("BUSY", "Somebody is writing; run it again.") from error


def _authorise(*, intent: str, wanted: str, backup_set: str) -> None:
    if not getattr(settings, "REAL_DATA_ALLOWED", False):
        raise ArchiveTeemadError("REAL_DATA_OFF", "REAL_DATA_ALLOWED is off in this environment.")
    if intent != wanted:
        raise ArchiveTeemadError("NO_INTENT", f"Type --operator-intent {wanted} to write.")
    problem = backup_set_problem((backup_set or "").strip(), timezone.now())
    if problem:
        raise ArchiveTeemadError(problem, "No proven backup set: nothing was written.")


def _approved(actual: str, expected: str, *, flag: str, what: str) -> None:
    try:
        require_digest(actual, expected, flag=flag, what=what)
    except IntegrityError as error:
        raise ArchiveTeemadError("NOT_APPROVED", str(error)) from error


# -- the journal ---------------------------------------------------------------------


class _Journal:
    """Written and flushed to disk before the commit, and removed if there is none."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.ours = False

    def write(self, body: dict[str, Any]) -> None:
        text = json.dumps({**body, "sha256": canonical_sha256(body)}, indent=1, sort_keys=True)
        try:
            with self.path.open("x", encoding="utf-8") as out:
                self.ours = True
                out.write(text)
                out.flush()
                os.fsync(out.fileno())
        except OSError as error:
            raise ArchiveTeemadError(
                "JOURNAL", f"The journal cannot be written (it must be a new file): {error}"
            ) from error

    def keep(self) -> None:
        self.ours = False


@contextmanager
def _journal(path: str | Path) -> Iterator[_Journal]:
    journal = _Journal(path)
    try:
        yield journal
    except BaseException:
        if journal.ours:
            journal.path.unlink(missing_ok=True)
        raise


def load_journal(path: str | Path) -> dict[str, Any]:
    try:
        loaded = load_json_document(Path(path).read_bytes(), what="The journal")
    except (OSError, ValueError, SourceLimitExceeded) as error:
        raise ArchiveTeemadError("JOURNAL", f"The journal cannot be read: {error}") from error
    body = dict(loaded) if isinstance(loaded, dict) else {}
    digest = body.pop("sha256", None)
    if body.get("format") != JOURNAL_FORMAT or digest != canonical_sha256(body):
        raise ArchiveTeemadError("JOURNAL", "This is not an unaltered journal of this import.")
    return body


# -- create --------------------------------------------------------------------------


def _records(**narrow: Any) -> Any:
    from app.legacy_import.models import EvidencePilotRecord

    return EvidencePilotRecord.objects.filter(pilot=ONENOTE_ARCHIVE_IMPORT, **narrow)


def _already(listed: ArchiveList) -> bool:
    """Whether this list is wholly in the database; a part of it is a refusal."""
    kinds = list(_records(package_sha256=listed.sha256).values_list("record_kind", flat=True))
    if not kinds:
        return False
    if kinds.count(KIND_MATTER) == len(listed.teemad) and kinds.count(KIND_PAGE) == (
        listed.page_count
    ):
        return True
    raise ArchiveTeemadError(
        "PARTIAL",
        f"The database holds {len(kinds)} record(s) of this list but not the whole of it: "
        "a Teema of it was deleted. Nothing is repaired here.",
    )


def _page_rows(listed: ArchiveList) -> tuple[dict[str, Any], list[str]]:
    """The page rows Juristid already holds, and why a page may not be taken."""
    from app.legacy_import.onenote_coverage import register_page_map
    from app.legacy_import.source_pages import LegacySourcePage, SourceSystem

    row_of = {guid: n for n, one in enumerate(listed.teemad, 1) for guid in one.pages}
    problems: list[str] = []
    taken = _records(record_kind=KIND_PAGE).values_list("record_key", flat=True)
    for key in taken:
        if key.removeprefix("page:") in row_of:
            problems.append(f"row {row_of[key.removeprefix('page:')]}: archived by another list.")
    sources = {one.key: n for n, one in enumerate(listed.teemad, 1) if one.source}
    for key in _records(record_kind=KIND_MATTER).values_list("record_key", flat=True):
        if key in sources:
            problems.append(f"row {sources[key]}: archived by another list.")
    for guid in register_page_map().pages:
        if guid.upper() in row_of:
            problems.append(f"row {row_of[guid.upper()]}: a register Teema names this page.")
    held: dict[str, Any] = {}
    for page in LegacySourcePage.objects.filter(
        source_system=SourceSystem.ONENOTE_DESKTOP
    ).prefetch_related("matter_links"):
        guid = page_guid(page.page_key.removeprefix("p-")) or page_guid(page.source_page_id)
        if guid not in row_of:
            continue
        if page.matter_links.all():
            problems.append(f"row {row_of[guid]}: a Teema already has this page.")
        elif guid in held:
            problems.append(f"row {row_of[guid]}: Juristid holds this page twice.")
        held[guid] = page
    return held, problems


def _plan_digest(listed: ArchiveList, held: dict[str, Any]) -> str:
    return canonical_sha256(
        {
            "import": f"{ONENOTE_ARCHIVE_IMPORT}/{IMPORT_VERSION}",
            "package_sha256": listed.sha256,
            "teemad": len(listed.teemad),
            "page_rows": {guid: str(page.pk) for guid, page in sorted(held.items())},
        }
    )


def _columns() -> list[str]:
    from app.matters.models import Matter

    return [f.attname for f in Matter._meta.concrete_fields if f.name not in ("updated_at", "id")]


def _row_of(matter_ids: list[Any]) -> dict[Any, dict[str, str]]:
    """Each Teema's own columns as text, to tell later whether anybody changed one."""
    from app.matters.models import Matter

    return {
        row.pop("pk"): {name: str(value) for name, value in row.items()}
        for row in Matter.all_objects.filter(pk__in=matter_ids).values("pk", *_columns())
    }


def create(
    listed: ArchiveList,
    *,
    apply: bool = False,
    operator_intent: str = "",
    expect_package_sha256: str = "",
    expect_plan_sha256: str = "",
    backup_set: str = "",
    journal: str | Path = "",
) -> Result:
    """Make every Teema of the list, or none. Without ``apply`` it is all rolled back."""
    from app.legacy_import.models import EvidencePilotRecord
    from app.legacy_import.source_pages import MatterSourcePage
    from app.matters.models import Matter

    done = Result(
        state="ALREADY_DONE",
        package_sha256=listed.sha256,
        teemad=len(listed.teemad),
        pages=listed.page_count,
    )
    if _already(listed):
        return done
    if apply:
        _authorise(intent=operator_intent, wanted=OPERATOR_INTENT, backup_set=backup_set)
        _approved(listed.sha256, expect_package_sha256, flag="--expect-package-sha256", what="List")
        if not str(journal):
            raise ArchiveTeemadError("NO_JOURNAL", "Writing needs --journal FILE (a new file).")
    with run_lock(), _journal(journal) as undo_file, transaction.atomic():
        # Nobody links one of these pages or adds a Teema while the plan is checked.
        _hold(Matter, EvidencePilotRecord, MatterSourcePage)
        if _already(listed):  # another run finished while this one waited
            return done
        transaction.on_commit(undo_file.keep)
        held, problems = _page_rows(listed)
        if problems:
            raise ArchiveTeemadError("PAGES_TAKEN", _lines("Pages are taken:", problems))
        done.plan_sha256 = _plan_digest(listed, held)
        if apply:
            _approved(
                done.plan_sha256, expect_plan_sha256, flag="--expect-plan-sha256", what="The plan"
            )
        done.same_title = sum(
            Matter.objects.without_onenote_archive().filter(title__iexact=one.title).exists()
            for one in listed.teemad
        )
        made = [_write(listed, one, held, done.plan_sha256, backup_set) for one in listed.teemad]
        done.pages_linked = len(held)
        _read_back(listed, made)
        _remember_rows(made)
        if apply:
            undo_file.write(
                {
                    "format": JOURNAL_FORMAT,
                    "package_sha256": listed.sha256,
                    "plan_sha256": done.plan_sha256,
                    "backup_set": backup_set.strip(),
                    "written_at": timezone.now().isoformat(),
                    "teemad": [
                        {"matter_id": str(pk), "pages": list(one.pages)}
                        for pk, one in zip(made, listed.teemad, strict=True)
                    ],
                }
            )
            done.applied, done.journal = True, str(journal)
        else:
            transaction.set_rollback(True)
        done.state = "CREATED" if apply else "WOULD_CREATE"
    return done


def _write(
    listed: ArchiveList,
    one: ListedTeema,
    held: dict[str, Any],
    plan_sha256: str,
    backup_set: str,
) -> Any:
    from app.legacy_import.models import EvidencePilotRecord
    from app.legacy_import.source_pages import (
        MatterSourcePage,
        SourceMatchClass,
        SourceMatchMethod,
    )
    from app.matters.matter_create_services import create_matter

    matter = create_matter(
        title=one.title,
        assign_reference=False,
        record_mode=RecordMode.ARCHIVE,
        origin=MatterOrigin.LEGACY_ONENOTE,
        data_quality_tier=DataQualityTier.TIER_3_REGISTER_ARCHIVE,
        is_open=False,
        provenance={
            "provenance_source": ONENOTE_ARCHIVE_IMPORT,
            "package_sha256": listed.sha256,
            "plan_sha256": plan_sha256,
        },
    )
    common = {
        "pilot": ONENOTE_ARCHIVE_IMPORT,
        "pilot_version": IMPORT_VERSION,
        "package_sha256": listed.sha256,
        "matter": matter,
    }
    EvidencePilotRecord.objects.create(
        **common,
        record_key=one.key,
        record_kind=KIND_MATTER,
        target_model="matters.Matter",
        target_id=matter.pk,
        evidence={
            "title": one.title,
            "pages": list(one.pages),
            "year": one.year,
            "date": one.date,
            "plan_sha256": plan_sha256,
            "backup_set": backup_set.strip(),
        },
    )
    for guid in one.pages:
        page = held.get(guid)
        EvidencePilotRecord.objects.create(
            **common,
            record_key=f"page:{guid}",
            record_kind=KIND_PAGE,
            target_model="legacy_import.LegacySourcePage",
            target_id=page.pk if page else None,
            source_page=page,
            evidence={"page_guid": guid},
        )
        if page:
            MatterSourcePage.objects.create(
                matter=matter,
                source_page=page,
                match_method=SourceMatchMethod.ONENOTE_ONLY_MATTER,
                match_class=SourceMatchClass.REVIEWED,
                source_audit_reference=f"{ONENOTE_ARCHIVE_IMPORT}:{listed.sha256[:16]}",
            )
    return matter.pk


def _read_back(listed: ArchiveList, made: list[Any]) -> None:
    from app.matters.models import Matter

    right = Matter.objects.onenote_archive().filter(
        pk__in=made,
        record_mode=RecordMode.ARCHIVE,
        is_open=False,
        owner__isnull=True,
        reference_number__isnull=True,
        native_reference_number__isnull=True,
        reporting_year__isnull=True,
        received_date__isnull=True,
        source_era="",
    )
    if right.count() != len(listed.teemad) or not _already(listed):
        raise ArchiveTeemadError("READ_BACK", "What was written is not the list; rolled back.")


def _remember_rows(made: list[Any]) -> None:
    rows = _row_of(made)
    for record in _records(record_kind=KIND_MATTER, matter__in=made):
        record.evidence = {**record.evidence, "row": rows[record.matter_id]}
        record.save(update_fields=["evidence", "updated_at"])


# -- undo ----------------------------------------------------------------------------


def undo(
    journal: dict[str, Any],
    *,
    apply: bool = False,
    allow_files: bool = False,
    operator_intent: str = "",
    expect_count: int = 0,
    backup_set: str = "",
) -> Result:
    """Delete exactly the journal's Teemad, or none of them.

    Refused whole when a person has done anything on one of them, whatever the
    flags; and when files have come since, unless ``allow_files``. The page rows,
    the stored bytes and the audit trail stay.
    """
    from app.matters.deletion import (
        ONENOTE_ARCHIVE_UNDO,
        plan_matter_deletion,
        undo_onenote_archive,
    )
    from app.matters.models import Matter

    listed = {row["matter_id"]: tuple(row["pages"]) for row in journal["teemad"]}
    package = journal["package_sha256"]
    done = Result(
        state="ALREADY_UNDONE",
        package_sha256=package,
        plan_sha256=journal["plan_sha256"],
        teemad=len(listed),
        pages=sum(len(pages) for pages in listed.values()),
    )
    if expect_count != len(listed):
        raise ArchiveTeemadError(
            "COUNT", f"The journal holds {len(listed)}; --expect-count says {expect_count}."
        )
    if apply:
        _authorise(intent=operator_intent, wanted=UNDO_INTENT, backup_set=backup_set)
    with run_lock(), transaction.atomic():
        # Each Teema's row, in one order: every write on a Teema takes it first.
        rows = {
            str(m.pk): m
            for m in Matter.all_objects.select_for_update(no_key=True)
            .filter(pk__in=list(listed))
            .order_by("pk")
        }
        if len(rows) == len(listed) and all(m.deleted_at for m in rows.values()):
            return done
        problems = _not_this_import(listed, rows, package)
        if problems:
            raise ArchiveTeemadError("NOT_THIS_IMPORT", _lines("The undo is refused:", problems))
        plans = {pk: plan_matter_deletion(matter) for pk, matter in rows.items()}
        touched = [
            f"{pk}: {why}" for pk, matter in rows.items() for why in _touched(matter, plans[pk])
        ]
        if touched:
            raise ArchiveTeemadError("TOUCHED", _lines("Somebody worked on these:", touched))
        done.files = sum(plan.count_of("documents.Document") for plan in plans.values())
        with_files = [pk for pk, plan in plans.items() if _has_files(plan)]
        if with_files and not allow_files:
            raise ArchiveTeemadError(
                "FILES",
                _lines(
                    f"{done.files} file(s) have come to {len(with_files)} Teemad since; "
                    "--allow-files deletes them too:",
                    with_files,
                ),
            )
        undo_onenote_archive(
            matters=[(rows[pk], plans[pk].digest) for pk in sorted(rows)],
            provenance={
                "source": ONENOTE_ARCHIVE_UNDO,
                "package_sha256": package,
                "journal_sha256": canonical_sha256(journal),
                "backup_set": backup_set.strip(),
            },
        )
        if not apply:
            transaction.set_rollback(True)
        done.applied, done.state = apply, "UNDONE" if apply else "WOULD_UNDO"
    return done


def _not_this_import(
    listed: dict[str, tuple[str, ...]], rows: dict[str, Any], package: str
) -> list[str]:
    """Why the journal does not name exactly this import's live Teemad."""
    problems = [f"{pk}: is no Teema." for pk in listed if pk not in rows]
    problems += [f"{pk}: is deleted already." for pk, m in rows.items() if m.deleted_at]
    problems += [
        f"{pk}: is not marked as made from a OneNote page any more."
        for pk, m in rows.items()
        if not m.deleted_at and not m.is_made_from_onenote_page
    ]
    recorded: dict[str, set[str]] = {}
    for matter_id, kind, key in _records(package_sha256=package).values_list(
        "matter_id", "record_kind", "record_key"
    ):
        pages = recorded.setdefault(str(matter_id), set())
        if kind == KIND_PAGE:
            pages.add(key.removeprefix("page:"))
    live = {pk for pk, m in rows.items() if not m.deleted_at}
    problems += [
        f"{pk}: its pages are not the journal's."
        for pk in live
        if recorded.get(pk) != set(listed[pk])
    ]
    problems += [
        f"{pk}: is of this import and not in the journal." for pk in recorded if pk not in listed
    ]
    return sorted(problems)


def _has_files(plan: Any) -> bool:
    return any(group.label in FILE_ROWS for group in (*plan.owned, *plan.retained))


def _files_of_no_page(matter: Any) -> int:
    """Files neither a OneNote page nor the reading of its e-mails and containers brought."""
    from app.documents.models import Document, DocumentVersion

    files = Document._base_manager.filter(matter=matter)
    versions = DocumentVersion._base_manager.filter(document__in=files)
    known = set(files.filter(legacy_imports__isnull=False).values_list("pk", flat=True))
    while True:
        parents = [
            str(pk) for pk in versions.filter(document__in=known).values_list("pk", flat=True)
        ]
        unpacked = versions.filter(source_identifier__in=parents).exclude(document__in=known)
        found = set(unpacked.values_list("document_id", flat=True))
        if not found:
            return files.exclude(pk__in=known).count()
        known |= found


def _touched(matter: Any, plan: Any) -> list[str]:
    """Everything on the Teema that neither this import nor the page import put there."""
    from app.audit.models import ChangeEvent

    why = [f"blocked, {b.code} {b.label}" for b in plan.blockers]
    why += [
        f"{group.count} × {group.label}"
        for group in (*plan.owned, *plan.retained)
        if group.label not in OWN_ROWS | FILE_ROWS
    ]
    by_people = ChangeEvent.objects.filter(matter=matter, actor__isnull=False).count()
    if by_people:
        why.append(f"{by_people} change(s) by a person")
    own_files = _files_of_no_page(matter)
    if own_files:
        why.append(f"{own_files} file(s) no OneNote page brought")
    record = _records(record_kind=KIND_MATTER, matter=matter).get()
    now = _row_of([matter.pk])[matter.pk]
    was = record.evidence.get("row") or {}
    # Only columns both know: one added by a later release was never written here.
    changed = sorted(name for name in was.keys() & now.keys() if was[name] != now[name])
    if changed or not was:
        why.append(f"changed: {', '.join(changed) or 'unknown'}")
    return why
