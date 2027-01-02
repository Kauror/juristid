"""Closed archive Teemad for OneNote pages no Teema has (docs/adr/0285): the import and
its undo. Every title, name and page is invented."""

from __future__ import annotations

import datetime as dt
import json
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from app.audit.models import ChangeEvent, SecurityAuditEvent
from app.documents.enums import ExtractionState
from app.documents.models import Document, DocumentVersion
from app.documents.services import add_evidence_version, evidence_storage
from app.legacy_import import onenote_archive_teemad as archive
from app.legacy_import.models import EvidencePilotRecord
from app.legacy_import.onenote_archive_teemad import ArchiveTeemadError
from app.legacy_import.source_pages import LegacySourcePage, MatterSourcePage
from app.matters import deletion
from app.matters.entry_services import add_entry
from app.matters.enums import MatterOrigin, RecordMode
from app.matters.matter_edit_services import set_matter_title
from app.matters.models import Matter
from tests import factories
from tests import synthetic_corpus as corpus
from tests.backup_proof import mount_backup_set, set_name, write_backup_set
from tests.lovable_contract.juristid_only import _onenote
from tests.refusals import refused as refusal_of

pytestmark = pytest.mark.django_db


def guid(n: int) -> str:
    return f"{n:08X}-AAAA-4BBB-8CCC-0123456789AB"


def document(*teemad: dict[str, Any], **changes: Any) -> dict[str, Any]:
    rows = list(teemad) or [
        {"title": "Vana leht esimene", "pages": [guid(1)], "year": 2017},
        {"title": "Vana leht teine", "pages": [guid(2), "{" + guid(3).lower() + "}"]},
        {"title": "Vana leht kolmas", "pages": [guid(4)], "date": "2016-05-31"},
    ]
    return {"format": archive.LIST_FORMAT, "expected_count": len(rows), "teemad": rows, **changes}


def page_row(n: int) -> LegacySourcePage:
    now = timezone.now()
    return LegacySourcePage.objects.create(
        source_system="ONENOTE_DESKTOP",
        source_page_id="{" + guid(n) + "}",
        page_key="p-" + guid(n).lower(),
        title=f"Näidisleht {n}",
        first_imported_at=now,
        latest_imported_at=now,
    )


class Run:
    """The command's two modes with every authorisation, as the operator types them."""

    def __init__(self, root: Path, backup_set: str) -> None:
        self.root, self.backup_set = root, backup_set
        self.listed = self.write(document())

    def write(self, body: Any) -> archive.ArchiveList:
        path = self.root / f"list-{uuid.uuid4().hex}.json"
        path.write_text(json.dumps(body), encoding="utf-8")
        self.path = path
        return archive.load_list(path)

    def create(self, listed: archive.ArchiveList | None = None, **overrides: Any) -> archive.Result:
        listed = listed or self.listed
        plan = archive.create(listed).plan_sha256
        self.journal = self.root / f"journal-{uuid.uuid4().hex}.json"
        return archive.create(
            listed,
            **{
                "apply": True,
                "operator_intent": archive.OPERATOR_INTENT,
                "expect_package_sha256": listed.sha256,
                "expect_plan_sha256": plan,
                "backup_set": self.backup_set,
                "journal": self.journal,
                **overrides,
            },
        )

    def undo(self, **overrides: Any) -> archive.Result:
        return archive.undo(
            archive.load_journal(self.journal),
            **{
                "apply": True,
                "operator_intent": archive.UNDO_INTENT,
                "expect_count": 3,
                "backup_set": self.backup_set,
                **overrides,
            },
        )


@pytest.fixture
def run(tmp_path, settings, onenote_backup_set) -> Run:
    settings.REAL_DATA_ALLOWED = True
    return Run(tmp_path, onenote_backup_set)


def refused(code: str, call: Any, *args: Any, **kwargs: Any) -> ArchiveTeemadError:
    with pytest.raises(ArchiveTeemadError) as raised:
        call(*args, **kwargs)
    assert raised.value.code == code, raised.value
    return raised.value


def nothing_made() -> bool:
    return not Matter.all_objects.exists() and not EvidencePilotRecord.objects.exists()


