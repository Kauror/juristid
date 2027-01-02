"""«Failid teemata»: files that belong to no Teema, and tying them to one (docs/adr/0289)."""

from __future__ import annotations

import csv
import datetime as dt
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.urls import reverse

from app.core.authorization import without_restricted
from app.core.errors import DomainError
from app.documents import loose_files
from app.documents.enums import DocumentRole, ExtractionState
from app.documents.loose_models import LooseFile
from app.documents.management.commands import nightly_read_documents
from app.documents.models import Document, DocumentVersion
from app.documents.references import referenced_storage_keys
from app.documents.services import add_evidence_version, create_document, evidence_storage
from app.documents.upload_body import BytesBody
from app.matters.closure_services import close_matter
from app.matters.deletion import permanently_delete_matter, plan_matter_deletion
from app.mcp_server import readers
from app.submissions.models import Submission
from app.workflow.enums import Disposition

pytestmark = pytest.mark.django_db


def keep(name="KMS_eelnou-2019.txt", content=b"Kaibemaksuseaduse muutmine", **given):
    given.setdefault("folder", "Muud teemad/Maksud")
    given.setdefault("document_date", dt.date(2019, 3, 14))
    given.setdefault("batch", "proov")
    given.setdefault("mime_type", "text/plain")
    return loose_files.store(body=BytesBody(content), filename=name, **given)


def read(file):
    loose_files.read_file(file)
    file.refresh_from_db()
    return file


def listed(client, **params):
    page = client.get(reverse("submissions:loose_files"), params)
    assert page.status_code == 200
    return [file.original_filename for file in page.context["page"].object_list]


# -- finding ---------------------------------------------------------------------------


def test_a_file_is_found_by_its_name_folder_and_text(signed_in):
    read(keep())
    keep("leping.txt", b"Muu asi", folder="Projektid")
    for term in ("käibemaksuseadus", "Kaibemaksuseaduse"):
        found = listed(signed_in, q=term)
        # The stem the Estonian dictionary makes needs the letters as they are written.
        assert found == ([] if term.startswith("kä") else ["KMS_eelnou-2019.txt"])
    assert listed(signed_in, q="eelnou") == ["KMS_eelnou-2019.txt"]
    assert listed(signed_in, q="maksud") == ["KMS_eelnou-2019.txt"]
    assert listed(signed_in, q="projekt") == ["leping.txt"]
    assert listed(signed_in, q="muutmise") == ["KMS_eelnou-2019.txt"]


def test_the_year_filter_and_an_unknown_date(signed_in):
    keep()
    keep("kuupaevata.txt", b"teine", document_date=None)
    assert listed(signed_in, aasta="2019") == ["KMS_eelnou-2019.txt"]
    assert listed(signed_in, aasta="teadmata") == ["kuupaevata.txt"]
    assert listed(signed_in, aasta="²019") == ["KMS_eelnou-2019.txt", "kuupaevata.txt"]


def test_the_folder_filter_takes_the_folder_and_nothing_that_mentions_it(signed_in):
    keep("a.txt", b"Pakendid", folder="Pakendid")
    read(keep("b.txt", b"Siin on juttu: Pakendid", folder="Maksud"))
    keep("c.txt", b"c", folder="Pakendid / 2019")
    assert len(listed(signed_in, q="Pakendid")) == 3
    assert listed(signed_in, kaust="Pakendid") == ["a.txt"]
    page = signed_in.get(reverse("submissions:loose_files")).content.decode()
    assert '<option value="Pakendid / 2019"' in page and "?kaust=Pakendid" in page


def test_tying_returns_to_the_folder_while_it_has_files(signed_in, normal_matter):
    first, second = keep("a.txt", b"a", folder="Pakendid"), keep("b.txt", b"b", folder="Pakendid")
    address = reverse("submissions:loose_files")
    for file, back in ((first, f"{address}?kaust=Pakendid"), (second, address)):
        sent = {"failid": file.pk, "teema": normal_matter.pk, "paring": "kaust=Pakendid"}
        assert signed_in.post(reverse("submissions:loose_tie"), sent)["Location"] == back


