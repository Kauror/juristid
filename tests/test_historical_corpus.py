"""The historical corpus importer, against a synthetic archive.

Nothing real is read here. `tests/synthetic_historical.py` builds nine invented
OneNote pages and the migration audit that describes them, in a temporary
directory, and every assertion below is about behaviour that decides what
happens to somebody's 2019 case file (Stage-2D brief 78).

The cases are grouped by what they protect:

* **the gate** — a source that changed since the audit ran is refused
* **the plan** — which pages become Matters, and the four reasons one does not
* **the apply** — links, Matters, the review queue, and running it twice
* **materialisation** — bytes, hashes, and formats nothing can parse
* **reading** — the case file's order, and who is allowed to see it
"""

from __future__ import annotations

import hashlib
import shutil
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from app.core.enums import Visibility
from app.documents.enums import DocumentRole, ExtractionState
from app.legacy_import.historical_apply import (
    apply_structure,
    materialise_resources,
    open_batch,
    pending_materialisations,
)
from app.legacy_import.historical_audit import AuditError, MigrationAudit
from app.legacy_import.historical_plan import PlanError, build_plan, manifest_sha256
from app.legacy_import.onenote_archive import ArchiveError, OneNoteArchive
from app.legacy_import.source_pages import (
    CandidateClass,
    CandidateState,
    HistoricalMatchCandidate,
    LegacySourcePage,
    LegacySourceResource,
    LegacySourceResourceImport,
    MatterSourcePage,
    ResourceImportState,
    SourceMatchMethod,
    SourceSystem,
)
from app.matters.enums import MatterOrigin, RecordMode
from app.matters.models import Matter
from tests import factories, synthetic_historical
from tests.break_glass import grant_to

pytestmark = pytest.mark.django_db


# -- the corpus ------------------------------------------------------------


@pytest.fixture
def corpus(tmp_path):
    return synthetic_historical.build_corpus(tmp_path / "source")


@pytest.fixture
def archive(corpus):
    return OneNoteArchive(corpus["archive_root"])


@pytest.fixture
def plan(corpus):
    return build_plan(
        excel_path=corpus["excel_path"],
        archive_root=corpus["archive_root"],
        audit_root=corpus["audit_root"],
    )


@pytest.fixture
def register(db):
    """The Excel Matters the audit's exact matches name. `2019_9` is absent."""
    return {
        reference: factories.MatterFactory(
            title=title,
            reference_year=2019,
            reference_number=int(reference.split("_")[1]),
            record_mode=RecordMode.ARCHIVE,
            origin=MatterOrigin.LEGACY_IMPORT,
        )
        for reference, title, _ in synthetic_historical.EXACT_MATCHES
        if reference != "2019_9"
    }


@pytest.fixture
def applied(register, plan, archive):
    # The register first: a plan records which register Matter each exact link
    # names, and the apply links only to that one (docs/adr/0184).
    batch = open_batch(plan, importer_version="test")
    return apply_structure(plan, batch=batch, archive=archive), batch


# -- reading the archive ---------------------------------------------------


def test_a_directory_without_the_marker_is_not_an_archive(tmp_path):
    """The Graph export has no `archive.json`, and importing it is forbidden.

    That export stored one page's HTML under 342 others and reported itself as
    PASS throughout, so the guard is a shape check rather than trust
    (Stage-2D brief 4).
    """
    (tmp_path / "onenote-juristid-export" / "pages").mkdir(parents=True)
    with pytest.raises(ArchiveError):
        OneNoteArchive(tmp_path / "onenote-juristid-export")


def test_blocks_keep_files_in_the_narrative_that_introduces_them(archive):
    page = archive.page("p-exact")
    kinds = [block.kind for block in page.blocks]
    assert kinds == ["TITLE", "TEXT", "TEXT", "FILE_ATTACHMENT", "LIST_ITEM"]

    introduction = page.blocks[2]
    attachment = page.blocks[3]
    assert "Ettepaneku eestikeelne variant" in introduction.text
    assert attachment.resource_key == "r-exact-1"
    assert attachment.ordinal > introduction.ordinal