# -- the list --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        [],
        document(format="muu/1"),
        document(extra=1),
        document(expected_count=2),
        document(expected_count=True),
        {"format": archive.LIST_FORMAT, "expected_count": 0, "teemad": []},
        document({"title": " ", "pages": [guid(1)]}),
        document({"title": "x" * 501, "pages": [guid(1)]}),
        document({"title": "rida\u0007", "pages": [guid(1)]}),
        document({"title": "A", "pages": []}),
        document({"title": "A", "pages": ["mitte-guid"]}),
        document({"title": "A"}),
        document({"title": "A", "source": ""}),
        document({"title": "A", "source": "kaust"}),
        document({"title": "A", "source": "Kaust/1"}),
        document({"title": "A", "source": 1}),
        document({"title": "A", "source": "kaust/1", "pages": [guid(1)]}),
        document({"title": "A", "source": "kaust/1"}, {"title": "B", "source": "kaust/1"}),
        document({"title": "A", "pages": guid(1)}),
        document({"title": "A", "pages": [guid(1), guid(1).lower()]}),
        document({"title": "A", "pages": [guid(1)]}, {"title": "B", "pages": [guid(1)]}),
        document({"title": "A", "pages": [guid(1)], "year": "2017"}),
        document({"title": "A", "pages": [guid(1)], "year": 1899}),
        document({"title": "A", "pages": [guid(1)], "date": "31.05.2016"}),
        document({"title": "A", "pages": [guid(1)], "omanik": "keegi"}),
    ],
)
def test_a_malformed_list_is_refused(tmp_path, body):
    path = tmp_path / "list.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    refused("LIST_SHAPE", archive.load_list, path)


def test_an_unreadable_list_is_refused(tmp_path):
    refused("LIST_UNREADABLE", archive.load_list, tmp_path / "puudub.json")
    (tmp_path / "x.json").write_text("{", encoding="utf-8")
    refused("LIST_UNREADABLE", archive.load_list, tmp_path / "x.json")


def test_a_refusal_names_rows_and_never_a_title(tmp_path):
    path = tmp_path / "list.json"
    path.write_text(json.dumps(document({"title": "Salajane", "pages": ["x"]})), encoding="utf-8")
    assert "Salajane" not in str(refused("LIST_SHAPE", archive.load_list, path))


# -- create ----------------------------------------------------------------------------


def test_the_rehearsal_counts_and_writes_nothing(run):
    factories.MatterFactory(title="Vana leht teine")
    before = ChangeEvent.objects.count()
    done = archive.create(run.listed)
    assert (done.state, done.applied) == ("WOULD_CREATE", False)
    assert (done.teemad, done.pages, done.pages_linked, done.same_title) == (3, 4, 0, 1)
    assert Matter.all_objects.count() == 1
    assert not EvidencePilotRecord.objects.exists()
    assert ChangeEvent.objects.count() == before
    assert archive.create(run.listed).plan_sha256 == done.plan_sha256


def test_the_teemad_are_closed_archive_rows_that_claim_nothing(run):
    assert run.create().state == "CREATED"
    made = {m.title: m for m in Matter.objects.onenote_archive()}
    assert set(made) == {"Vana leht esimene", "Vana leht teine", "Vana leht kolmas"}
    for matter in made.values():
        assert (matter.origin, matter.record_mode) == (
            MatterOrigin.LEGACY_ONENOTE,
            RecordMode.ARCHIVE,
        )
        assert matter.is_open is False and matter.is_onenote_archive
        assert not matter.display_reference
        for empty in (
            "owner",
            "reporting_year",
            "received_date",
            "reference_year",
            "reference_number",
            "native_reference_number",
            "response_deadline",
            "closed_at",
        ):
            assert getattr(matter, empty) is None, empty
        assert matter.source_era == ""
    # A year or a date the list gives is evidence, on the import record alone.
    record = made["Vana leht esimene"].evidence_pilot_records.get(record_kind="MATTER")
    assert record.evidence["year"] == 2017
    record = made["Vana leht kolmas"].evidence_pilot_records.get(record_kind="MATTER")
    assert record.evidence["date"] == "2016-05-31"
    # Every page names its one Teema, for the capture import to prove.
    pages = EvidencePilotRecord.objects.filter(record_kind="PAGE")
    assert {r.record_key: r.matter.title for r in pages} == {
        f"page:{guid(1)}": "Vana leht esimene",
        f"page:{guid(2)}": "Vana leht teine",
        f"page:{guid(3)}": "Vana leht teine",
        f"page:{guid(4)}": "Vana leht kolmas",
    }
    assert not ChangeEvent.objects.filter(actor__isnull=False).exists()


def test_the_journal_names_exactly_the_teemad_and_no_title(run):
    run.create()
    text = run.journal.read_text(encoding="utf-8")
    body = archive.load_journal(run.journal)
    assert {row["matter_id"] for row in body["teemad"]} == {
        str(pk) for pk in Matter.objects.onenote_archive().values_list("pk", flat=True)
    }
    assert body["backup_set"] == run.backup_set
    assert "Vana leht" not in text