def test_the_tab_is_there_only_while_there_are_files(signed_in):
    address = reverse("submissions:loose_files")
    assert address not in signed_in.get(reverse("submissions:sent")).content.decode()
    assert address not in signed_in.get(reverse("matters:matter_list")).content.decode()
    keep()
    assert address in signed_in.get(reverse("submissions:sent")).content.decode()
    assert address in signed_in.get(reverse("matters:matter_list")).content.decode()


# -- tying -----------------------------------------------------------------------------


def test_several_files_go_to_a_teema_and_become_its_documents(signed_in, specialist, normal_matter):
    files = [keep(), keep("kiri.eml", b"From: a@b.ee\n\nTere", mime_type="message/rfc822")]
    answer = signed_in.post(
        reverse("submissions:loose_tie"),
        {"failid": [file.pk for file in files], "teema": normal_matter.pk, "paring": "q=kms"},
    )
    assert answer.url == reverse("submissions:loose_files") + "?q=kms"
    documents = sorted(Document.objects.filter(matter=normal_matter), key=lambda d: d.title)
    assert [(d.title, d.role) for d in documents] == [
        ("KMS_eelnou-2019.txt", DocumentRole.LEGACY_MATERIAL),
        ("kiri.eml", DocumentRole.ORIGINAL_EMAIL),
    ]
    version = documents[0].current_version
    assert version.source_path == "Muud teemad/Maksud"
    assert version.acquired_at.astimezone().date() in {dt.date(2019, 3, 13), dt.date(2019, 3, 14)}
    assert version.extraction_state == ExtractionState.PENDING
    assert version.storage_key != files[0].storage_key
    files[0].refresh_from_db()
    assert files[0].tied_by == specialist
    assert listed(signed_in) == []
    assert sorted(listed(signed_in, seotud="jah")) == ["KMS_eelnou-2019.txt", "kiri.eml"]
    assert not Submission.objects.exists()


def test_a_closed_teema_takes_an_old_file_and_gives_it_back(signed_in, specialist, normal_matter):
    normal_matter = close_matter(
        matter=normal_matter, disposition=Disposition.COMPLETED, actor=specialist
    )
    assert not normal_matter.is_open
    file = keep()
    loose_files.tie_files(files=[file], matter=normal_matter, actor=specialist)
    assert Document.objects.live().filter(matter=normal_matter).count() == 1
    signed_in.post(reverse("submissions:loose_untie", args=[file.pk]))
    assert not Document.objects.live().filter(matter=normal_matter).exists()
    assert listed(signed_in) == ["KMS_eelnou-2019.txt"]
    again = loose_files.tie_files(files=[file], matter=normal_matter, actor=specialist)
    assert again.added == 1


def test_a_teema_deleted_for_good_gives_its_file_back(
    signed_in, specialist, normal_matter, department_head, django_capture_on_commit_callbacks
):
    file = keep()
    loose_files.tie_files(files=[file], matter=normal_matter, actor=specialist)
    with django_capture_on_commit_callbacks(execute=True):
        permanently_delete_matter(
            matter=normal_matter,
            actor=department_head,
            confirmation=plan_matter_deletion(normal_matter).digest,
        )
    assert listed(signed_in) == ["KMS_eelnou-2019.txt"]
    assert evidence_storage().exists(file.storage_key)


def test_the_teema_already_has_the_same_file(specialist, normal_matter):
    document = create_document(matter=normal_matter, title="Sama", created_by=specialist)
    add_evidence_version(
        document=document,
        content=b"sama sisu",
        original_filename="sama.txt",
        mime_type="text/plain",
        uploaded_by=specialist,
    )
    file = keep("sama.txt", b"sama sisu")
    result = loose_files.tie_files(files=[file], matter=normal_matter, actor=specialist)
    assert (result.added, result.already_there) == (0, 1)
    assert DocumentVersion.objects.count() == 1
    with pytest.raises(DomainError, match="teemal juba enne"):
        loose_files.untie_file(file=file, actor=specialist)
    assert Document.objects.live().count() == 1


def test_a_second_person_cannot_tie_it_elsewhere(specialist, normal_matter, restricted_matter):
    file = keep()
    loose_files.tie_files(files=[file], matter=normal_matter, actor=specialist)
    late = loose_files.tie_files(files=[file], matter=restricted_matter, actor=specialist)
    assert (late.done, late.taken) == (0, 1)