def test_a_file_block_is_tied_to_its_resource_by_ordinal_not_by_name(archive):
    """Several real pages attach two files with the same name."""
    page = archive.page("p-signed")
    files = [block for block in page.blocks if block.is_file]
    assert [block.resource_key for block in files] == ["r-signed-1", "r-signed-2"]


def test_windows_separators_in_the_archive_resolve_on_this_host(archive):
    page = archive.page("p-exact")
    resource = page.resources[0]
    assert "\\" not in resource.relative_path
    content = archive.read_resource("p-exact", resource)
    assert hashlib.sha256(content).hexdigest() == resource.sha256


def test_the_audit_names_every_report_it_needs(tmp_path):
    (tmp_path / "half-an-audit").mkdir()
    with pytest.raises(AuditError) as error:
        MigrationAudit(tmp_path / "half-an-audit")
    assert "exact-matches.csv" in str(error.value)


# -- the gate --------------------------------------------------------------


def test_a_changed_register_refuses_to_plan(corpus):
    corpus["excel_path"].write_bytes(b"somebody edited the workbook")
    with pytest.raises(PlanError) as error:
        build_plan(
            excel_path=corpus["excel_path"],
            archive_root=corpus["archive_root"],
            audit_root=corpus["audit_root"],
        )
    assert "Excel SHA-256" in str(error.value)


def test_a_changed_archive_refuses_to_plan(corpus):
    """One byte in one attachment, and the manifest digest no longer matches."""
    target = next((corpus["archive_root"] / "pages/p-exact/resources").rglob("*.pdf"))
    target.write_bytes(target.read_bytes() + b"% edited\n")
    synthetic_historical.build_manifest(corpus["archive_root"], corpus["audit_root"])

    with pytest.raises(PlanError) as error:
        build_plan(
            excel_path=corpus["excel_path"],
            archive_root=corpus["archive_root"],
            audit_root=corpus["audit_root"],
        )
    assert "archive manifest" in str(error.value)


def test_the_manifest_digest_is_order_independent(corpus, tmp_path):
    """Sorted lines, LF, no trailing newline — the audit's own convention."""
    manifest = corpus["audit_root"] / "reports/source-integrity/archive-manifest.tsv"
    canonical = manifest_sha256(manifest)

    shuffled = tmp_path / "shuffled.tsv"
    lines = manifest.read_text(encoding="utf-8").strip("\n").split("\n")

    # Written as bytes, not text: write_text() opens in text mode, and on
    # Windows that translates the "\n" inside each CRLF again, putting
    # "\r\r\n" on disk. The digest would then differ for a reason this test
    # is not about — and only on one platform.
    shuffled_bytes = ("\r\n".join(reversed(lines)) + "\r\n").encode("utf-8")
    shuffled.write_bytes(shuffled_bytes)
    assert shuffled.read_bytes() == shuffled_bytes
    assert manifest_sha256(shuffled) == canonical


def test_the_plan_reconciles_against_the_audits_own_counts(plan):
    assert all("reconciles" in finding for finding in plan.findings)
    assert len(plan.source_pages) == 9
    assert len(plan.exact_links) == 4
    assert plan.resource_count == 6


# -- what becomes a Matter -------------------------------------------------


def test_an_unclaimed_substantive_page_becomes_a_matter(plan):
    becoming = {p.page.page_key for p in plan.onenote_only_matters}
    assert becoming == {"p-onenote-only", "p-signed"}


@pytest.mark.parametrize(
    ("page_key", "reason"),
    [
        ("p-container", "role is CATEGORY_OR_CONTAINER"),
        ("p-untitled", "untitled"),
        ("p-thin", "insubstantial"),
        ("p-candidate", "review candidate"),
        ("p-exact", "already exactly linked"),
    ],
)
def test_a_page_that_does_not_become_a_matter_says_why(plan, page_key, reason):
    page_plan = next(p for p in plan.source_pages if p.page.page_key == page_key)
    assert not page_plan.becomes_matter
    assert reason in page_plan.skip_reason


