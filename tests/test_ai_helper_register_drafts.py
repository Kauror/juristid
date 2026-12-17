"""Helper 3 for the ministries' drafts (KO 17.12.2026; docs/adr/0255 §3.3, ADR 0227 §4 and §7).

The versions of one draft are the register documents an open Teema's register
watch found; the newest two are compared without a model and the model only
explains what the comparison found. Nothing leaves: the register reads, the
document reader and the model are replaced in every test.
"""

from __future__ import annotations

import datetime as dt
import io
import zipfile

import pytest
from django.urls import reverse

from app.ai_helpers import bill_changes, register_drafts, switches
from app.ai_helpers.enums import Helper
from app.register_watch import register_files
from app.register_watch.models import TargetOrigin, WatchFinding, WatchSource, WatchTarget
from app.register_watch.sources import http
from app.riigikogu import analysis, documents
from app.riigikogu.enums import AnalysisStatus, TextStatus
from app.riigikogu.models import Analysis
from tests import factories

pytestmark = pytest.mark.django_db

OLD = "§ 1. Seadust kohaldatakse ettevõtjatele.\n§ 2. Tähtaeg on 30 päeva.\n"
NEW = "§ 1. Seadust kohaldatakse ettevõtjatele.\n§ 2. Tähtaeg on 10 päeva.\n"
ADR_FILE = "8-15425-{n} {d}.2026 Õigusakti eelnõu.asice"


def _container(text: str) -> bytes:
    handle = io.BytesIO()
    with zipfile.ZipFile(handle, "w") as archive:
        archive.writestr("mimetype", "application/vnd.etsi.asic-e+zip")
        archive.writestr("Seletuskiri.docx", "seletus")
        archive.writestr("Eelnõu.docx", text)
        archive.writestr("META-INF/signatures0.xml", "<x/>")
    return handle.getvalue()


def _target(matter, source=WatchSource.ADR_JDM, identifier="Riigilõivuseaduse"):
    return WatchTarget.objects.create(
        matter=matter, source=source, identifier=identifier, origin=TargetOrigin.TITLE
    )


def _finding(target, external_id, title, file_name, day):
    return WatchFinding.objects.create(
        target=target,
        matter=target.matter,
        external_id=external_id,
        title=title,
        occurred_on=day,
        url=f"https://adr.rik.ee/jdm/dokument/{external_id[-4:]}",
        files=[{"name": file_name, "url": "https://adr.rik.ee/x"}],
    )


@pytest.fixture
def drafts(db):
    """One Teema, the same draft three times on adr.rik.ee, and a reply about it."""
    matter = factories.MatterFactory(title="Riigilõivuseaduse muutmine")
    target = _target(matter)
    title = "Tubakaseaduse ja riigilõivuseaduse muutmise seaduse eelnõu"
    _finding(target, "adr:jdm:1001", title, ADR_FILE.format(n=52, d="06.10"), dt.date(2026, 10, 6))
    _finding(target, "adr:jdm:1002", title, ADR_FILE.format(n=53, d="03.11"), dt.date(2026, 11, 3))
    _finding(target, "adr:jdm:1003", title, ADR_FILE.format(n=55, d="23.11"), dt.date(2026, 11, 23))
    _finding(
        target,
        "adr:jdm:1004",
        "Vastuskiri ettepanekule tubakaseaduse ja riigilõivuseaduse muutmise seaduse eelnõu kohta",
        "8-15425-57 26.11.2026 Väljaminev kiri.asice",
        dt.date(2026, 11, 26),
    )
    return matter


@pytest.fixture
def registers(monkeypatch):
    fetched: list[str] = []

    def locate(source, external_id, deadline=None):
        return [
            register_files.RemoteFile(
                host="adr.rik.ee", path=f"/{external_id}", name="x eelnõu.asice"
            )
        ]

    def get_bytes(host, path, deadline=None, max_bytes=0):
        fetched.append(path)
        return _container(NEW if path.endswith("1003") else OLD)

    monkeypatch.setattr(register_files, "locate", locate)
    monkeypatch.setattr(http, "get_bytes", get_bytes)
    monkeypatch.setattr(
        documents,
        "read",
        lambda raw, name: documents.Text(TextStatus.READ, raw.decode(), documents.digest(raw)),
    )
    return fetched


def _model():
    return analysis.MockModel(
        lambda prompt: {
            "changes": [{"provision": "§ 2.", "explanation": "Tähtaeg lüheneb 10 päevale."}]
        }
    )


def _on():
    return switches.update(
        Helper.BILL_CHANGES, enabled=True, matters=[], owners=[], batch_size=40, actor=None
    )