def test_the_picker_offers_closed_teemad_and_ties_from_the_files_own_page(signed_in, normal_matter):
    file = keep()
    found = signed_in.get(reverse("submissions:loose_teemad"), {"teema_q": normal_matter.title})
    assert str(normal_matter.pk) in found.content.decode()
    answer = signed_in.post(
        reverse("submissions:loose_tie"),
        {"failid": file.pk, "fail": file.pk, "teema": normal_matter.pk},
    )
    page = signed_in.get(answer.url).content.decode()
    assert reverse("submissions:loose_untie", args=[file.pk]) in page


def test_nothing_ticked_or_no_teema_changes_nothing(signed_in, normal_matter):
    file = keep()
    for sent in (
        {"teema": normal_matter.pk},
        {"failid": file.pk},
        {"failid": file.pk, "teema": "x"},
        {"failid": "x", "teema": normal_matter.pk},
    ):
        assert signed_in.post(reverse("submissions:loose_tie"), sent).status_code == 302
    assert not Document.objects.exists()


# -- who ------------------------------------------------------------------------------


def test_a_reader_sees_but_does_not_tie(client, reader, normal_matter):
    file = keep()
    client.force_login(reader)
    assert listed(client) == ["KMS_eelnou-2019.txt"]
    page = client.get(reverse("submissions:loose_detail", args=[file.pk])).content.decode()
    assert "failivalik" not in page
    sent = {"failid": file.pk, "teema": normal_matter.pk}
    assert client.post(reverse("submissions:loose_tie"), sent).status_code == 404
    assert client.get(reverse("submissions:loose_teemad")).status_code == 404


def test_an_administrator_sees_nothing(client, administrator):
    file = keep()
    client.force_login(administrator)
    for name, args in (("loose_files", []), ("loose_detail", [file.pk]), ("loose_file", [file.pk])):
        assert client.get(reverse(f"submissions:{name}", args=args)).status_code == 403


# -- the file itself ---------------------------------------------------------------------


def test_the_file_is_served_and_recorded(signed_in):
    from app.audit.models import SecurityAuditEvent

    file = keep("aruanne.pdf", b"%PDF-1.4 x", mime_type="application/pdf")
    address = reverse("submissions:loose_file", args=[file.pk])
    answer = signed_in.get(address)
    assert b"".join(answer.streaming_content) == b"%PDF-1.4 x"
    assert answer["Content-Disposition"].startswith("inline")
    saved = signed_in.get(address, {"laadi": "alla"})
    b"".join(saved.streaming_content)
    assert saved["Content-Disposition"].startswith("attachment")
    page = keep("leht.html", b"<script>1</script>", mime_type="text/html")
    shown = signed_in.get(reverse("submissions:loose_file", args=[page.pk]))
    b"".join(shown.streaming_content)
    assert shown["Content-Disposition"].startswith("attachment")
    assert SecurityAuditEvent.objects.filter(subject_id=str(file.pk)).count() == 2
    assert signed_in.head(address)["Content-Length"] == "10"
    assert SecurityAuditEvent.objects.filter(subject_id=str(file.pk)).count() == 2


# -- the import -------------------------------------------------------------------------


def run(*args, **options):
    out = StringIO()
    call_command("loose_files", *map(str, args), stdout=out, **options)
    return out.getvalue()


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "failid"
    (root / "Maksud").mkdir(parents=True)
    (root / "Maksud" / "a.txt").write_bytes(b"esimene")
    (root / "Maksud" / "a koopia.txt").write_bytes(b"esimene")
    (root / "b.txt").write_bytes(b"teine")
    (root / "tuhi.txt").write_bytes(b"")
    (root / "Thumbs.db").write_bytes(b"x")
    (root / "kaiv.bat").write_bytes(b"del *")
    (root / "viit.txt").symlink_to("/etc/hostname")
    return root