def test_the_plan_writes_nothing(plan, corpus):
    """A plan is a reading. Nothing in the database, nothing in the archive."""
    assert LegacySourcePage.objects.count() == 0
    assert Matter.objects.count() == 0
    digest = manifest_sha256(corpus["audit_root"] / "reports/source-integrity/archive-manifest.tsv")
    assert digest == plan.manifest_sha256


# -- applying --------------------------------------------------------------


def test_apply_creates_every_page_with_its_provenance(applied):
    report, _ = applied
    assert report.source_pages_created == 9
    assert report.resources_catalogued == 6

    page = LegacySourcePage.objects.get(page_key="p-exact")
    assert page.source_system == SourceSystem.ONENOTE_DESKTOP
    assert page.source_page_id == "1-aaaa1111aaaa1111aaaa1111aaaa1111"
    assert page.source_notebook == synthetic_historical.NOTEBOOK
    assert page.source_xml_sha256
    assert page.source_xml_storage_key


def test_an_exact_match_links_the_page_to_its_register_matter(applied, register):
    link = MatterSourcePage.objects.get(matter=register["2019_1"])
    assert link.source_page.page_key == "p-exact"
    assert link.match_method == SourceMatchMethod.EXCEL_EXACT_PAGE_ID
    assert link.source_audit_reference.startswith("exact-matches.csv:")


def test_one_page_may_belong_to_two_matters(applied, register):
    page = LegacySourcePage.objects.get(page_key="p-shared")
    owners = {link.matter_id for link in MatterSourcePage.objects.filter(source_page=page)}
    assert owners == {register["2019_2"].pk, register["2019_3"].pk}


def test_a_reference_the_register_does_not_contain_is_reported_not_invented(applied):
    report, _ = applied
    assert report.exact_links_unmatched == ["2019_9"]
    assert not Matter.objects.filter(reference_year=2019, reference_number=9).exists()


def test_a_onenote_only_matter_gets_no_register_reference(applied):
    matter = Matter.objects.get(title="Tolliprotseduuride töörühm")
    assert matter.reference_year is None
    assert matter.reference_number is None
    assert matter.origin == MatterOrigin.LEGACY_ONENOTE
    assert matter.record_mode == RecordMode.ARCHIVE
    assert matter.is_open is False


def test_every_undecided_candidate_lands_in_the_review_queue(applied):
    report, _ = applied
    assert report.candidates_created == 3
    assert set(HistoricalMatchCandidate.objects.values_list("candidate_class", flat=True)) == {
        CandidateClass.STRONG,
        CandidateClass.REVIEW_REQUIRED,
        CandidateClass.CONFLICT,
    }
    assert HistoricalMatchCandidate.objects.filter(state=CandidateState.PENDING).count() == 3


def test_applying_twice_changes_nothing(register, plan, archive, applied):
    before = (
        LegacySourcePage.objects.count(),
        MatterSourcePage.objects.count(),
        Matter.objects.count(),
        HistoricalMatchCandidate.objects.count(),
    )
    second = apply_structure(plan, batch=open_batch(plan, importer_version="test"), archive=archive)
    after = (
        LegacySourcePage.objects.count(),
        MatterSourcePage.objects.count(),
        Matter.objects.count(),
        HistoricalMatchCandidate.objects.count(),
    )
    assert before == after
    assert second.source_pages_created == 0
    assert second.source_pages_updated == 9
    assert second.onenote_matters_created == 0


def test_the_reading_order_ambiguity_survives_the_import(applied):
    assert LegacySourcePage.objects.get(page_key="p-ambiguous").reading_order_ambiguous
    assert not LegacySourcePage.objects.get(page_key="p-exact").reading_order_ambiguous


# -- materialising ---------------------------------------------------------


def test_materialising_stores_the_archives_own_bytes(applied, archive):
    report = materialise_resources(archive=archive, batch=applied[1])
    assert report.failures == []

    record = LegacySourceResourceImport.objects.get(resource__resource_key="r-exact-1")
    assert record.state == ResourceImportState.IMPORTED
    assert record.document.role == DocumentRole.LEGACY_MATERIAL
    assert record.document_version.sha256 == record.resource.sha256
    assert record.document_version.original_filename == "ettepanek.pdf"


