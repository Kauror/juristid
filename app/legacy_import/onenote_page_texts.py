"""Store the *text* of OneNote pages on their Teemad, without any file (docs/adr/0205,
amendment of 2026-12-31).

The capture import (`onenote_capture`) brings a page and its files together and
serves the live register only. This one serves the pages whose files are already
Documents, or whose Teemad are closed history: it writes the page and its links to
its Teemad, and nothing more.

What it writes, all of it in **one transaction**:

* ``LegacySourcePage`` — one per page: its text, blocks, dates and OneNote link,
  with the page XML in the source store;
* ``MatterSourcePage`` — one per (page, Teema);
* ``ImportBatch`` — one, ``ONENOTE_DESKTOP+TEXT``. Its notes are the journal: every
  row written, with a digest of what it held, and every stored object.

What it never does: replace, change or complete a page that is already here (that is
a refusal of the whole run); create a Document, a file row, a coverage mark, a change
event, a notice, a deadline or an AI job; name a person. The page's OneNote dates are
stored on the page and shown there, but they are not the Teema's activity
(`app.matters.activity` leaves these pages out).

**Undo** removes exactly the rows and objects one journal names. It refuses, and then
removes nothing, when a row is gone or differs from its digest, or when anything the
journal does not name rests on the page or on a link.

A package is made outside the repository and is never committed: it holds the
Chamber's own material. It is sealed like a capture (`onenote_capture.open_sealed`)
under its own schema, so neither import can take the other's package.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import models, transaction
from django.db.models.functions import Lower
from django.utils import timezone

from app.legacy_import import onenote_capture as capture_import
from app.legacy_import.import_storage import (
    StorageGuardError,
    StoredObject,
    discard_ours,
    hash_stored,
    verify_stored,
)
from app.legacy_import.integrity import canonical_sha256
from app.legacy_import.onenote_capture import (
    Capture,
    CaptureBackupRefused,
    CaptureError,
    CapturePage,
    CaptureStorageError,
    PageMatter,
    register_page_guids,
    register_page_titles,
)

logger = logging.getLogger(__name__)

SCHEMA = "juristid.onenote-page-texts/1"
IMPORTER_VERSION = "onenote-page-texts/1"
CONTRACT_VERSION = "adr-0205/2"
OPERATOR_INTENT = "onenote-page-texts-import"
UNDO_INTENT = "onenote-page-texts-undo"
JOURNAL_KIND = "onenote-page-texts"

#: How a pair was proven. Written to the journal, never shown.
BASIS_EXACT = "LINK_NAMES_PAGE"
BASIS_MOVED = "LINK_NAMES_PAGE_BEFORE_ITS_MOVE"
BASIS_ARCHIVE = "ARCHIVE_TEEMA_MADE_FOR_PAGE"
BASIS_REVIEWED = "PAGE_READ_AND_REVIEWED"

_MATCH_METHOD = {
    BASIS_ARCHIVE: "ONENOTE_ONLY_MATTER",
    BASIS_REVIEWED: "REVIEWED_MATCH",
}

#: A cut-off link title proves a moved page only when this much of it is there.
MOVED_TITLE_MINIMUM = 40

_PAGE_FILES = ("post.xml",)
_FILE_KIND = "FILE"


class PageTextsError(CaptureError):
    """The package, the database or the request is not in a state this may write from."""


# -- the package ----------------------------------------------------------------------


def load_package(root: Path, *, verify_all_bytes: bool = True) -> Capture:
    """Open a sealed page-text package. It may hold no file and no page without text."""
    sealed = capture_import.open_sealed(root, schema=SCHEMA, verify_all_bytes=verify_all_bytes)
    manifest = sealed.manifest
    if manifest.get("occurrences") or any(name.startswith("blobs/") for name in sealed.listed):
        raise PageTextsError("a page-text package holds no files")
    pages = [
        capture_import._page(raw, sealed.listed, files=_PAGE_FILES) for raw in manifest["pages"]
    ]
    for page in pages:
        if not page.matters:
            raise PageTextsError(f"page {page.tag}: names no Teema")
        if not page_text(page).strip():
            raise PageTextsError(f"page {page.tag}: has no text")
    if len({page.page_guid for page in pages}) != len(pages):
        raise PageTextsError("two pages share one page GUID")
    counts = {"pages": len(pages), "links": sum(len(page.matters) for page in pages)}
    if manifest.get("counts") != counts:
        raise PageTextsError(
            f"the manifest's counts {manifest.get('counts')} do not match its pages {counts}"
        )
    return Capture(
        root=sealed.root,
        capture_id=str(manifest["capture_id"]),
        package=str(manifest.get("package", "")),
        manifest_sha256=sealed.manifest_sha256,
        sums_sha256=sealed.sums_sha256,
        counts=counts,
        pages=pages,
        listed=sealed.listed,
    )


def _is_file(block: dict[str, Any]) -> bool:
    return str(block.get("kind") or "TEXT") == _FILE_KIND


def page_text(page: CapturePage) -> str:
    """The page's own words. A file's name stands in its place among the blocks, but it
    is not the page's text: a search for it would find a file that is not here."""
    return "\n".join(b["text"] for b in page.blocks if b.get("text") and not _is_file(b))