def test_a_draft_is_known_by_its_series_and_a_reply_is_not_a_version():
    files = [{"name": ADR_FILE.format(n=52, d="06.10")}]
    assert register_drafts.is_version("Tubakaseaduse muutmise seaduse eelnõu", files)
    assert register_drafts.key_of("ADR_JDM", "x", files) == "ADR_JDM:sari:8-15425"
    assert not register_drafts.is_version(
        "Vastuskiri ettepanekule eelnõu kohta", [{"name": "Väljaminev kiri eelnõu.asice"}]
    )
    assert not register_drafts.is_version("Eelnõu", [{"name": "Väljaminev kiri.asice"}])


def test_the_stage_words_do_not_split_one_draft():
    files = [{"name": "eelnõu.asice"}]
    second = register_drafts.key_of(
        "KLIM_REGISTER",
        "Jäätmeseaduse muutmise seaduse eelnõu teisele kooskõlastusringile esitamine",
        files,
    )
    government = register_drafts.key_of(
        "KLIM_REGISTER",
        "Jäätmeseaduse muutmise seaduse eelnõu Vabariigi Valitsusele esitamine",
        files,
    )
    assert second == government


def test_the_newest_two_versions_are_paired(drafts):
    (pair,) = register_drafts.pairs()
    assert (pair.old.external_id, pair.new.external_id) == ("adr:jdm:1002", "adr:jdm:1003")
    assert pair.matters == {drafts.pk}


def test_a_closed_teemas_drafts_are_not_read(drafts):
    from django.utils import timezone

    from app.workflow.enums import Disposition

    drafts.is_open = False
    drafts.closed_at = timezone.now()
    drafts.disposition = Disposition.values[0]
    drafts.save(update_fields=["is_open", "closed_at", "disposition"])
    assert register_drafts.pairs() == []


def test_the_changes_found_are_explained_and_shown_on_the_teema(
    client, specialist, drafts, registers
):
    drafts.owner = specialist
    drafts.save(update_fields=["owner"])
    result = bill_changes.run(_on(), 40, False, _model())
    assert (result.sent, result.kept) == (1, 1)
    row = Analysis.objects.get(bill=None)
    assert row.status == AnalysisStatus.DONE and row.result["register"] == "ADR_JDM"
    assert [c["provision"] for c in row.result["changes"]] == ["§ 2."]
    assert row.result["from_label"].endswith("(3.11.2026)")
    # The container's draft was read, never its explanatory memo.
    assert all(s["document"].endswith("#Eelnõu.docx") for s in row.sources)

    client.force_login(specialist)
    page = client.get(reverse("matters:matter_ai", kwargs={"pk": drafts.pk})).content.decode()
    assert "Tähtaeg lüheneb 10 päevale." in page
    assert "Justiits- ja Digiministeeriumi dokumendiregister" in page


def test_a_compared_pair_is_not_fetched_again(drafts, registers):
    bill_changes.run(_on(), 40, False, _model())
    registers.clear()
    assert register_drafts.waiting() == []
    bill_changes.run(_on(), 40, False, _model())
    assert registers == []


def test_a_container_without_a_draft_is_named_not_sent(drafts, registers, monkeypatch):
    monkeypatch.setattr(http, "get_bytes", lambda *a, **k: b"not a zip")
    model = _model()
    result = bill_changes.run(_on(), 40, False, model)
    assert result.sent == 0 and model.prompts == []
    assert any(register_drafts.NO_TEXT in note for note in result.notes)


def test_a_cover_letter_named_as_the_draft_is_not_taken_for_it(drafts, registers, monkeypatch):
    def container(path):
        handle = io.BytesIO()
        with zipfile.ZipFile(handle, "w") as archive:
            archive.writestr("mimetype", "application/vnd.etsi.asic-e+zip")
            archive.writestr(
                "Eelnõu Vabariigi Valitsusele esitamine.docx",
                "Esitame eelnõu. Vt jäätmeseaduse § 117 lõiget 3 ja § 12 lõiget 1.",
            )
            archive.writestr("261123_EN_TubS_RLS.docx", NEW if path.endswith("1003") else OLD)
            archive.writestr(
                "Märkustega arvestamise tabel.docx", "§ 1. märkus\n§ 2. märkus\n§ 3. x\n"
            )
        return handle.getvalue()

    monkeypatch.setattr(http, "get_bytes", lambda host, path, **k: container(path))
    bill_changes.run(_on(), 40, False, _model())
    row = Analysis.objects.get(bill=None)
    assert all(s["document"].endswith("#261123_EN_TubS_RLS.docx") for s in row.sources)