def test_a_shared_page_materialises_into_both_matters(applied, archive, register):
    materialise_resources(archive=archive, batch=applied[1])
    copies = LegacySourceResourceImport.objects.filter(resource__resource_key="r-shared-1")
    assert copies.count() == 2
    assert {copy.document.matter_id for copy in copies} == {
        register["2019_2"].pk,
        register["2019_3"].pk,
    }
    # Deliberate duplication, readable as such: same source, same digest.
    assert len({copy.document_version.sha256 for copy in copies}) == 1


def test_a_signed_container_is_stored_as_itself_and_queued_for_reading(applied, archive):
    """ASiC-E keeps its own bytes (Stage-2D brief 24). Since 9.12.2026 it is
    queued like any readable file: reading it files its contents under it and
    leaves the container as it was (`test_signed_container_contents`)."""
    materialise_resources(archive=archive, batch=applied[1])
    record = LegacySourceResourceImport.objects.get(resource__resource_key="r-signed-1")
    version = record.document_version
    assert version.mime_type == "application/vnd.etsi.asic-e+zip"
    assert version.extraction_state == ExtractionState.PENDING
    assert not version.extraction_note


def test_materialising_resumes_rather_than_restarts(applied, archive):
    first = materialise_resources(archive=archive, batch=applied[1], limit=2)
    assert first.documents_created == 2
    remaining = len(pending_materialisations())

    second = materialise_resources(archive=archive, batch=applied[1])
    assert second.documents_created == remaining
    assert pending_materialisations() == []


def test_a_missing_original_fails_one_file_and_not_the_run(applied, archive, corpus):
    shutil.rmtree(corpus["archive_root"] / "pages/p-exact/resources/r-exact-1/original")
    report = materialise_resources(archive=archive, batch=applied[1])

    assert len(report.failures) == 1
    assert report.documents_created >= 5
    failed = LegacySourceResourceImport.objects.get(resource__resource_key="r-exact-1")
    assert failed.state == ResourceImportState.FAILED
    assert failed.error_code


# -- reading ---------------------------------------------------------------


def test_the_case_file_renders_in_source_order(applied, client, register, archive):
    materialise_resources(archive=archive, batch=applied[1])
    # A business reader: since docs/adr/0181 an administrator reads no case file.
    reader = factories.ReaderFactory()
    client.force_login(reader)

    link = MatterSourcePage.objects.get(matter=register["2019_1"], source_page__page_key="p-exact")
    response = client.get(f"/ajalugu/{link.pk}/")
    assert response.status_code == 200

    body = response.content.decode()
    assert body.index("Ettepaneku eestikeelne variant") < body.index("ettepanek.pdf")
    # The page's own title is the heading, not the first line of the narrative.
    assert body.count("Pakendiseaduse muutmise eelnõu") >= 1
    assert synthetic_historical.ONLY_ON_EXACT_PAGE in body


def test_the_page_xml_is_offered_as_a_download_and_never_rendered(applied, client, register):
    # A business reader: since docs/adr/0181 an administrator reads no case file.
    reader = factories.ReaderFactory()
    client.force_login(reader)
    link = MatterSourcePage.objects.get(matter=register["2019_1"], source_page__page_key="p-exact")

    page_response = client.get(f"/ajalugu/{link.pk}/")
    assert "one:Page" not in page_response.content.decode()

    download = client.get(f"/ajalugu/{link.pk}/lahtefail/")
    assert download.status_code == 200
    assert download["Content-Disposition"].startswith("attachment;")
    assert download["X-Content-Type-Options"] == "nosniff"


def test_a_historical_page_of_a_restricted_matter_is_read_by_every_reader_and_no_outsider(
    applied, client, register
):
    """Read through the Matter's own scope, like everything else.

    Since docs/adr/0181 a READER reads it exactly as the owner does; an
    administrator without a grant reads neither the page nor its XML.
    """
    matter = register["2019_1"]
    matter.visibility = Visibility.RESTRICTED
    matter.owner = factories.UserFactory()
    matter.save(update_fields=["visibility", "owner"])

    link = MatterSourcePage.objects.get(matter=matter, source_page__page_key="p-exact")

    client.force_login(factories.AdministratorFactory())
    assert client.get(f"/ajalugu/{link.pk}/").status_code == 404
    assert client.get(f"/ajalugu/{link.pk}/lahtefail/").status_code == 404

    client.force_login(matter.owner)
    as_owner = client.get(f"/ajalugu/{link.pk}/")
    assert as_owner.status_code == 200

    client.force_login(factories.ReaderFactory())
    as_reader = client.get(f"/ajalugu/{link.pk}/")
    assert as_reader.status_code == 200
    assert synthetic_historical.ONLY_ON_EXACT_PAGE in as_reader.content.decode()
    assert client.get(f"/ajalugu/{link.pk}/lahtefail/").status_code == 200