# -- planning (reads only) --------------------------------------------------------------


@dataclass
class TextPlan:
    package: Capture
    problems: list[str] = field(default_factory=list)
    #: (Teema id, page key) -> how the pair was proven.
    basis: dict[tuple[str, str], str] = field(default_factory=dict)
    #: Page key -> the row an earlier run of this import wrote from the same XML.
    present: dict[str, Any] = field(default_factory=dict)
    linked: set[tuple[str, str]] = field(default_factory=set)

    @property
    def new_pages(self) -> list[CapturePage]:
        return [p for p in self.package.pages if p.page_key not in self.present]

    @property
    def new_links(self) -> list[tuple[CapturePage, PageMatter]]:
        return [
            (page, pm)
            for page in self.package.pages
            for pm in page.matters
            if (pm.matter_id, page.page_key) not in self.linked
        ]

    def summary(self) -> dict[str, Any]:
        """Counts only: safe to print."""
        return {
            "manifest_sha256": self.package.manifest_sha256,
            "pages": self.package.counts["pages"],
            "links": self.package.counts["links"],
            "teemad": len({pm.matter_id for p in self.package.pages for pm in p.matters}),
            "pages_to_write": len(self.new_pages),
            "links_to_write": len(self.new_links),
            "pages_already_here": len(self.present),
            "links_already_here": len(self.linked),
            "proven_by": dict(sorted(Counter(self.basis.values()).items())),
            "problems": len(self.problems),
        }


def _fold(title: str) -> str:
    return re.sub(r"[\W_]+", "", title.casefold())


def _same_title(link: str, page: CapturePage) -> bool:
    """The link's own page title is this page's, or a long beginning of it (links cut titles)."""
    wanted = _fold(page.title)
    titles = {_fold(title) for title in register_page_titles(link)}
    if not wanted or len(titles) != 1:
        return False
    (title,) = titles
    return title == wanted or (len(title) >= MOVED_TITLE_MINIMUM and wanted.startswith(title))