def test_a_second_run_says_already_done(run):
    run.create()
    before = (Matter.objects.count(), EvidencePilotRecord.objects.count())
    assert archive.create(run.listed).state == "ALREADY_DONE"
    again = archive.create(run.listed, apply=True)
    assert (again.state, again.applied) == ("ALREADY_DONE", False)
    assert (Matter.objects.count(), EvidencePilotRecord.objects.count()) == before


def test_a_list_that_is_only_partly_there_is_refused(run):
    run.create()
    deletion.delete_matter(matter=Matter.objects.first(), actor=None, expected_digest=None)
    refused("PARTIAL", archive.create, run.listed)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"operator_intent": ""}, "NO_INTENT"),
        ({"operator_intent": archive.UNDO_INTENT}, "NO_INTENT"),
        ({"expect_package_sha256": ""}, "NOT_APPROVED"),
        ({"expect_package_sha256": "0" * 64}, "NOT_APPROVED"),
        ({"expect_plan_sha256": ""}, "NOT_APPROVED"),
        ({"expect_plan_sha256": "0" * 64}, "NOT_APPROVED"),
        ({"journal": ""}, "NO_JOURNAL"),
    ],
)
def test_a_write_needs_every_authorisation(run, change, code):
    refused(code, run.create, **change)
    assert nothing_made()
    assert not run.journal.exists()


def test_a_write_is_off_where_real_data_is(run, settings):
    settings.REAL_DATA_ALLOWED = False
    refused("REAL_DATA_OFF", run.create)
    assert nothing_made()


def test_a_write_needs_a_proven_backup_set(run, monkeypatch, tmp_path):
    with pytest.raises(ArchiveTeemadError):
        run.create(backup_set="")
    with pytest.raises(ArchiveTeemadError):
        run.create(backup_set="sets/20200101T000000Z")
    taken = dt.datetime.now(dt.UTC).replace(microsecond=0) - dt.timedelta(minutes=4)
    unverified = write_backup_set(tmp_path / "other", taken=taken, marker=False)
    mount_backup_set(monkeypatch, unverified)
    with pytest.raises(ArchiveTeemadError):
        run.create(backup_set=set_name(taken))
    assert nothing_made()
    assert not run.journal.exists()


def test_a_failure_part_way_leaves_neither_teemad_nor_journal(run, monkeypatch):
    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("katkestus")

    monkeypatch.setattr(archive, "_remember_rows", fail)
    with pytest.raises(RuntimeError):
        archive.create(run.listed)
    monkeypatch.undo()
    assert nothing_made()


def test_the_journal_is_a_new_file_and_never_overwritten(run, tmp_path):
    taken = tmp_path / "vana.json"
    taken.write_text("alles", encoding="utf-8")
    refused("JOURNAL", run.create, journal=taken)
    assert taken.read_text(encoding="utf-8") == "alles"
    assert nothing_made()


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_a_failure_after_the_journal_removes_it(run, monkeypatch):
    real = archive._Journal.write

    def write_then_fail(self: Any, body: Any) -> None:
        real(self, body)
        raise RuntimeError("katkestus")

    monkeypatch.setattr(archive._Journal, "write", write_then_fail)
    with pytest.raises(RuntimeError):
        run.create()
    assert nothing_made()
    assert not run.journal.exists()


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_the_journal_stays_after_a_commit(run):
    run.create()
    assert run.journal.exists()


def test_a_page_juristid_holds_unlinked_is_linked(run):
    page = page_row(2)
    done = run.create()
    assert done.pages_linked == 1
    link = MatterSourcePage.objects.get(source_page=page)
    assert link.matter.title == "Vana leht teine"
    assert link.match_method == "ONENOTE_ONLY_MATTER"


def test_a_page_that_has_a_teema_refuses_the_whole_list(run):
    MatterSourcePage.objects.create(
        matter=factories.MatterFactory(), source_page=page_row(4), match_method="MANUAL"
    )
    assert "row 3" in str(refused("PAGES_TAKEN", archive.create, run.listed))
    assert not Matter.objects.onenote_archive().exists()


def test_a_page_another_list_archived_refuses_the_whole_list(run):
    run.create()
    other = run.write(document({"title": "Sama leht uuesti", "pages": [guid(3)]}))
    refused("PAGES_TAKEN", archive.create, other)
    assert Matter.objects.count() == 3