def test_a_reviewer_can_link_a_candidate_and_clicking_twice_is_harmless(applied, client, register):
    """The queue is still the administrator's; since docs/adr/0181 the Matter it
    links to needs a break-glass grant, so the reviewer holds one."""
    import datetime as dt

    from app.accounts.services import grant_break_glass

    reviewer = factories.AdministratorFactory()
    grant_break_glass(
        user=reviewer,
        granted_by=factories.DepartmentHeadFactory(),
        reason="ajaloo ülevaatus",
        duration=dt.timedelta(hours=2),
    )
    client.force_login(reviewer)
    candidate = HistoricalMatchCandidate.objects.get(candidate_class=CandidateClass.STRONG)
    candidate.matter = register["2019_1"]
    candidate.save(update_fields=["matter"])

    for _ in range(2):
        response = client.post(
            f"/haldus/ajaloo-ulevaatus/{candidate.pk}/",
            {"decision": "link", "note": "sama menetlus"},
        )
        assert response.status_code == 302

    candidate.refresh_from_db()
    assert candidate.state == CandidateState.LINKED
    assert candidate.decided_by_id == reviewer.pk
    assert (
        MatterSourcePage.objects.filter(
            matter=register["2019_1"], source_page=candidate.source_page
        ).count()
        == 1
    )


def test_a_reviewer_can_turn_a_page_into_its_own_matter_once(applied, client):
    client.force_login(grant_to(factories.AdministratorFactory()))
    candidate = HistoricalMatchCandidate.objects.get(candidate_class=CandidateClass.CONFLICT)

    for _ in range(2):
        client.post(f"/haldus/ajaloo-ulevaatus/{candidate.pk}/", {"decision": "create"})

    candidate.refresh_from_db()
    assert candidate.state == CandidateState.MATTER_CREATED
    assert (
        Matter.objects.filter(
            origin=MatterOrigin.LEGACY_ONENOTE, title=candidate.source_page.title
        ).count()
        == 1
    )


def test_the_review_queue_is_admin_work_not_legal_work(applied, client):
    client.force_login(grant_to(factories.AdministratorFactory()))
    response = client.get("/haldus/ajaloo-ulevaatus/")
    assert response.status_code == 200
    assert response.context["total"] == 3
    assert response.context["nav_active"] == "haldus"


def test_a_lawyer_cannot_reach_the_review_queue_by_typing_its_address(applied, client):
    """Unlinked is not the same as unreachable, and this route creates Matters."""
    client.force_login(factories.UserFactory())
    assert client.get("/haldus/ajaloo-ulevaatus/").status_code == 404

    candidate = HistoricalMatchCandidate.objects.first()
    assert (
        client.post(f"/haldus/ajaloo-ulevaatus/{candidate.pk}/", {"decision": "create"}).status_code
        == 404
    )
    candidate.refresh_from_db()
    assert candidate.state == CandidateState.PENDING


def test_a_historical_page_is_searchable_as_its_own_row(applied, register):
    from app.search.models import SearchDocument, SearchSourceKind
    from app.search.services import search

    # A business reader finds it; since docs/adr/0181 an administrator finds nothing.
    reader = factories.ReaderFactory()
    assert SearchDocument.objects.filter(source_kind=SearchSourceKind.LEGACY_SOURCE_PAGE).exists()

    results = search(query=synthetic_historical.ONLY_ON_ONENOTE_ONLY_PAGE, user=reader)
    kinds = {result.source_kind for result in results}
    assert SearchSourceKind.LEGACY_SOURCE_PAGE in kinds

    outsider = factories.AdministratorFactory()
    assert not search(query=synthetic_historical.ONLY_ON_ONENOTE_ONLY_PAGE, user=outsider)