def build_plan(package: Capture) -> TextPlan:
    """Prove every (page, Teema) pair and read what the database already holds."""
    from app.legacy_import.lovable_pilot import HISTORY_COHORTS
    from app.legacy_import.lovable_sync_models import LovableSyncState
    from app.legacy_import.source_pages import (
        PAGE_TEXT_BATCH_SYSTEM,
        LegacySourcePage,
        MatterSourcePage,
        SourceSystem,
    )
    from app.matters.models import Matter

    plan = TextPlan(package=package)
    cohorts = {capture_import.REGISTER_COHORT, *HISTORY_COHORTS}
    pairs = [(page, pm) for page in package.pages for pm in page.matters]
    keys = {page.page_key for page in package.pages}
    matter_ids = {pm.matter_id for _page, pm in pairs}
    earlier_keys = {f"p-{pm.earlier_page_guid.lower()}" for _p, pm in pairs if pm.earlier_page_guid}
    existing = {
        row.lk: row
        for row in LegacySourcePage.objects.filter(source_system=SourceSystem.ONENOTE_DESKTOP)
        .annotate(lk=Lower("page_key"))
        .filter(lk__in=keys | earlier_keys)
        .select_related("import_batch")
        .defer("derived_text", "blocks")
    }
    live = {str(pk) for pk in Matter.objects.filter(pk__in=matter_ids).values_list("pk", flat=True)}
    topics = {pm.lovable_source_id for _page, pm in pairs if pm.lovable_source_id}
    states = {str(s.source_id): s for s in LovableSyncState.objects.filter(source_id__in=topics)}

    for page in package.pages:
        row = existing.get(page.page_key)
        if row is None:
            continue
        ours = row.import_batch and row.import_batch.source_system == PAGE_TEXT_BATCH_SYSTEM
        if ours and row.source_xml_sha256 == package.listed[f"pages/{page.tag}/post.xml"]:
            plan.present[page.page_key] = row
        else:
            plan.problems.append(
                f"page {page.tag}: Juristid already holds this page; it is never replaced"
            )

    for page, pm in pairs:
        label = f"{pm.reference or pm.matter_id} (page {page.tag})"
        if pm.matter_id not in live:
            plan.problems.append(f"{label}: the Teema is not live")
            continue
        if not pm.lovable_source_id:
            problem = capture_import.archive_problem(page, pm)
            if problem:
                plan.problems.append(f"{label}: {problem}")
            else:
                plan.basis[(pm.matter_id, page.page_key)] = BASIS_ARCHIVE
            continue
        state = states.get(pm.lovable_source_id)
        if state is None or str(state.matter_id) != pm.matter_id:
            plan.problems.append(f"{label}: the Lovable topic is not this Teema's")
            continue
        if state.cohort not in cohorts:
            plan.problems.append(f"{label}: cohort {state.cohort} is not one this import serves")
            continue
        link = capture_import._stored_onenote_link(pm.matter_id, state)
        named = register_page_guids(link)
        if named == {page.page_guid}:
            basis = BASIS_EXACT
        elif pm.earlier_page_guid and named == {pm.earlier_page_guid}:
            earlier = f"p-{pm.earlier_page_guid.lower()}"
            if earlier in existing or earlier in keys:
                plan.problems.append(f"{label}: the page its link names is a page of its own")
                continue
            if not _same_title(link, page):
                plan.problems.append(f"{label}: its link names a page with another title")
                continue
            basis = BASIS_MOVED
        elif pm.reviewed:
            basis = BASIS_REVIEWED
        else:
            plan.problems.append(
                f"{label}: the Teema's stored OneNote link does not name exactly this page"
            )
            continue
        plan.basis[(pm.matter_id, page.page_key)] = basis

    wanted = {(pm.matter_id, page.page_key) for page, pm in pairs}
    plan.linked = wanted & {
        (str(matter), key)
        for matter, key in MatterSourcePage.objects.filter(
            source_page__in=[row.pk for row in plan.present.values()]
        )
        .annotate(lk=Lower("source_page__page_key"))
        .values_list("matter_id", "lk")
    }
    return plan


# -- the gates --------------------------------------------------------------------------


def _refuse_counts(what: str, actual: dict[str, int], pages: int, links: int) -> None:
    if actual != {"pages": pages, "links": links}:
        raise PageTextsError(
            f"{what} {actual['pages']} pages and {actual['links']} links; "
            f"{pages} and {links} were expected"
        )


def _refuse_unless_authorised(intent: str, wanted: str) -> None:
    capture_import.refuse_unless_enabled()
    if intent != wanted:
        raise PageTextsError(f"Type --operator-intent {wanted} to write.")


def _require_recovery_point(backup_set: str) -> None:
    problem = capture_import.backup_problem(backup_set)
    if problem:
        raise CaptureBackupRefused(problem)
    capture_import.require_stores()


# -- writing ----------------------------------------------------------------------------


def fingerprint(row: models.Model) -> str:
    """A digest of every column of ``row`` but its update stamp."""
    return canonical_sha256(
        {
            f.attname: value
            if isinstance(value := getattr(row, f.attname), list | dict | int | bool | None)
            else value.isoformat()
            if hasattr(value, "isoformat")
            else str(value)
            for f in row._meta.concrete_fields
            if f.attname != "updated_at"
        }
    )