def test_a_large_draft_is_explained_in_parts_and_shown_as_one(drafts, registers, monkeypatch):
    from app.riigikogu import versions

    many_old = "".join(f"§ {n}. Tähtaeg on {n} päeva.\n" for n in range(1, 41))
    many_new = "".join(f"§ {n}. Tähtaeg on {n + 100} päeva.\n" for n in range(1, 41))
    monkeypatch.setattr(
        http,
        "get_bytes",
        lambda host, path, **k: _container(many_new if path.endswith("1003") else many_old),
    )
    model = analysis.MockModel(
        lambda prompt: {
            "changes": [
                {"provision": line.split(":")[0][2:], "explanation": "Tähtaeg muutub."}
                for line in prompt.splitlines()
                if line.startswith("- § ")
            ]
        }
    )
    bill_changes.run(_on(), 40, False, model)
    assert len(model.prompts) == 3  # 40 changes in parts of versions.PART_SIZE
    assert versions.PART_SIZE == 15
    (row,) = register_drafts.compared()
    assert row.status == AnalysisStatus.DONE and len(row.result["changes"]) == 40
    assert all(c["explanation"] == "Tähtaeg muutub." for c in row.result["changes"])
    # The pair is done: not asked again, the parts are not shown on their own.
    assert register_drafts.waiting() == []
    bill_changes.run(_on(), 40, False, model)
    assert len(model.prompts) == 3


def test_a_failed_part_fails_the_pair_and_only_it_is_asked_again(drafts, registers, monkeypatch):
    many_old = "".join(f"§ {n}. Tähtaeg on {n} päeva.\n" for n in range(1, 21))
    many_new = "".join(f"§ {n}. Tähtaeg on {n + 100} päeva.\n" for n in range(1, 21))
    monkeypatch.setattr(
        http,
        "get_bytes",
        lambda host, path, **k: _container(many_new if path.endswith("1003") else many_old),
    )
    calls = {"n": 0}

    def answer(prompt):
        calls["n"] += 1
        if "§ 16." in prompt and calls["n"] == 2:
            raise RuntimeError("stop_reason max_tokens")
        return {"changes": []}

    model = analysis.MockModel(answer)
    result = bill_changes.run(_on(), 40, False, model)
    assert result.failed == 1 and register_drafts.compared() == []
    bill_changes.run(_on(), 40, False, model)
    assert calls["n"] == 3
    (row,) = register_drafts.compared()
    assert row.status == AnalysisStatus.DONE


def test_few_but_long_changes_are_explained_in_parts(drafts, registers, monkeypatch):
    long_old = "".join(f"§ {n}. " + "Vana sõnastus. " * 900 + "\n" for n in range(1, 4))
    long_new = "".join(f"§ {n}. " + "Uus sõnastus. " * 900 + "\n" for n in range(1, 4))
    monkeypatch.setattr(
        http,
        "get_bytes",
        lambda host, path, **k: _container(long_new if path.endswith("1003") else long_old),
    )
    model = analysis.MockModel(lambda prompt: {"changes": []})
    bill_changes.run(_on(), 40, False, model)
    assert len(model.prompts) == 3  # three changes of ~13 000 characters each
    (row,) = register_drafts.compared()
    assert len(row.result["changes"]) == 3


def test_point_by_point_notes_explain_their_provision_and_done_pairs_ask_nothing(
    drafts, registers, monkeypatch
):
    long_old = "§ 1. " + "Vana sõnastus. " * 1500 + "\n§ 2. Tähtaeg on 5 päeva.\n"
    long_new = "§ 1. " + "Uus sõnastus. " * 1500 + "\n§ 2. Tähtaeg on 9 päeva.\n"
    monkeypatch.setattr(
        http,
        "get_bytes",
        lambda host, path, **k: _container(long_new if path.endswith("1003") else long_old),
    )

    def answer(prompt):
        if "- § 1." in prompt:
            return {
                "changes": [
                    {"provision": "§ 1 p 3 (tähtaeg)", "explanation": "Tähtaeg pikeneb."},
                    {"provision": "§ 1 p 7", "explanation": "Trahv kasvab.", "uncertain": True},
                    {"provision": "§ 10", "explanation": "Ei puutu."},
                ]
            }
        return {"changes": [{"provision": "§ 2.", "explanation": "Tähtaeg muutub."}]}

    model = analysis.MockModel(answer)
    bill_changes.run(_on(), 40, False, model)
    (row,) = register_drafts.compared()
    first, second = row.result["changes"]
    assert first["explanation"] == "§ 1 p 3 (tähtaeg): Tähtaeg pikeneb.\n\n§ 1 p 7: Trahv kasvab."
    assert first["uncertain"] is True
    assert second["explanation"] == "Tähtaeg muutub."
    assert row.result["dropped"] == ["§ 10"]
    asked = len(model.prompts)
    # The done pair is compared again on the next run: nothing is asked, not even parts
    # whose cached rows are gone.
    Analysis.objects.filter(result__has_key="part").delete()
    from app.riigikogu import versions

    pair = register_drafts.pairs()[0]
    old = register_drafts._source(pair.old, 1e12)
    new = register_drafts._source(pair.new, 1e12)
    versions.explain(bill=None, old=old, new=new, model=model)
    assert len(model.prompts) == asked