# -- the command -----------------------------------------------------------


def _command_paths(corpus: dict) -> list[str]:
    return [
        "--excel",
        str(corpus["excel_path"]),
        "--archive",
        str(corpus["archive_root"]),
        "--audit",
        str(corpus["audit_root"]),
    ]


def _approved(corpus: dict) -> list[str]:
    """The plan digest an operator would have reviewed: the current plan's (docs/adr/0184)."""
    from app.legacy_import.historical_plan import build_plan, plan_digest

    plan = build_plan(
        excel_path=corpus["excel_path"],
        archive_root=corpus["archive_root"],
        audit_root=corpus["audit_root"],
    )
    return ["--expect-plan-sha256", plan_digest(plan)]


def test_the_importer_refuses_to_run_without_the_real_data_gate(corpus, settings):
    """`REAL_DATA_ALLOWED` is the switch, and it is off everywhere but the host."""
    settings.REAL_DATA_ALLOWED = False
    with pytest.raises(CommandError) as error:
        call_command("historical_import", "apply", *_command_paths(corpus))
    assert "REAL_DATA_ALLOWED" in str(error.value)
    assert LegacySourcePage.objects.count() == 0


def test_inspect_and_plan_do_not_need_the_gate(corpus, settings):
    settings.REAL_DATA_ALLOWED = False
    out = StringIO()
    call_command("historical_import", "plan", *_command_paths(corpus), stdout=out)
    assert "Historical corpus plan" in out.getvalue()
    assert LegacySourcePage.objects.count() == 0


def test_a_dry_run_exercises_apply_and_keeps_nothing(corpus, settings, register):
    settings.REAL_DATA_ALLOWED = True
    out = StringIO()
    call_command("historical_import", "dry-run", *_command_paths(corpus), stdout=out)
    assert "source pages" in out.getvalue()
    assert LegacySourcePage.objects.count() == 0
    assert not Matter.objects.filter(origin=MatterOrigin.LEGACY_ONENOTE).exists()


# -- what happened to one attachment ---------------------------------------


def test_an_attachment_says_which_of_four_things_happened_to_it(applied, archive, corpus):
    """Found by the first real import, and it was a page lying about itself.

    Six attachments in the real corpus are zero bytes in OneNote itself.
    `add_evidence_version` refuses to store an empty evidence file — correctly —
    and the page then showed them as "Kopeerimisel" for ever. A file that will
    never arrive must not read as one that is on its way.
    """
    from app.legacy_import.historical_views import _rendered_blocks

    # One attachment emptied at the source, exactly as OneNote left them.
    empty = corpus["archive_root"] / "pages/p-exact/resources/r-exact-1/original/ettepanek.pdf"
    empty.write_bytes(b"")
    LegacySourceResource.objects.filter(resource_key="r-exact-1").update(size_bytes=0)

    report = materialise_resources(archive=archive, batch=applied[1])
    # Reported as what it is, and not as a failure of the run (ENG-007).
    assert any("r-exact-1" in label for label in report.empty_at_source)
    assert not any("r-exact-1" in failure for failure in report.failures)

    link = MatterSourcePage.objects.get(source_page__page_key="p-exact")
    page = link.source_page
    records = {
        record.resource.resource_key: record
        for record in link.resource_imports.select_related("resource", "document")
    }
    resources = {resource.resource_key: resource for resource in page.resources.all()}
    blocks = _rendered_blocks(page, resources, records, readable=_readable(records))

    attachment = next(block for block in blocks if block["kind"] == "file")
    assert attachment["state"] == "empty"
    assert attachment["document"] is None


def _readable(records: dict) -> set:
    """Every document these rows name: the tests below are about the four states.

    Who may read which attachment is `source_page`'s own question, pinned in
    tests/test_related_record_visibility.py (ENG-047).
    """
    return {record.document_id for record in records.values() if record.document_id}