def test_the_import_says_first_then_writes_and_can_be_run_again(folder, tmp_path):
    said = run(folder, batch="sp")
    assert "2  would be added" in said and "Nothing was written" in said
    assert not LooseFile.objects.exists()

    report = tmp_path / "aruanne.csv"
    run(folder, batch="sp", apply=True, report=str(report))
    assert sorted(LooseFile.objects.values_list("original_filename", "source_folder")) == [
        ("a koopia.txt", "Maksud"),
        ("b.txt", ""),
    ]
    rows = list(csv.DictReader(report.open(encoding="utf-8-sig")))
    assert len(rows) == 7 and all(row["result"] for row in rows)
    assert "2  already in «Failid teemata»" not in said
    assert "3  already in «Failid teemata»" in run(folder, batch="sp", apply=True)
    assert LooseFile.objects.count() == 2


def test_the_list_gives_dates_folders_and_names(folder, tmp_path):
    listing = tmp_path / "nimekiri.csv"
    listing.write_text(
        "path;folder;date;name\nMaksud\\a.txt;Muud teemad > Maksud;14.03.2019;Ärakiri.txt\n",
        encoding="utf-8-sig",
    )
    run(folder, batch="sp", listing=str(listing), apply=True)
    file = LooseFile.objects.get()
    assert (file.original_filename, file.source_folder, file.document_date) == (
        "Ärakiri.txt",
        "Muud teemad > Maksud",
        dt.date(2019, 3, 14),
    )


@pytest.mark.parametrize("path", ["../mujal.txt", "/etc/hostname", "viit.txt", "puudub.txt", ""])
def test_a_list_that_leaves_the_folder_or_is_wrong_writes_nothing(folder, tmp_path, path):
    (tmp_path / "mujal.txt").write_bytes(b"mujal")
    listing = tmp_path / "nimekiri.csv"
    listing.write_text(f"path,date\nb.txt,\n{path},2019-01-01\n", encoding="utf-8")
    with pytest.raises(CommandError, match="line 3"):
        run(folder, batch="sp", listing=str(listing), apply=True)
    assert not LooseFile.objects.exists()


def test_a_file_already_on_a_teema_stays_out(folder, specialist, normal_matter):
    document = create_document(matter=normal_matter, title="b", created_by=specialist)
    add_evidence_version(
        document=document,
        content=b"teine",
        original_filename="b.txt",
        mime_type="text/plain",
        uploaded_by=specialist,
    )
    assert "1  already on a Teema" in run(folder, batch="sp", apply=True)
    assert LooseFile.objects.count() == 1


def test_undo_takes_the_batch_out_but_not_what_was_tied(
    folder, specialist, normal_matter, django_capture_on_commit_callbacks
):
    run(folder, batch="sp", apply=True)
    keep(batch="muu")
    tied = LooseFile.objects.get(original_filename="b.txt")
    loose = LooseFile.objects.get(original_filename="a koopia.txt")
    loose_files.tie_files(files=[tied], matter=normal_matter, actor=specialist)
    assert "1 file(s) would be taken out" in run(batch="sp", undo=True)
    with django_capture_on_commit_callbacks(execute=True):
        said = run(batch="sp", undo=True, apply=True)
    assert "1 file(s) taken out" in said and "1 file(s) stay" in said
    assert set(LooseFile.objects.values_list("original_filename", flat=True)) == {
        "b.txt",
        "KMS_eelnou-2019.txt",
    }
    assert not evidence_storage().exists(loose.storage_key)
    assert evidence_storage().exists(tied.storage_key)
    with pytest.raises(CommandError):
        run(batch="pole", undo=True)


def test_the_stored_bytes_are_known_to_the_store_keepers():
    assert keep().storage_key in referenced_storage_keys()


# -- reading ----------------------------------------------------------------------------


def test_the_nightly_step_reads_them_after_the_teemads_own_files(specialist, normal_matter):
    document = create_document(matter=normal_matter, title="x", created_by=specialist)
    add_evidence_version(
        document=document,
        content=b"teema fail",
        original_filename="x.txt",
        mime_type="text/plain",
        uploaded_by=specialist,
    )
    file = keep()
    picture = keep("pilt.bmp", b"BM", mime_type="image/bmp")
    first = nightly_read_documents.run(limit=1)
    assert (first["pending_before"], first["pending_left"], first["stopped"]) == (3, 2, "limit")
    assert LooseFile.objects.filter(extraction_state=ExtractionState.PENDING).count() == 2
    second = nightly_read_documents.run(limit=10)
    assert (second["done"], second["not_applicable"], second["pending_left"]) == (1, 1, 0)
    file.refresh_from_db()
    picture.refresh_from_db()
    assert "Kaibemaksuseaduse" in file.body
    assert picture.extraction_state == ExtractionState.NOT_APPLICABLE


