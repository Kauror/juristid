"""«Küsi» reads documents: what it may read, what it never sends, and how much
(docs/adr/0260, amendment 27.12.2026). The model is a fake client; the readers are real."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any

import pytest

from app.core.enums import Visibility
from app.documents.derivatives import (
    DocumentDerivative,
    DocumentTextFragment,
    EmailAttachmentLink,
)
from app.documents.enums import DerivativeStatus
from app.documents.links import DocumentLink
from app.documents.scan_models import FileScan, FileScanState
from app.documents.services import add_evidence_version
from app.stats_chat import access, limits, loop, reading, services, tools
from app.stats_chat.enums import Audience, QuestionStatus
from app.stats_chat.models import ChatSettings, Question
from tests import factories
from tests.test_stats_chat import _final, _script, _tool_use

pytestmark = pytest.mark.django_db
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ANSWERS = "Vastaja Mari Maasikas ütles seda"


@pytest.fixture
def asker(settings, monkeypatch):
    settings.STATS_CHAT_ENABLED = True
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"
    monkeypatch.setattr(access, "model_key", lambda: "test-key-not-real")
    monkeypatch.setattr(limits, "month_spend", lambda today=None: limits.Spend(Decimal("0"), ()))
    ChatSettings.objects.update(audience=Audience.EVERYONE)
    return factories.UserFactory()


def _version(document: Any, content: bytes, name: str, mime: str, text: str) -> Any:
    version = add_evidence_version(
        document=document, content=content, original_filename=name, mime_type=mime
    )
    derivative = DocumentDerivative.objects.create(
        version=version,
        kind="EXTRACTED_TEXT",
        generator="test",
        generator_version="1",
        status=DerivativeStatus.ACTIVE,
    )
    DocumentTextFragment.objects.create(derivative=derivative, ordinal=1, text=text)
    document.refresh_from_db()
    return version


def _file(
    content: bytes = b"%PDF-1.4 a",
    name: str = "arvamus.pdf",
    mime: str = "application/pdf",
    text: str = "Koda toetab üleminekuaega kuni 17 kuud.",
    matter: Any = None,
) -> Any:
    document = factories.DocumentFactory(matter=matter or factories.MatterFactory())
    _version(document, content, name, mime, text)
    return document


def _fetch(user: Any, document: Any) -> tools.ToolRun:
    return tools.run(user, "fetch", {"id": f"doc:{document.pk}"})


def _closed(user: Any, document: Any) -> bool:
    run = _fetch(user, document)
    if run.outcome == "ok":
        return False
    assert (run.outcome, run.result, run.error) == ("closed", None, reading.CLOSED)
    listed = tools.run(user, "get_matter_documents", {"matter": str(document.matter_id)})
    (row,) = [r for r in listed.result["documents"] if r["id"] == f"doc:{document.pk}"]
    assert row["fetch_id"] is None and row["not_read_here"] == reading.CLOSED
    return True


def test_a_file_is_read_and_the_question_keeps_the_version_and_not_the_text(asker):
    document = _file()
    run = _fetch(asker, document)
    assert run.outcome == "ok" and "17 kuud" in run.for_model()
    step = run.as_step()
    assert "17 kuud" not in json.dumps(step, ensure_ascii=False)
    assert step["result"]["metadata"]["version_id"] == str(document.current_version_id)
    assert step["result"]["text_chars"] == len(run.result["text"])


def test_a_page_of_an_earlier_version_names_that_version(asker):
    document = _file()
    earlier = document.current_version_id
    page = DocumentTextFragment.objects.get(derivative__version_id=earlier)
    _version(document, b"%PDF-1.4 b", "arvamus2.pdf", "application/pdf", "Uus tekst.")
    assert document.current_version_id != earlier
    run = tools.run(asker, "fetch", {"id": f"frag:{page.pk}"})
    assert run.outcome == "ok"
    assert run.result["metadata"]["version_id"] == str(earlier)


@pytest.mark.parametrize(
    ("name", "mime"),
    [
        ("vastused.xlsx", XLSX),
        ("vastused.csv", "text/csv"),
        ("VASTUSED.XLS", "application/octet-stream"),
        ("vastused", XLSX),
    ],
)
def test_a_spreadsheet_is_not_read_wherever_it_stands(asker, name, mime):
    assert _closed(asker, _file(b"PK\x03\x04 rows", name, mime, ANSWERS))


def test_a_file_on_a_consultation_or_on_an_answer_to_one_is_not_read(asker):
    from app.matters.models import MatterEngagement, MatterExternalPosition

    matter = factories.MatterFactory()
    round_ = MatterEngagement.objects.create(matter=matter, title="Küsitlus")
    answer = MatterExternalPosition.objects.create(
        matter=matter, engagement=round_, organisation=factories.OrganisationFactory()
    )
    on_round, on_answer, plain = (
        _file(f"%PDF-1.4 {n}".encode(), text=ANSWERS, matter=matter) for n in range(3)
    )
    DocumentLink.objects.create(document=on_round, engagement=round_)
    DocumentLink.objects.create(document=on_answer, external_position=answer)
    assert _closed(asker, on_round) and _closed(asker, on_answer)
    assert not _closed(asker, plain)


def test_another_copy_and_an_attachment_of_a_consultations_file_are_not_read(asker):
    from app.matters.models import MatterEngagement

    matter = factories.MatterFactory()
    round_ = MatterEngagement.objects.create(matter=matter, title="Küsitlus")
    linked = _file(b"%PDF-1.4 same", text=ANSWERS, matter=matter)
    DocumentLink.objects.create(document=linked, engagement=round_)
    copy = _file(b"%PDF-1.4 same", text=ANSWERS)
    attachment = _file(b"%PDF-1.4 attached", text=ANSWERS, matter=matter)
    EmailAttachmentLink.objects.create(
        parent_version_id=linked.current_version_id,
        attachment_version_id=attachment.current_version_id,
        ordinal=1,
        declared_filename="vastus.pdf",
    )
    assert _closed(asker, copy) and _closed(asker, attachment)


def test_a_file_locked_by_the_virus_check_is_not_read(asker):
    content = b"%PDF-1.4 locked"
    document = _file(content)
    assert not _closed(asker, document)
    FileScan.objects.create(
        sha256=hashlib.sha256(content).hexdigest(), state=FileScanState.FOUND, detail="Made-Up"
    )
    assert _closed(asker, document)


def test_a_restricted_record_is_not_read_whoever_asks(asker):
    head = factories.DepartmentHeadFactory()
    document = _file()
    document.visibility_override = Visibility.RESTRICTED
    document.save(update_fields=["visibility_override"])
    assert _fetch(head, document).outcome == "not_found"
    matter = factories.MatterFactory(visibility=Visibility.RESTRICTED)
    run = tools.run(head, "get_matter", {"matter": str(matter.pk)})
    assert run.result is None and matter.title not in run.error


def test_a_removed_file_and_a_stranger_are_told_the_same(asker):
    survey = _file(b"PK\x03\x04 x", "vastused.xlsx", XLSX, ANSWERS)
    outsider = factories.AdministratorFactory()  # no business read without a grant
    assert _fetch(outsider, survey).outcome == "not_found"
    from django.utils import timezone

    type(survey).objects.filter(pk=survey.pk).update(removed_at=timezone.now())
    assert _fetch(asker, survey).outcome == "not_found"


def test_a_search_row_of_a_closed_file_has_no_extract(asker, monkeypatch):
    from app.mcp_server import readers

    survey = _file(b"PK\x03\x04 x", "vastused.xlsx", XLSX, ANSWERS)
    plain = _file(b"%PDF-1.4 z")
    page = DocumentTextFragment.objects.get(derivative__version_id=survey.current_version_id)
    rows = [
        {"id": f"doc:{survey.pk}", "snippet": ANSWERS},
        {"id": f"frag:{page.pk}", "snippet": ANSWERS},
        {"id": f"doc:{plain.pk}", "snippet": "üleminekuaeg"},
        {"id": f"matter:{plain.matter_id}", "snippet": "Teema"},
    ]
    monkeypatch.setattr(readers, "search_everything", lambda *a, **k: {"results": rows, "total": 4})
    run = tools.run(asker, "search_everything", {"query": "x"})
    assert [row["snippet"] for row in run.result["results"]] == ["", "", "üleminekuaeg", "Teema"]
    assert run.result["total"] == 4


def test_the_real_search_finds_the_file_and_gives_no_extract_of_it(asker):
    from app.search.indexing import rebuild_all

    survey = _file(b"PK\x03\x04 x", "vastused.xlsx", XLSX, "Metsandusvaidlus: " + ANSWERS)
    plain = _file(b"%PDF-1.4 z", text="Metsandusvaidlus jätkub.")
    rebuild_all()
    run = tools.run(asker, "search_everything", {"query": "Metsandusvaidlus"})
    assert run.outcome == "ok", run.error
    extracts = {row["matter"]["id"]: row["snippet"] for row in run.result["results"]}
    assert len(extracts) == 2
    assert "Mari Maasikas" not in run.for_model() and "jätkub" in run.for_model()
    assert {str(survey.matter_id), str(plain.matter_id)} == {
        key.removeprefix("matter:") for key in extracts
    }


def test_a_number_read_in_a_text_is_known_and_the_text_is_not_stored(asker):
    document = _file()
    client = _script(
        _tool_use("t1", "fetch", {"id": f"doc:{document.pk}"}),
        _final(
            points=[
                {
                    "text": "Koda toetas 17 kuud ja mitte 18 kuud.",
                    "sources": [{"call": 1, "quote": "toetab üleminekuaega kuni 17 kuud"}],
                }
            ]
        ),
    )
    question = services.ask(asker, "Mida koda arvas?", client_factory=lambda left, rec: client)
    assert question.status == QuestionStatus.ANSWERED
    assert question.unverified == ["18"]
    stored = json.dumps(Question.objects.get(pk=question.pk).steps, ensure_ascii=False)
    assert "üleminekuaega" not in stored
    sent = client.requests[1]["messages"][-1]["content"][0]["content"]
    assert "üleminekuaega" in sent


def test_reading_stops_at_the_questions_limit(asker, monkeypatch):
    monkeypatch.setattr(reading, "TOTAL_CHARS", reading.PART_CHARS + 10)
    documents = [_file(f"%PDF-1.4 {n}".encode()) for n in range(2)]
    client = _script(
        *(_tool_use(f"t{n}", "fetch", {"id": f"doc:{d.pk}"}) for n, d in enumerate(documents)),
        _final(answer="Vastus."),
    )
    found = loop.ask(asker, "x", run_ref="1", client_factory=lambda left, rec: client)
    assert [step["tool"] for step in found.steps] == ["fetch"]
    refused = client.requests[2]["messages"][-1]["content"][0]
    assert refused["is_error"] and refused["content"] == reading.FULL


def test_no_tool_returns_or_counts_a_restricted_record(asker):
    """Search, lists and figures too: for the head, who sees them everywhere else."""
    from app.stats_chat.loop import system_prompt

    head = factories.DepartmentHeadFactory()
    hidden = factories.MatterFactory(
        title="Salajane kaubandusasi", visibility=Visibility.RESTRICTED
    )

    def answers() -> dict[str, str]:
        asked = {
            "list_matters": {},
            "search_everything": {"query": "Salajane kaubandusasi"},
            "query_data": {"entity": "matters"},
            "get_recent_activity": {},
            "get_matter": {"matter": str(hidden.pk)},
        }
        runs = {name: tools.run(head, name, given) for name, given in asked.items()}
        assert all(runs[n].outcome == "ok" for n in ("list_matters", "search_everything"))
        # Search repeats the question's own words beside its results.
        found = (runs["search_everything"].result or {}).get("results")
        said = {name: str(run.result) + run.error for name, run in runs.items()}
        return {**said, "search_everything": str(found)}

    before = answers()
    counted = before["query_data"]
    assert not [name for name, text in before.items() if "Salajane" in text]
    type(hidden).objects.filter(pk=hidden.pk).update(visibility=Visibility.NORMAL)
    shown = answers()
    assert counted != shown["query_data"]
    assert "Salajane" in shown["list_matters"] and "Salajane" in shown["get_matter"]
    assert "never\n  say or guess how many are left out" in system_prompt("27.12.2026")
