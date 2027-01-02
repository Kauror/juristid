"""OneNote page texts without files (docs/adr/0205, amendment of 2026-12-31).

Invented pages and Teemad only. The tests fix what the import may write, what makes it
refuse the whole run, and that its undo removes its own rows and nothing else.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import urllib.parse
from pathlib import Path

import pytest
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone

from app.audit.models import ChangeEvent
from app.documents.models import Document
from app.legacy_import import onenote_capture as oc
from app.legacy_import import onenote_page_texts as pt
from app.legacy_import.historical_apply import legacy_source_storage
from app.legacy_import.lovable_pilot import HISTORY_COHORT
from app.legacy_import.lovable_sync_models import LovableSyncState
from app.legacy_import.models import EvidencePilotRecord, ImportBatch
from app.legacy_import.onenote_coverage import coverage_summary, page_states
from app.legacy_import.onenote_coverage_models import OneNoteCoverageMark, OneNotePageRevision
from app.legacy_import.source_pages import (
    LegacySourcePage,
    LegacySourceResource,
    MatterSourcePage,
    SourceMatchClass,
    SourceMatchMethod,
)
from app.matters.activity import activity_of, annotate_last_activity
from app.matters.enums import MatterOrigin, RecordMode
from app.matters.models import Matter
from app.search.models import SearchDocument, SearchSourceKind
from tests import factories
from tests.test_onenote_capture_import import (
    _file,
    _guid,
    build_capture,
    register_teema,
    reseal,
    stored_link,
)

pytestmark = pytest.mark.django_db

T1 = "2021-08-30T08:48:10.000Z"


def link_with_title(guid: str, title: str) -> str:
    target = f"target(Osakond.one|{_guid(900)}/{title}|{guid.lower()}/)"
    return f"https://tenant.invalid/Doc.aspx?sourcedoc=x&wd={urllib.parse.quote(target)}"


def teema(reference: str, guid: str, *, link: str = "", cohort: str = HISTORY_COHORT) -> Matter:
    matter = register_teema(reference, is_open=False)
    LovableSyncState.objects.filter(matter=matter).update(
        cohort=cohort, applied={"onenote_link": link or stored_link(guid)}
    )
    return Matter.objects.get(pk=matter.pk)


def entry(matter: Matter, *, earlier: str = "") -> dict:
    state = matter.lovable_sync_state
    return {
        "matter_id": str(matter.pk),
        "lovable_source_id": str(state.source_id),
        "reference": state.reference,
        "earlier_page_guid": earlier,
    }


def page(n: int, matters: list[dict], *, title: str = "", text: str = "", files=()) -> dict:
    texts = [text or f"Sünteetiline lehe tekst {n} kuusepuu{n}", "12.03.2021 Näidiskohtumine"]
    blocks = [
        {
            "ordinal": i,
            "kind": kind,
            "text": words,
            "object_id": f"{{B{n}-{i}}}",
            "created": T1,
            "modified": T1,
            "outline": 0,
            "depth": 1,
            "parent": None,
        }
        for i, (kind, words) in enumerate(
            [("TEXT", t) for t in texts] + [("FILE", name) for name in files], start=1
        )
    ]
    return {
        "tag": f"{n:03d}",
        "page_object_id": f"{{OBJ-{n}}}",
        "page_guid": _guid(n),
        "title": title or f"Näidisleht {n}",
        "notebook": "Näidismärkmik",
        "section": "ARHIIV",
        "section_groups": [],
        "level": 1,
        "page_created": "2021-08-01T10:00:00.000Z",
        "page_modified": "2024-01-01T00:00:00.000Z",
        "onenote_hyperlink": "onenote:https://example.invalid/x.one#p",
        "matters": matters,
        "blocks": blocks,
    }


def build_package(root: Path, pages: list[dict], *, capture_id: str = "synthetic-texts") -> Path:
    for raw in pages:
        folder = root / "pages" / raw["tag"]
        folder.mkdir(parents=True)
        (folder / "post.xml").write_text(
            f"<Page>{json.dumps(raw['blocks'], ensure_ascii=False)}</Page>", encoding="utf-8"
        )
    manifest = {
        "schema": pt.SCHEMA,
        "capture_id": capture_id,
        "package": capture_id,
        "counts": {"pages": len(pages), "links": sum(len(p["matters"]) for p in pages)},
        "pages": pages,
    }
    (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    reseal(root)
    return root


@pytest.fixture
def enabled(settings, onenote_backup_set):
    settings.ONENOTE_CAPTURE_IMPORT_ENABLED = True
    settings.REAL_DATA_ALLOWED = True
    return settings


@pytest.fixture
def world(tmp_path):
    a, b, c = (teema(f"2021_{n}", _guid(g)) for n, g in ((1, 1), (2, 2), (3, 2)))
    pages = [
        page(1, [entry(a)], files=["kiri kask.pdf"]),
        page(2, [entry(b), entry(c)], files=["lisa.docx"]),
    ]
    return {"root": build_package(tmp_path / "pkg", pages), "a": a, "b": b, "c": c}


def run_import(root: Path, *, pages: int = 2, links: int = 3, write: bool = True, **over) -> dict:

    args = {
        "package": str(root),
        "expect_pages": pages,
        "expect_links": links,
        "apply": write,
        "operator_intent": pt.OPERATOR_INTENT,
        "expect_manifest_sha256": hashlib.sha256((root / "manifest.json").read_bytes()).hexdigest(),
        "backup_set": os.environ.get("JURISTID_ONENOTE_BACKUP_SET", ""),
        "label": "test",
        **over,
    }
    out = io.StringIO()
    call_command("onenote_page_texts", "import", stdout=out, **args)
    return json.loads(out.getvalue())


def run_undo(batch: str, *, pages: int = 2, links: int = 3, write: bool = True, **over) -> dict:

    args = {
        "batch": batch,
        "expect_pages": pages,
        "expect_links": links,
        "apply": write,
        "operator_intent": pt.UNDO_INTENT,
        "backup_set": os.environ.get("JURISTID_ONENOTE_BACKUP_SET", ""),
        **over,
    }
    out = io.StringIO()
    call_command("onenote_page_texts", "undo", stdout=out, **args)
    return json.loads(out.getvalue())


def nothing_written() -> bool:
    return not (
        LegacySourcePage.objects.exists()
        or MatterSourcePage.objects.exists()
        or ImportBatch.objects.exists()
    )


# -- what it writes ---------------------------------------------------------------------


def test_a_dry_run_counts_and_writes_nothing(world, enabled):
    report = run_import(world["root"], write=False)
    assert (report["pages_to_write"], report["links_to_write"]) == (2, 3)
    assert report["proven_by"] == {pt.BASIS_EXACT: 3}
    assert report["applied"] is False
    assert nothing_written()


def test_the_text_link_and_dates_land_on_every_teema_and_nothing_else(world, enabled):
    events, matters = ChangeEvent.objects.count(), list(Matter.objects.order_by("pk").values())
    report = run_import(world["root"])
    assert (report["pages_written"], report["links_written"]) == (2, 3)

    row = LegacySourcePage.objects.get(page_key=f"p-{_guid(2).lower()}")
    assert {link.matter_id for link in row.matter_links.all()} == {world["b"].pk, world["c"].pk}
    assert "kuusepuu2" in row.derived_text and "lisa.docx" not in row.derived_text
    assert row.source_modified_at.isoformat() == "2024-01-01T00:00:00+00:00"
    assert row.onenote_hyperlink.startswith("onenote:")
    assert row.file_count == 0
    with legacy_source_storage().open(row.source_xml_storage_key) as handle:
        assert hashlib.sha256(handle.read()).hexdigest() == row.source_xml_sha256

    assert not LegacySourceResource.objects.exists()
    assert not Document.objects.exists()
    assert not OneNoteCoverageMark.objects.exists()
    assert ChangeEvent.objects.count() == events
    assert list(Matter.objects.order_by("pk").values()) == matters


def test_the_page_dates_are_not_the_teemas_activity(world, enabled):
    user = factories.UserFactory()

    def activity():
        rows = annotate_last_activity(Matter.objects.order_by("pk"), user)
        return [(row.pk, activity_of(row)) for row in rows]

    before = activity()
    run_import(world["root"])
    assert activity() == before


def test_the_text_is_searchable_under_each_teema(
    world,
    enabled,
    django_capture_on_commit_callbacks,
):
    with django_capture_on_commit_callbacks(execute=True):
        run_import(world["root"])
    rows = SearchDocument.objects.filter(source_kind=SearchSourceKind.LEGACY_SOURCE_PAGE)
    found = {r.matter_id for r in rows if "kuusepuu2" in r.body_text}
    assert found == {world["b"].pk, world["c"].pk}


def test_the_pages_show_the_text_and_claim_nothing_about_files(world, enabled, client):
    run_import(world["root"])
    client.force_login(factories.UserFactory())
    link = MatterSourcePage.objects.get(matter=world["b"])
    shown = client.get(reverse("legacy_import:source_page", args=[link.pk])).content.decode()
    assert "kuusepuu2" in shown
    assert "lisa.docx" in shown  # where the file stood, by name
    assert "Lehel ei ole faile" not in shown
    assert "failid ootavad teemaga" not in " ".join(shown.split())

    tab = reverse("matters:matter_documents", args=[world["b"].pk])
    listed = client.get(tab).content.decode()
    assert link.source_page.title in listed
    assert "Lehel ei ole faile" not in listed and "0 faili" not in listed


def test_files_per_page_and_teema_leave_a_text_only_page_out(world, enabled):
    from app.reporting.context import from_params
    from app.reporting.selectors.historical import resources_per_matter, resources_per_page

    context = from_params(factories.UserFactory(), {})
    run_import(world["root"])
    assert resources_per_page(context).distribution.n == 0
    assert resources_per_matter(context).distribution.n == 0

    read = MatterSourcePage.objects.get(matter=world["a"]).source_page
    LegacySourceResource.objects.create(source_page=read, resource_key="r1")
    assert resources_per_page(context).distribution.n == 1
    assert resources_per_matter(context).distribution.n == 1


def test_a_second_run_writes_nothing_and_needs_no_backup(world, enabled):
    run_import(world["root"])
    before = [list(m.objects.order_by("pk").values()) for m in (LegacySourcePage, ImportBatch)]
    report = run_import(world["root"], backup_set="")
    assert report["nothing_to_write"] is True and report["applied"] is False
    assert before == [
        list(m.objects.order_by("pk").values()) for m in (LegacySourcePage, ImportBatch)
    ]


def test_a_later_package_adds_only_the_missing_link(world, enabled, tmp_path):
    first = run_import(world["root"])
    late = teema("2021_9", _guid(1))
    raw = json.loads((world["root"] / "manifest.json").read_text(encoding="utf-8"))["pages"][0]
    raw["matters"].append(entry(late))
    second = run_import(
        build_package(tmp_path / "later", [raw], capture_id="later"), pages=1, links=2
    )
    assert (second["pages_written"], second["links_written"]) == (0, 1)
    # The first run cannot go while the second still rests on its page.
    with pytest.raises(CommandError, match="rest on what this import wrote"):
        run_undo(first["batch_id"])
    run_undo(second["batch_id"], pages=0, links=1)
    run_undo(first["batch_id"])
    assert not LegacySourcePage.objects.exists()


# -- a page OneNote moved -----------------------------------------------------------------


LONG = "Näidisseaduse muutmise eelnõu ja selle rakendusaktide kooskõlastamine 2021"


@pytest.mark.parametrize(
    ("link_title", "proven"),
    [(LONG, True), (LONG[:55], True), (LONG[:20], False), ("Hoopis teine leht", False)],
)
def test_a_moved_page_is_proven_by_its_earlier_guid_and_title(
    enabled, tmp_path, link_title, proven
):
    matter = teema("2021_1", "", link=link_with_title(_guid(70), link_title))
    root = build_package(
        tmp_path / "pkg", [page(1, [entry(matter, earlier=_guid(70))], title=LONG)]
    )
    if not proven:
        with pytest.raises(CommandError, match="another title"):
            run_import(root, pages=1, links=1)
        assert nothing_written()
        return
    run_import(root, pages=1, links=1)
    link = MatterSourcePage.objects.get()
    assert link.match_class == SourceMatchClass.REVIEWED
    assert _guid(70) in link.source_audit_reference


def test_a_moved_page_is_refused_without_its_earlier_guid(enabled, tmp_path):
    matter = teema("2021_1", "", link=link_with_title(_guid(70), LONG))
    root = build_package(tmp_path / "pkg", [page(1, [entry(matter)], title=LONG)])
    with pytest.raises(CommandError, match="does not name exactly this page"):
        run_import(root, pages=1, links=1)


# -- a page read and placed by review ------------------------------------------------------


def test_a_reviewed_page_joins_the_teema_its_package_names(enabled, tmp_path):
    """The link names another page; the Teema keeps that one and gains this."""
    matter = teema("2021_1", _guid(70))
    root = build_package(tmp_path / "pkg", [page(1, [{**entry(matter), "reviewed": True}])])
    assert run_import(root, pages=1, links=1, write=False)["proven_by"] == {pt.BASIS_REVIEWED: 1}
    batch = run_import(root, pages=1, links=1)["batch_id"]
    link = MatterSourcePage.objects.get()
    assert link.matter_id == matter.pk
    assert link.match_method == SourceMatchMethod.REVIEWED_MATCH
    assert link.match_class == SourceMatchClass.REVIEWED
    run_undo(batch, pages=1, links=1)
    assert not MatterSourcePage.objects.exists()


@pytest.mark.parametrize("said", ["false", 1, None])
def test_only_a_plain_true_is_a_review(enabled, tmp_path, said):
    matter = teema("2021_1", _guid(70))
    root = build_package(tmp_path / "pkg", [page(1, [{**entry(matter), "reviewed": said}])])
    with pytest.raises(CommandError, match="does not name exactly this page"):
        run_import(root, pages=1, links=1)
    assert nothing_written()


def test_a_review_does_not_excuse_another_teemas_topic(enabled, tmp_path):
    matter, other = teema("2021_1", _guid(70)), teema("2021_2", _guid(71))
    wrong = {**entry(matter), "matter_id": str(other.pk), "reviewed": True}
    root = build_package(tmp_path / "pkg", [page(1, [wrong])])
    with pytest.raises(CommandError, match="not this Teema's"):
        run_import(root, pages=1, links=1)
    assert nothing_written()


# -- an archive Teema, which Lovable does not know -------------------------------------------


def archive_teema(guid: str, **over) -> Matter:
    values = {
        "origin": MatterOrigin.LEGACY_ONENOTE,
        "record_mode": RecordMode.ARCHIVE,
        "is_open": False,
        "reference_year": None,
        "reference_number": None,
        **over,
    }
    matter = factories.MatterFactory(**values)
    if guid:
        EvidencePilotRecord.objects.create(
            pilot=oc.ARCHIVE_IMPORT,
            pilot_version="1",
            package_sha256="0" * 64,
            record_key=f"page:{guid}",
            record_kind="PAGE",
            matter=matter,
            target_model="legacy_import.LegacySourcePage",
            evidence={"page_guid": guid},
        )
    return matter


def archive_entry(matter: Matter) -> dict:
    return {"matter_id": str(matter.pk), "lovable_source_id": "", "reference": ""}


def test_an_archive_teema_takes_its_pages_by_its_own_journal(enabled, tmp_path):
    first, second = archive_teema(_guid(1)), archive_teema(_guid(2))
    root = build_package(
        tmp_path / "pkg",
        [page(1, [archive_entry(first)]), page(2, [archive_entry(second)])],
    )
    report = run_import(root, links=2)
    assert report["proven_by"] == {pt.BASIS_ARCHIVE: 2}
    assert set(MatterSourcePage.objects.values_list("matter", "match_method")) == {
        (first.pk, SourceMatchMethod.ONENOTE_ONLY_MATTER),
        (second.pk, SourceMatchMethod.ONENOTE_ONLY_MATTER),
    }
    run_undo(report["batch_id"], links=2)
    assert not MatterSourcePage.objects.exists()


@pytest.mark.parametrize(
    ("made_for", "over", "message"),
    [
        ("", {}, "journal does not name this page"),
        (_guid(9), {}, "journal does not name this page"),
        (_guid(1), {"origin": MatterOrigin.NATIVE}, "not a closed archive Teema"),
        (
            _guid(1),
            {"reference_year": 2021, "reference_number": 7},
            "not a closed archive Teema",
        ),
        (
            _guid(1),
            {"is_open": True, "record_mode": RecordMode.FULL},
            "not a closed archive Teema",
        ),
    ],
)
def test_a_teema_without_a_topic_is_refused_unless_it_is_that_archive_teema(
    enabled, tmp_path, made_for, over, message
):
    matter = archive_teema(made_for, **over)
    root = build_package(tmp_path / "pkg", [page(1, [archive_entry(matter)])])
    with pytest.raises(CommandError, match=message):
        run_import(root, pages=1, links=1)
    assert nothing_written()


def test_a_capture_brings_the_files_of_an_archive_teema(enabled, tmp_path):
    matters = [archive_teema(_guid(1)), archive_teema(_guid(2))]
    root = build_capture(
        tmp_path / "cap",
        [
            {
                "tag": f"{n:03d}",
                "guid": _guid(n),
                "matters": [],
                "files": [_file(n, f"kiri{n}.pdf", T1)],
            }
            for n in (1, 2)
        ],
    )
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    for raw, matter in zip(manifest["pages"], matters, strict=True):
        raw["matters"] = [archive_entry(matter)]
    manifest["counts"]["topics"] = 2
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    reseal(root)
    plan = oc.build_plan(oc.load_capture(root))
    assert not plan.problems
    oc.apply(
        plan,
        oc.select_pages(plan),
        operator_intent=oc.OPERATOR_INTENT,
        expect_manifest_sha256=plan.capture.manifest_sha256,
        expect_plan_sha256=plan.digest,
        backup_set=os.environ["JURISTID_ONENOTE_BACKUP_SET"],
        label="arhiiv",
    )
    assert set(Document.objects.values_list("matter", flat=True)) == {m.pk for m in matters}
    assert set(MatterSourcePage.objects.values_list("match_method", flat=True)) == {
        SourceMatchMethod.ONENOTE_ONLY_MATTER
    }

    EvidencePilotRecord.objects.filter(matter=matters[0]).delete()
    refused = oc.build_plan(oc.load_capture(root)).problems
    assert len(refused) == 1 and "journal does not name this page" in refused[0]


# -- what stops the whole run ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("over", "message"),
    [
        ({"pages": 3}, "3 and 3 were expected"),
        ({"links": 4}, "2 and 4 were expected"),
        ({"operator_intent": ""}, "Type --operator-intent"),
        ({"expect_manifest_sha256": "0" * 64}, "sealed manifest"),
        ({"backup_set": ""}, "NO_SET"),
        ({"label": " "}, "--label"),
    ],
)
def test_a_missing_gate_writes_nothing(world, enabled, over, message):
    with pytest.raises(CommandError, match=message):
        run_import(world["root"], **over)
    assert nothing_written()


def test_it_is_off_without_the_containers_switch(world, enabled):
    enabled.ONENOTE_CAPTURE_IMPORT_ENABLED = False
    with pytest.raises(CommandError, match="is off here"):
        run_import(world["root"])
    assert nothing_written()


def test_a_page_already_here_refuses_the_whole_run(world, enabled):
    held = LegacySourcePage.objects.create(
        source_page_id="{" + _guid(1) + "}",
        page_key=f"p-{_guid(1).lower()}",
        title="Varasem",
        derived_text="varasem tekst",
        capture_id="varasem",
        first_imported_at=timezone.now(),
        latest_imported_at=timezone.now(),
    )
    with pytest.raises(CommandError, match="never replaced"):
        run_import(world["root"])
    assert list(LegacySourcePage.objects.values_list("pk", "derived_text")) == [
        (held.pk, "varasem tekst")
    ]
    assert not MatterSourcePage.objects.exists()


def test_one_unproven_teema_refuses_the_whole_run(world, enabled):
    LovableSyncState.objects.filter(matter=world["c"]).update(
        applied={"onenote_link": stored_link(_guid(55))}
    )
    with pytest.raises(CommandError, match="does not name exactly this page"):
        run_import(world["root"])
    assert nothing_written()


def test_a_failure_midway_leaves_no_row_and_no_object(world, enabled, monkeypatch):
    keys = []
    real = pt._write_page

    def second_fails(package, page, **kwargs):
        if keys:
            raise RuntimeError("katkestus")
        row = real(package, page, **kwargs)
        keys.append(row.source_xml_storage_key)
        return row

    monkeypatch.setattr(pt, "_write_page", second_fails)
    with pytest.raises(RuntimeError):
        run_import(world["root"])
    assert nothing_written()
    assert not legacy_source_storage().exists(keys[0])


def test_an_empty_page_and_a_changed_package_are_refused(world, tmp_path):
    blank = page(5, [entry(world["a"])])
    for block in blank["blocks"]:
        block["text"] = " "
    with pytest.raises(oc.CaptureError, match="has no text"):
        pt.load_package(build_package(tmp_path / "blank", [blank]))
    (world["root"] / "pages" / "001" / "post.xml").write_text("<Page/>", encoding="utf-8")
    with pytest.raises(oc.CaptureError, match="does not match SHA256SUMS"):
        pt.load_package(world["root"])


def test_neither_import_takes_the_others_package(world, tmp_path):
    with pytest.raises(oc.CaptureError, match="unsupported capture schema"):
        oc.load_capture(world["root"])
    capture = build_capture(
        tmp_path / "cap",
        [{"tag": "001", "guid": _guid(1), "matters": [world["a"]], "files": []}],
    )
    with pytest.raises(oc.CaptureError, match="unsupported capture schema"):
        pt.load_package(capture)


# -- undo -------------------------------------------------------------------------------


def test_undo_removes_its_own_rows_and_objects_and_the_import_can_run_again(world, enabled):
    other = LegacySourcePage.objects.create(
        source_page_id="{" + _guid(80) + "}",
        page_key=f"p-{_guid(80).lower()}",
        capture_id="varasem",
        first_imported_at=timezone.now(),
        latest_imported_at=timezone.now(),
    )
    kept = MatterSourcePage.objects.create(
        matter=world["a"], source_page=other, match_method="MANUAL"
    )
    batch = run_import(world["root"])["batch_id"]
    keys = [
        entry["xml_key"] for entry in json.loads(ImportBatch.objects.get(pk=batch).notes)["pages"]
    ]

    dry = run_undo(batch, write=False)
    assert (dry["pages"], dry["links"], dry["applied"]) == (2, 3, False)
    assert MatterSourcePage.objects.count() == 4

    done = run_undo(batch)
    assert (done["pages_removed"], done["links_removed"], done["objects_left"]) == (2, 3, 0)
    assert list(LegacySourcePage.objects.all()) == [other]
    assert list(MatterSourcePage.objects.all()) == [kept]
    assert not any(legacy_source_storage().exists(key) for key in keys)
    assert not SearchDocument.objects.filter(
        source_kind=SearchSourceKind.LEGACY_SOURCE_PAGE, body_text__contains="kuusepuu"
    ).exists()

    assert run_import(world["root"])["links_written"] == 3
    # The old journal's second undo touches nothing the new run stored.
    assert run_undo(batch)["applied"] is False
    assert all(legacy_source_storage().exists(key) for key in keys)


def _review(world):
    MatterSourcePage.objects.filter(matter=world["b"]).update(
        reviewed_by=factories.UserFactory(), reviewed_at=timezone.now()
    )


def _retitle(world):
    LegacySourcePage.objects.filter(matter_links__matter=world["b"]).update(title="Muudetud")


def _add_file(world):
    LegacySourceResource.objects.create(
        source_page=LegacySourcePage.objects.get(matter_links__matter=world["a"]),
        resource_key="{F}",
        original_filename="hiljem.pdf",
    )


def _link_by_hand(world):
    MatterSourcePage.objects.create(
        matter=world["c"],
        source_page=LegacySourcePage.objects.get(matter_links__matter=world["a"]),
        match_method="MANUAL",
    )


def _unlink(world):
    MatterSourcePage.objects.filter(matter=world["c"]).delete()


@pytest.mark.parametrize(
    ("act", "message"),
    [
        (_review, "1 of the links it wrote have changed"),
        (_retitle, "1 of the pages it wrote have changed"),
        (_add_file, "1 legacy_import.LegacySourceResource"),
        (_link_by_hand, "1 legacy_import.MatterSourcePage"),
        (_unlink, "1 of the links it wrote are gone"),
    ],
)
def test_undo_refuses_once_somebody_built_on_it(world, enabled, act, message):
    batch = run_import(world["root"])["batch_id"]
    act(world)
    left = MatterSourcePage.objects.count()
    with pytest.raises(CommandError, match=message):
        run_undo(batch)
    assert (LegacySourcePage.objects.count(), MatterSourcePage.objects.count()) == (2, left)


@pytest.mark.parametrize(
    ("over", "message"),
    [
        ({"pages": 1}, "1 and 3 were expected"),
        ({"operator_intent": pt.OPERATOR_INTENT}, "Type --operator-intent"),
        ({"backup_set": ""}, "NO_SET"),
    ],
)
def test_undo_has_the_same_gates(world, enabled, over, message):
    batch = run_import(world["root"])["batch_id"]
    with pytest.raises(CommandError, match=message):
        run_undo(batch, **over)
    assert MatterSourcePage.objects.count() == 3


def test_undo_knows_only_its_own_batches(world, enabled):
    other = ImportBatch.objects.create(
        source_system=oc.BATCH_SOURCE_SYSTEM, started_at=timezone.now()
    )
    with pytest.raises(CommandError, match="no page-text import"):
        run_undo(str(other.pk))
    with pytest.raises(CommandError, match="not a batch id"):
        run_undo("midagi muud")


def test_undo_leaves_an_object_that_is_no_longer_what_was_stored(world, enabled):
    batch = run_import(world["root"])["batch_id"]
    key = json.loads(ImportBatch.objects.get(pk=batch).notes)["pages"][0]["xml_key"]
    legacy_source_storage().delete(key)
    legacy_source_storage().save(key, ContentFile(b"<Page>muu</Page>"))
    assert run_undo(batch)["objects_left"] == 1
    assert legacy_source_storage().exists(key)


# -- what later runs make of these pages ------------------------------------------------------


def test_coverage_counts_the_page_and_asks_nobody_about_it(enabled, tmp_path):
    a, b = (teema(f"2026_{n}", _guid(1), cohort=oc.REGISTER_COHORT) for n in (1, 2))
    root = build_package(tmp_path / "pkg", [page(1, [entry(a), entry(b)], files=["x.pdf"])])
    assert coverage_summary()["operational"]["pages_not_captured"] == 1
    run_import(root, pages=1, links=2)
    summary = coverage_summary()
    assert summary["operational"]["pages_not_captured"] == 0
    assert summary["last_capture"] is None  # a text run is not a reading of the register
    assert page_states([_guid(1)])[_guid(1)]["state"] == "IMPORTED"


def test_a_later_capture_keeps_the_text_and_adds_its_reading_beside_it(enabled, tmp_path):

    matter = teema("2026_1", _guid(1), cohort=oc.REGISTER_COHORT)
    run_import(build_package(tmp_path / "pkg", [page(1, [entry(matter)])]), pages=1, links=1)
    before = LegacySourcePage.objects.values("derived_text", "blocks", "title").get()
    capture = oc.load_capture(
        build_capture(
            tmp_path / "cap",
            [
                {
                    "tag": "001",
                    "guid": _guid(1),
                    "matters": [matter],
                    "files": [_file(1, "uus.pdf", T1)],
                }
            ],
        )
    )
    plan = oc.build_plan(capture)
    assert not plan.problems
    oc.apply(
        plan,
        oc.select_pages(plan),
        operator_intent=oc.OPERATOR_INTENT,
        expect_manifest_sha256=capture.manifest_sha256,
        expect_plan_sha256=plan.digest,
        backup_set=os.environ["JURISTID_ONENOTE_BACKUP_SET"],
        label="hilisem",
    )
    assert LegacySourcePage.objects.values("derived_text", "blocks", "title").get() == before
    assert OneNotePageRevision.objects.count() == 1