def apply(
    plan: TextPlan,
    *,
    expect_pages: int,
    expect_links: int,
    operator_intent: str,
    expect_manifest_sha256: str,
    backup_set: str,
    label: str,
) -> dict[str, Any]:
    """Write every page and link of the package, or nothing.

    A package that is already here in full writes nothing at all, not even a batch.
    """
    package = plan.package
    _refuse_unless_authorised(operator_intent, OPERATOR_INTENT)
    if (expect_manifest_sha256 or "").strip().lower() != package.manifest_sha256:
        raise PageTextsError(
            f"The sealed manifest is {package.manifest_sha256}; "
            "pass exactly that as --expect-manifest-sha256."
        )
    _refuse_counts("The package holds", package.counts, expect_pages, expect_links)
    if plan.problems:
        raise PageTextsError(
            "The plan has problems; nothing was written:\n  " + "\n  ".join(plan.problems[:20])
        )
    if not plan.new_links and not plan.new_pages:
        return {"batch_id": "", "pages_written": 0, "links_written": 0, "nothing_to_write": True}
    _require_recovery_point(backup_set)

    stored: list[StoredObject] = []
    try:
        with transaction.atomic():
            batch = _write(package, backup_set=backup_set, label=label, stored=stored)
    except BaseException as error:  # an interruption too: no row survives, so no object may
        discard_ours(stored)
        if isinstance(error, StorageGuardError):
            raise CaptureStorageError(
                f"nothing was written: {error}", code=error.code, counts=error.counts
            ) from error
        raise
    journal = json.loads(batch.notes)
    _refresh_search({link["matter"] for link in journal["links"]})
    return {
        "batch_id": str(batch.pk),
        "pages_written": len(journal["pages"]),
        "links_written": len(journal["links"]),
        "nothing_to_write": False,
    }


def _refresh_search(matter_ids: set[str]) -> None:
    """The links' own rows follow by signal; this settles the Teemad's."""
    from app.search.indexing import indexable_matters, refresh_matters

    try:
        refresh_matters(indexable_matters().filter(pk__in=matter_ids))
    except Exception as error:
        raise PageTextsError(
            "everything committed, but refreshing the Teemad's search rows failed "
            f"({type(error).__name__}); run rebuild_search_index"
        ) from error


def _write(package: Capture, *, backup_set: str, label: str, stored: list[StoredObject]) -> Any:
    from app.legacy_import.models import ImportBatch, ReconciliationStatus
    from app.legacy_import.source_pages import (
        PAGE_TEXT_BATCH_SYSTEM,
        LegacySourcePage,
        MatterSourcePage,
        SourceMatchClass,
        SourceMatchMethod,
        SourceRelationshipKind,
    )
    from app.matters.locks import lock_matters_in_order

    lock_matters_in_order(*sorted({pm.matter_id for p in package.pages for pm in p.matters}))
    # Decided again under the locks: a Teema removed or a page written since the plan
    # stops the run here.
    plan = build_plan(package)
    if plan.problems:
        raise PageTextsError(
            "The database changed since the plan; nothing was written:\n  "
            + "\n  ".join(plan.problems[:20])
        )
    now = timezone.now()
    batch = ImportBatch.objects.create(
        source_system=PAGE_TEXT_BATCH_SYSTEM,
        source_file_name=package.package[:400],
        source_snapshot_sha256=package.manifest_sha256,
        importer_version=IMPORTER_VERSION,
        contract_version=CONTRACT_VERSION,
        started_at=now,
        source_row_count=package.counts["links"],
        matched_count=len(plan.new_links),
        reconciliation_status=ReconciliationStatus.RUNNING,
    )
    rows = dict(plan.present)
    written = []
    for page in plan.new_pages:
        rows[page.page_key] = _write_page(package, page, batch=batch, now=now, stored=stored)
        written.append(rows[page.page_key].pk)
    links = []
    for page, pm in plan.new_links:
        basis = plan.basis[(pm.matter_id, page.page_key)]
        moved = f" (link: {pm.earlier_page_guid})" if basis == BASIS_MOVED else ""
        link = MatterSourcePage.objects.create(
            matter_id=pm.matter_id,
            source_page=rows[page.page_key],
            relationship_kind=SourceRelationshipKind.PRIMARY,
            match_method=_MATCH_METHOD.get(basis, SourceMatchMethod.LOVABLE_EXACT_PAGE_GUID),
            match_class=(
                SourceMatchClass.REVIEWED
                if basis in {BASIS_MOVED, BASIS_REVIEWED}
                else SourceMatchClass.EXACT
            ),
            source_audit_reference=f"{package.capture_id}/{page.tag}{moved}"[:200],
        )
        links.append((link.pk, basis))
    verify_stored(stored)
    # The journal is read back from the database, so a digest is of what it holds.
    pages_now = LegacySourcePage.objects.in_bulk(written)
    links_now = MatterSourcePage.objects.in_bulk([pk for pk, _basis in links])
    batch.notes = json.dumps(
        {
            "kind": JOURNAL_KIND,
            "label": label,
            "backup_set": backup_set.strip(),
            "capture_id": package.capture_id,
            "sha256sums_sha256": package.sums_sha256,
            "pages": [
                {
                    "id": str(pk),
                    "row_sha256": fingerprint(pages_now[pk]),
                    "xml_key": pages_now[pk].source_xml_storage_key,
                    "xml_sha256": pages_now[pk].source_xml_sha256,
                }
                for pk in written
            ],
            "links": [
                {
                    "id": str(pk),
                    "row_sha256": fingerprint(links_now[pk]),
                    "matter": str(links_now[pk].matter_id),
                    "page": str(links_now[pk].source_page_id),
                    "basis": basis,
                }
                for pk, basis in links
            ],
        },
        sort_keys=True,
    )
    batch.finished_at = timezone.now()
    batch.reconciliation_status = ReconciliationStatus.COMPLETED
    batch.save()
    return batch