def test_a_materialised_attachment_reads_as_imported(applied, archive):
    from app.legacy_import.historical_views import _rendered_blocks

    materialise_resources(archive=archive, batch=applied[1])
    link = MatterSourcePage.objects.get(source_page__page_key="p-onenote-only")
    page = link.source_page
    records = {
        record.resource.resource_key: record
        for record in link.resource_imports.select_related("resource", "document")
    }
    resources = {resource.resource_key: resource for resource in page.resources.all()}

    attachment = next(
        block
        for block in _rendered_blocks(page, resources, records, readable=_readable(records))
        if block["kind"] == "file"
    )
    assert attachment["state"] == "imported"
    assert attachment["document"] is not None


def test_an_attachment_nobody_has_copied_yet_reads_as_pending(applied):
    """Not hidden. A page must not look like it had fewer materials than it does."""
    from app.legacy_import.historical_views import _rendered_blocks

    link = MatterSourcePage.objects.get(source_page__page_key="p-onenote-only")
    page = link.source_page
    resources = {resource.resource_key: resource for resource in page.resources.all()}

    attachment = next(
        block
        for block in _rendered_blocks(page, resources, {}, readable=set())
        if block["kind"] == "file"
    )
    assert attachment["state"] == "pending"


# -- the completeness gate (ENG-007) -----------------------------------------
#
# A FAILED row is bookkeeping about a file that is not in. Until 2026-09 it was
# also what made the file count as done: it was never tried again, `status`
# counted it as materialised, `verify` passed, and `materialise` and `apply`
# exited 0 over failures. The runbook backs up on the strength of `verify`, so
# every one of these is asserted through the real command and its exit status.


MISSING_ORIGINAL = "pages/p-exact/resources/r-exact-1/original"


def _run(*args: str) -> tuple[int, str]:
    """The command's exit status and everything it said, as an operator sees it."""
    out = StringIO()
    try:
        call_command("historical_import", *args, stdout=out)
    except CommandError as error:
        return 1, f"{out.getvalue()}\n{error}"
    return 0, out.getvalue()


def _materialise(corpus: dict, *extra: str) -> tuple[int, str]:
    return _run("materialise", "--archive", str(corpus["archive_root"]), *extra)


@pytest.fixture
def one_original_failed(applied, corpus):
    """r-exact-1's original is unreadable during the first run, then comes back."""
    original = corpus["archive_root"] / MISSING_ORIGINAL
    aside = corpus["archive_root"].parent / "aside"
    shutil.move(original, aside)
    rc, out = _materialise(corpus)
    shutil.move(aside, original)
    return rc, out


def test_a_run_that_fails_a_file_exits_non_zero_and_names_it(one_original_failed):
    rc, out = one_original_failed

    assert rc == 1
    assert "p-exact/r-exact-1" in out
    assert "--retry-failed" in out
    assert "Every file is in." not in out


def test_a_failed_file_is_not_tried_again_unless_asked(one_original_failed, corpus):
    """No silent retry loop: a failure is somebody's to look at first."""
    rc, out = _materialise(corpus)

    assert rc == 1, "nothing is waiting, but a file is not in: that is not success"
    assert "0 file(s) waiting" in out
    assert "Every file is in." not in out
    record = LegacySourceResourceImport.objects.get(resource__resource_key="r-exact-1")
    assert record.state == ResourceImportState.FAILED
    assert record.document is None


def test_retry_failed_brings_the_file_in_once_its_cause_is_fixed(one_original_failed, corpus):
    rc, out = _materialise(corpus, "--retry-failed")

    assert rc == 0, out
    assert "1 file(s) waiting (failed ones included)" in out
    assert "Every file is in." in out
    record = LegacySourceResourceImport.objects.get(resource__resource_key="r-exact-1")
    assert record.state == ResourceImportState.IMPORTED
    assert record.error_code == ""
    assert record.document_version.sha256 == record.resource.sha256


def test_a_retry_that_fails_again_says_so_and_stops(applied, corpus):
    """One attempt per run, even when asked to retry: the command never loops."""
    shutil.rmtree(corpus["archive_root"] / MISSING_ORIGINAL)
    assert _materialise(corpus)[0] == 1

    rc, out = _materialise(corpus, "--retry-failed")

    assert rc == 1
    assert "p-exact/r-exact-1" in out
    assert (
        LegacySourceResourceImport.objects.filter(resource__resource_key="r-exact-1").count() == 1
    )