def test_a_subject_without_a_page_is_made_and_taken_back_the_same_way(run):
    """A finished subject known only from file folders (docs/adr/0285, amendment)."""
    listed = run.write(
        document(
            {"title": "Kausta teema (2016–2017)", "source": "kaust/1", "year": 2016},
            {"title": "Kausta teine teema (2018)", "source": "kaust/2"},
            {"title": "Lehe teema", "pages": [guid(1)]},
        )
    )
    made = run.create(listed)
    assert (made.state, made.teemad, made.pages) == ("CREATED", 3, 1)
    assert Matter.objects.onenote_archive().filter(is_open=False, owner=None).count() == 3
    assert not Matter.objects.without_onenote_archive().exists()
    assert archive.create(listed).state == "ALREADY_DONE"

    again = run.write(document({"title": "Sama kaust", "source": "kaust/2"}))
    refused("PAGES_TAKEN", archive.create, again)

    assert run.undo().state == "UNDONE"
    assert not Matter.objects.exists()
    assert archive.create(again).state == "WOULD_CREATE"


def test_a_page_the_register_names_refuses_the_whole_list(run, monkeypatch):
    from app.legacy_import import onenote_coverage

    real = onenote_coverage.register_page_map()
    named = type("Map", (), {**vars(real), "pages": {guid(1).lower(): object()}})()
    monkeypatch.setattr(onenote_coverage, "register_page_map", lambda: named)
    refused("PAGES_TAKEN", archive.create, run.listed)


# -- undo ------------------------------------------------------------------------------


def test_the_undo_takes_back_exactly_the_journals_teemad(run):
    other = factories.MatterFactory()
    run.create()
    ids = set(Matter.objects.onenote_archive().values_list("pk", flat=True))
    dry = run.undo(apply=False)
    assert (dry.state, dry.applied) == ("WOULD_UNDO", False)
    assert Matter.objects.onenote_archive().count() == 3
    assert run.undo().state == "UNDONE"
    assert list(Matter.objects.values_list("pk", flat=True)) == [other.pk]
    assert not EvidencePilotRecord.objects.exists()
    events = SecurityAuditEvent.objects.filter(event_type="MATTER_DELETED")
    assert {e.subject_id for e in events} == ids
    assert {e.detail["provenance"]["source"] for e in events} == {deletion.ONENOTE_ARCHIVE_UNDO}
    assert {e.actor for e in events} == {None}
    assert run.undo().state == "ALREADY_UNDONE"
    # The same list can be created again.
    assert run.create().state == "CREATED"


def test_the_undo_keeps_a_page_row_it_did_not_make(run):
    page = page_row(2)
    run.create()
    run.undo()
    assert LegacySourcePage.objects.filter(pk=page.pk).exists()


def _title(matter, person):
    set_matter_title(matter=matter, value="Uus pealkiri", actor=person)


def _entry(matter, person):
    add_entry(matter=matter, body="Sünteetiline märge", author=person)


def _quiet_column(matter, person):
    Matter.objects.filter(pk=matter.pk).update(received_date=dt.date(2016, 1, 1))


@pytest.mark.parametrize("touch", [_title, _entry, _quiet_column])
def test_the_undo_is_refused_whole_once_a_person_touched_one(run, specialist, touch):
    run.create()
    touch(Matter.objects.onenote_archive().first(), specialist)
    refused("TOUCHED", run.undo)
    refused("TOUCHED", run.undo, allow_files=True)
    assert Matter.objects.onenote_archive().count() == 3


def test_files_the_pages_brought_need_the_flag(run):
    run.create()
    matter = Matter.objects.onenote_archive().first()
    _onenote(matter, 1)
    error = refused("FILES", run.undo)
    assert str(matter.pk) in str(error)
    assert Matter.objects.onenote_archive().count() == 3
    keys = list(DocumentVersion.objects.values_list("storage_key", flat=True))
    done = run.undo(allow_files=True)
    assert (done.state, done.files) == ("UNDONE", 1)
    assert not Document.objects.filter(matter=matter).exists()
    # The bytes stay as orphans, so a restored database finds them.
    assert keys and all(evidence_storage().exists(key) for key in keys)


def test_what_the_nightly_reading_unpacked_goes_with_the_pages_files(run, extract):
    run.create()
    matter = Matter.objects.onenote_archive().first()
    _onenote(matter, 1)
    page_file = Document.objects.get(matter=matter)
    letter = add_evidence_version(
        document=page_file,
        content=corpus.consultation_eml(),
        original_filename="kiri.eml",
        mime_type="message/rfc822",
        uploaded_by=None,
        extraction_state=ExtractionState.PENDING,
    )
    extract(letter)
    assert Document.objects.filter(matter=matter).count() == 3
    refused("FILES", run.undo)
    done = run.undo(allow_files=True)
    assert (done.state, done.files) == ("UNDONE", 3)