def _write_page(
    package: Capture, page: CapturePage, *, batch: Any, now: Any, stored: list[StoredObject]
) -> Any:
    from app.legacy_import.source_pages import LegacySourcePage, SourcePageRole, SourceSystem

    post_xml = package.read_page_file(page, "post.xml")
    key = f"{page.page_key}/{package.capture_id}/page.source.xml"
    capture_import._save_page_xml(key, post_xml, stored)
    text = page_text(page)
    return LegacySourcePage.objects.create(
        source_system=SourceSystem.ONENOTE_DESKTOP,
        source_page_id="{" + page.page_guid + "}",
        page_key=page.page_key,
        source_notebook=page.notebook[:200],
        source_section=page.section[:300],
        source_section_group=" / ".join(page.section_groups)[:400],
        title=page.title,
        page_level=page.level,
        page_role=SourcePageRole.UNCLEAR if page.shared else SourcePageRole.MATTER_LIKE,
        role_reason=f"Ainult lehe tekst, failideta; seotud teemasid: {len(page.matters)}",
        source_created_at=page.page_created,
        source_modified_at=page.page_modified,
        capture_id=package.capture_id[:100],
        source_xml_storage_key=key,
        source_xml_sha256=hashlib.sha256(post_xml).hexdigest(),
        derived_text=text,
        blocks=capture_import.rendered_blocks(page),
        links=[],
        onenote_hyperlink=page.onenote_hyperlink,
        reference_tokens=" ".join(sorted(set(capture_import._REFERENCE.findall(page.title))))[:300],
        text_characters=len(text),
        block_count=len(page.blocks),
        # Files *held*, as everywhere: none. The blocks still say where each one stood.
        file_count=0,
        file_bytes=0,
        first_imported_at=now,
        latest_imported_at=now,
        import_batch=batch,
    )


# -- undo -------------------------------------------------------------------------------


@dataclass
class UndoPlan:
    batch: Any
    journal: dict[str, Any]
    problems: list[str] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        return {"pages": len(self.journal["pages"]), "links": len(self.journal["links"])}

    def summary(self) -> dict[str, Any]:
        return {
            "batch_id": str(self.batch.pk),
            **self.counts,
            "already_undone": bool(self.journal.get("undone_at")),
            "problems": len(self.problems),
        }


def _resting_on(model: type[models.Model], ids: list[str], *, ours: set[str]) -> list[str]:
    """Every row, of any model, that names one of these rows and is not ours.

    Read from the models themselves, so a relation added later is asked too. The
    search index is a projection of these rows and goes with them.
    """
    out = []
    for relation in model._meta.get_fields(include_hidden=True):
        if not isinstance(relation, models.ForeignObjectRel):
            continue  # the model's own columns
        other: Any = relation.related_model
        if other._meta.app_label == "search":
            continue
        rows = other._base_manager.filter(**{f"{relation.field.name}__in": ids})
        count = rows.exclude(pk__in=ours).count() if other._meta.label in _OURS else rows.count()
        if count:
            out.append(f"{count} {other._meta.label} row(s) rest on what this import wrote")
    return out


#: The models a journal lists, so only here can a row resting on ours be ours too.
_OURS = frozenset({"legacy_import.MatterSourcePage"})