def test_status_counts_only_imported_files_as_materialised(one_original_failed):
    imported = LegacySourceResourceImport.objects.filter(state=ResourceImportState.IMPORTED).count()

    rc, out = _run("status")

    assert rc == 0
    lines = {
        line.rsplit(None, 1)[0].strip(): line.rsplit(None, 1)[1]
        for line in out.splitlines()
        if line.startswith("  ") and line.split()[-1].replace(",", "").isdigit()
    }
    assert lines["materialised documents"] == str(imported)
    assert lines["failed, not in"] == "1"
    assert lines["still to materialise"] == "0"
    assert "p-exact/r-exact-1" in out


def test_verify_fails_while_a_file_is_not_in_and_passes_once_it_is(one_original_failed, corpus):
    rc, out = _run("verify")
    assert rc == 1
    assert "failed to copy and are not in" in out
    assert "p-exact/r-exact-1" in out

    assert _materialise(corpus, "--retry-failed")[0] == 0

    rc, out = _run("verify")
    assert rc == 0, out
    assert "every check passed" in out


def test_verify_fails_while_originals_have_not_been_copied_at_all(applied):
    rc, out = _run("verify")

    assert rc == 1
    assert "not materialised yet" in out


def test_an_attachment_empty_in_the_source_is_reported_and_never_retried(applied, corpus):
    """The six zero-byte OneNote attachments: a fact about the source, not a failure.

    They can never be stored (`add_evidence_version` refuses an empty file), so
    a run neither turns red over them nor tries them again — not even when
    asked to retry — and the completeness gate reports them rather than
    failing on them for ever.
    """
    (corpus["archive_root"] / MISSING_ORIGINAL / "ettepanek.pdf").write_bytes(b"")
    LegacySourceResource.objects.filter(resource_key="r-exact-1").update(size_bytes=0)

    rc, out = _materialise(corpus)
    assert rc == 0, out
    assert "empty in the source, nothing to copy: p-exact/r-exact-1" in out
    assert "1 attachment(s) are empty in the source" in out

    rc, out = _materialise(corpus, "--retry-failed")
    assert rc == 0, out
    assert "0 file(s) waiting (failed ones included)" in out

    rc, out = _run("status")
    assert "empty in the source" in out
    rc, out = _run("verify")
    assert rc == 0, out
    assert "p-exact/r-exact-1" in out


def test_apply_exits_non_zero_when_a_page_fails(corpus, settings, register, monkeypatch):
    """What did import stays committed; what did not is named, and the run is red."""
    from app.legacy_import import historical_apply

    settings.REAL_DATA_ALLOWED = True
    real = historical_apply._upsert_source_page

    def fails_one_page(page_plan, **kwargs):
        if page_plan.page.page_key == "p-exact":
            raise OSError("synthetic")
        return real(page_plan, **kwargs)

    monkeypatch.setattr(historical_apply, "_upsert_source_page", fails_one_page)
    rc, out = _run("apply", *_command_paths(corpus), *_approved(corpus))

    assert rc == 1
    assert "p-exact: OSError" in out
    assert "Structure imported." not in out
    assert LegacySourcePage.objects.exists()
    assert not LegacySourcePage.objects.filter(page_key="p-exact").exists()


def test_a_dry_run_that_meets_failures_exits_non_zero(corpus, settings, register, monkeypatch):
    from app.legacy_import import historical_apply

    settings.REAL_DATA_ALLOWED = True
    real = historical_apply._upsert_source_page

    def fails_one_page(page_plan, **kwargs):
        if page_plan.page.page_key == "p-exact":
            raise OSError("synthetic")
        return real(page_plan, **kwargs)

    monkeypatch.setattr(historical_apply, "_upsert_source_page", fails_one_page)
    rc, out = _run("dry-run", *_command_paths(corpus))

    assert rc == 1
    assert "p-exact: OSError" in out
    assert LegacySourcePage.objects.count() == 0