def test_a_file_a_person_added_refuses_even_with_the_flag(run, capture_evidence, pdf_bytes):
    run.create()
    capture_evidence(
        Matter.objects.onenote_archive().first(), pdf_bytes, "fail.pdf", "application/pdf"
    )
    refused("TOUCHED", run.undo, allow_files=True)
    assert Matter.objects.onenote_archive().count() == 3


def test_a_partly_deleted_import_is_not_undone(run):
    run.create()
    deletion.delete_matter(matter=Matter.objects.first(), actor=None, expected_digest=None)
    refused("NOT_THIS_IMPORT", run.undo)
    assert Matter.objects.count() == 2


def test_an_altered_journal_is_refused(run):
    run.create()
    body = json.loads(run.journal.read_text(encoding="utf-8"))
    body["teemad"].pop()
    run.journal.write_text(json.dumps(body), encoding="utf-8")
    refused("JOURNAL", archive.load_journal, run.journal)


@pytest.mark.parametrize("which", ["fewer", "stranger"])
def test_a_journal_that_is_not_exactly_the_import_is_refused(run, which):
    run.create()
    body = archive.load_journal(run.journal)
    if which == "fewer":
        body["teemad"].pop()
    else:
        body["teemad"][0]["matter_id"] = str(factories.MatterFactory().pk)
    with pytest.raises(ArchiveTeemadError) as raised:
        archive.undo(body, expect_count=len(body["teemad"]))
    assert raised.value.code == "NOT_THIS_IMPORT"


@pytest.mark.parametrize(
    ("change", "code"),
    [({"operator_intent": archive.OPERATOR_INTENT}, "NO_INTENT"), ({"expect_count": 2}, "COUNT")],
)
def test_the_undo_needs_its_own_authorisation(run, change, code):
    run.create()
    refused(code, run.undo, **change)
    with pytest.raises(ArchiveTeemadError):
        run.undo(backup_set="")
    assert Matter.objects.onenote_archive().count() == 3


def test_the_door_takes_only_marked_teemad_and_its_own_provenance():
    matter = factories.ArchiveMatterFactory(origin=MatterOrigin.LEGACY_ONENOTE)
    digest = deletion.plan_matter_deletion(matter).digest
    right = {"source": deletion.ONENOTE_ARCHIVE_UNDO}
    for provenance in (right, {}, {"source": "LOVABLE_REPLACEMENT"}):
        with refusal_of(deletion.DELETION_REFUSED):
            deletion.undo_onenote_archive(matters=[(matter, digest)], provenance=provenance)
    assert Matter.objects.filter(pk=matter.pk).exists()


def test_only_the_import_opens_the_undo_door():
    root = Path(__file__).resolve().parent.parent / "app"
    callers = [
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if path.name != "deletion.py"
        and re.search(r"(?<![\w.])undo_onenote_archive\(", path.read_text(encoding="utf-8"))
    ]
    assert callers == ["legacy_import/onenote_archive_teemad.py"]


# -- the command -----------------------------------------------------------------------


def test_the_command_from_rehearsal_to_undo(run, tmp_path, capsys):
    def go(*arguments: str) -> dict[str, Any]:
        call_command("onenote_archive_teemad", *arguments)
        out = capsys.readouterr().out
        assert "Vana leht" not in out
        return json.loads(out)

    listed, journal = str(run.path), str(tmp_path / "paevik.json")
    dry = go("create", "--list", listed)
    assert dry["state"] == "WOULD_CREATE"
    approved = (
        "--apply",
        "--journal",
        journal,
        "--expect-package-sha256",
        dry["package_sha256"],
        "--expect-plan-sha256",
        dry["plan_sha256"],
        "--backup-set",
        run.backup_set,
        "--operator-intent",
        "onenote-archive-teemad",
    )
    assert go("create", "--list", listed, *approved)["state"] == "CREATED"
    assert go("create", "--list", listed, *approved)["state"] == "ALREADY_DONE"
    undo = ("undo", "--journal", journal, "--expect-count", "3")
    assert go(*undo)["state"] == "WOULD_UNDO"
    write = ("--apply", "--backup-set", run.backup_set)
    write += ("--operator-intent", "onenote-archive-teemad-undo")
    assert go(*undo, *write)["state"] == "UNDONE"
    assert go(*undo, *write)["state"] == "ALREADY_UNDONE"


def test_the_command_says_why_it_refused(run):
    with pytest.raises(CommandError, match="needs --list"):
        call_command("onenote_archive_teemad", "create")
    with pytest.raises(CommandError, match="NO_INTENT"):
        call_command("onenote_archive_teemad", "create", "--list", str(run.path), "--apply")