def build_undo(batch_id: str) -> UndoPlan:
    from app.legacy_import.models import ImportBatch
    from app.legacy_import.source_pages import (
        PAGE_TEXT_BATCH_SYSTEM,
        LegacySourcePage,
        MatterSourcePage,
    )

    batch = ImportBatch.objects.filter(pk=batch_id, source_system=PAGE_TEXT_BATCH_SYSTEM).first()
    journal = json.loads(batch.notes or "{}") if batch is not None else {}
    if batch is None or journal.get("kind") != JOURNAL_KIND:
        raise PageTextsError("no page-text import has that batch id")
    plan = UndoPlan(batch=batch, journal=journal)
    if journal.get("undone_at"):
        return plan
    link_ids = {entry["id"] for entry in journal["links"]}
    for model, name in ((LegacySourcePage, "pages"), (MatterSourcePage, "links")):
        entries = {entry["id"]: entry for entry in journal[name]}
        rows = {str(pk): row for pk, row in model.objects.in_bulk(list(entries)).items()}
        gone = len(entries) - len(rows)
        changed = sum(
            1 for pk, row in rows.items() if fingerprint(row) != entries[pk]["row_sha256"]
        )
        if gone:
            plan.problems.append(f"{gone} of the {name} it wrote are gone")
        if changed:
            plan.problems.append(f"{changed} of the {name} it wrote have changed since")
        plan.problems += _resting_on(model, list(entries), ours=link_ids)
    return plan


def undo(
    batch_id: str,
    *,
    expect_pages: int,
    expect_links: int,
    operator_intent: str,
    backup_set: str,
) -> dict[str, Any]:
    """Remove what one batch's journal names, or nothing. The batch and its journal stay."""
    from app.legacy_import.models import ImportBatch
    from app.legacy_import.source_pages import LegacySourcePage, MatterSourcePage
    from app.matters.locks import lock_matters_in_order

    _refuse_unless_authorised(operator_intent, UNDO_INTENT)
    plan = build_undo(batch_id)
    _refuse_counts("The journal names", plan.counts, expect_pages, expect_links)
    if plan.journal.get("undone_at"):
        # The rows are gone; an interrupted undo may have left an object behind.
        return {
            "batch_id": str(plan.batch.pk),
            "pages_removed": 0,
            "links_removed": 0,
            "objects_left": _remove_xml(plan.journal["pages"]),
        }
    if not plan.problems:
        _require_recovery_point(backup_set)
        with transaction.atomic():
            lock_matters_in_order(*sorted({entry["matter"] for entry in plan.journal["links"]}))
            ImportBatch.objects.select_for_update().get(pk=plan.batch.pk)
            page_ids = [entry["id"] for entry in plan.journal["pages"]]
            list(LegacySourcePage.objects.select_for_update().filter(pk__in=page_ids).only("pk"))
            plan = build_undo(batch_id)  # again, now that nobody can write beside it
            if not plan.problems and not plan.journal.get("undone_at"):
                link_ids = [entry["id"] for entry in plan.journal["links"]]
                MatterSourcePage.objects.filter(pk__in=link_ids).delete()
                LegacySourcePage.objects.filter(pk__in=page_ids).delete()
                plan.journal["undone_at"] = timezone.now().isoformat()
                plan.journal["undo_backup_set"] = backup_set.strip()
                plan.batch.notes = json.dumps(plan.journal, sort_keys=True)
                plan.batch.save(update_fields=["notes", "updated_at"])
    if plan.problems:
        raise PageTextsError("nothing was removed:\n  " + "\n  ".join(plan.problems))
    left = _remove_xml(plan.journal["pages"])
    _refresh_search({entry["matter"] for entry in plan.journal["links"]})
    return {
        "batch_id": str(plan.batch.pk),
        "pages_removed": plan.counts["pages"],
        "links_removed": plan.counts["links"],
        "objects_left": left,
    }


def _remove_xml(entries: list[dict[str, str]]) -> int:
    """Remove the page XML of rows that are gone. An object some row names (the pages were
    imported again) or that no longer hashes to what was stored stays. Returns how many
    the journal's keys still hold."""
    from app.legacy_import.historical_apply import legacy_source_storage
    from app.legacy_import.onenote_coverage_models import OneNotePageRevision
    from app.legacy_import.source_pages import LegacySourcePage

    storage = legacy_source_storage()
    keys = [entry["xml_key"] for entry in entries]
    named = {
        key
        for model in (LegacySourcePage, OneNotePageRevision)
        for key in model.objects.filter(source_xml_storage_key__in=keys).values_list(
            "source_xml_storage_key", flat=True
        )
    }
    present = 0
    removable = []
    for entry in entries:
        found = hash_stored(storage, entry["xml_key"])
        if found is None:
            continue
        present += 1
        if found[0] == entry["xml_sha256"] and entry["xml_key"] not in named:
            removable.append(
                StoredObject(
                    settings.LEGACY_SOURCE_STORAGE_ALIAS, entry["xml_key"], *found, ours=True
                )
            )
    return present - discard_ours(removable)