def test_a_broken_file_is_failed_and_read_again_on_request():
    file = keep("katki.pdf", b"%PDF-1.4 katki", mime_type="application/pdf")
    assert read(file).extraction_state == ExtractionState.FAILED
    assert "FAILED" in run(read=True, again=True)


@pytest.mark.parametrize("error", [PermissionError("x"), ValueError("x"), KeyError("x")])
def test_whatever_goes_wrong_the_files_behind_it_are_read(monkeypatch, error):
    """A file that stopped the run would be the first one again every night."""
    bad, good = keep("a.txt", b"a"), keep()
    text_of = loose_files._text_of

    def fails_for_the_first(result):
        if LooseFile.objects.get(pk=bad.pk).extraction_state == ExtractionState.PENDING:
            raise error
        return text_of(result)

    monkeypatch.setattr(loose_files, "_text_of", fails_for_the_first)
    counts = nightly_read_documents.run(limit=10)
    assert (counts["failed_files"], counts["done"], counts["pending_left"]) == (1, 1, 0)
    good.refresh_from_db()
    assert "Kaibemaksuseaduse" in good.body


def test_text_the_database_refuses_fails_that_file_only(monkeypatch):
    file = keep()
    monkeypatch.setattr(loose_files, "MAX_TEXT", 9_000_000)
    monkeypatch.setattr(
        loose_files, "_text_of", lambda result: " ".join(f"s{n}x" for n in range(400_000))
    )
    assert read(file).extraction_state == ExtractionState.FAILED


def test_a_store_that_is_down_fails_no_file(specialist, normal_matter, monkeypatch):
    document = create_document(matter=normal_matter, title="x", created_by=specialist)
    version = add_evidence_version(
        document=document,
        content=b"teema fail",
        original_filename="x.txt",
        mime_type="text/plain",
        uploaded_by=specialist,
    )
    DocumentVersion.objects.filter(pk=version.pk).update(extraction_state=ExtractionState.DONE)
    file = keep()
    for stored in (file.storage_key, version.storage_key):
        evidence_storage().delete(stored)
    counts = nightly_read_documents.run(limit=10)
    assert (counts["stopped"], counts["pending_left"]) == ("error", 1)
    with pytest.raises(CommandError, match="store cannot be read"):
        run(read=True)


# -- ChatGPT ----------------------------------------------------------------------------


def test_chatgpt_finds_and_fetches_it_until_it_is_tied(specialist, normal_matter, settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example"
    file = read(keep())
    rows = readers.search_everything(specialist, "kaibemaksuseaduse", kinds=["LOOSE_FILE"])
    (row,) = rows["results"]
    assert (row["title"], row["matter"]) == ("KMS_eelnou-2019.txt", None)
    answer = readers.fetch_source(specialist, row["id"])
    assert "Kaibemaksuseaduse muutmine" in answer["text"]
    loose_files.tie_files(files=[file], matter=normal_matter, actor=specialist)
    again = readers.search_everything(specialist, "kaibemaksuseaduse", kinds=["LOOSE_FILE"])
    assert again["results"] == []
    with pytest.raises(readers.NotFound):
        readers.fetch_source(specialist, row["id"])


def test_chatgpt_is_not_given_a_file_that_is_a_restricted_document(specialist, restricted_matter):
    document = create_document(matter=restricted_matter, title="x", created_by=specialist)
    add_evidence_version(
        document=document,
        content=b"Kaibemaksuseaduse muutmine",
        original_filename="x.txt",
        mime_type="text/plain",
        uploaded_by=specialist,
    )
    keep()
    assert LooseFile.objects.visible_to(specialist).count() == 1
    with without_restricted():
        assert LooseFile.objects.visible_to(specialist).count() == 0
