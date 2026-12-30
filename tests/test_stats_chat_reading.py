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
from app.mcp_server import subjects
from app.stats_chat import access, limits, loop, reading, services, tools
from app.stats_chat.enums import Audience, QuestionStatus
from app.stats_chat.models import ChatSettings, Question
from tests import factories
from tests.test_stats_chat import _final, _script, _tool_use

pytestmark = pytest.mark.django_db
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ANSWERS = "Vastaja Mari Maasikas, mari@example.test, tel 5123 4567, ütles seda"
WITHOUT_CONTACTS = "Vastaja Mari Maasikas, [e-post], [telefon], ütles seda"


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


def _as_answers(user: Any, document: Any) -> bool:
    """Whether the file is read as one that may hold survey answers."""
    run = _fetch(user, document)
    assert run.outcome == "ok", run.error
    marked = run.result["metadata"].get("survey_answers") == reading.ANSWERS
    text = run.result["text"]
    assert (WITHOUT_CONTACTS in text) is marked and (ANSWERS in text) is not marked
    listed = tools.run(user, "get_matter_documents", {"matter": str(document.matter_id)})
    (row,) = [r for r in listed.result["documents"] if r["id"] == f"doc:{document.pk}"]
    assert row["fetch_id"] and "not_read_here" not in row
    return marked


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
def test_a_spreadsheet_is_read_without_contacts_wherever_it_stands(asker, name, mime):
    assert _as_answers(asker, _file(b"PK\x03\x04 rows", name, mime, ANSWERS))


def test_a_file_on_a_consultation_or_on_an_answer_to_one_is_read_without_contacts(asker):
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
    assert _as_answers(asker, on_round) and _as_answers(asker, on_answer)
    assert not _as_answers(asker, plain)


def test_another_copy_and_an_attachment_of_a_consultations_file_are_read_the_same(asker):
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
    assert _as_answers(asker, copy) and _as_answers(asker, attachment)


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


def test_a_locked_survey_file_is_not_read(asker):
    content = b"PK\x03\x04 locked"
    survey = _file(content, "vastused.xlsx", XLSX, ANSWERS)
    FileScan.objects.create(
        sha256=hashlib.sha256(content).hexdigest(), state=FileScanState.FOUND, detail="Made-Up"
    )
    assert _closed(asker, survey)


def test_extracts_lose_their_contacts_or_go(asker, monkeypatch):
    from app.mcp_server import readers

    survey = _file(b"PK\x03\x04 x", "vastused.xlsx", XLSX, ANSWERS)
    locked = _file(b"%PDF-1.4 locked", text=ANSWERS)
    plain = _file(b"%PDF-1.4 z")
    FileScan.objects.create(
        sha256=hashlib.sha256(b"%PDF-1.4 locked").hexdigest(),
        state=FileScanState.FOUND,
        detail="Made-Up",
    )
    page = DocumentTextFragment.objects.get(derivative__version_id=survey.current_version_id)
    rows = [
        {"id": f"doc:{survey.pk}", "snippet": ANSWERS},
        {"id": f"frag:{page.pk}", "snippet": ANSWERS},
        {"id": f"doc:{locked.pk}", "snippet": ANSWERS},
        {"id": f"doc:{plain.pk}", "snippet": "üleminekuaeg"},
        {"id": f"matter:{plain.matter_id}", "snippet": "Teema"},
    ]
    monkeypatch.setattr(readers, "search_everything", lambda *a, **k: {"results": rows, "total": 5})
    run = tools.run(asker, "search_everything", {"query": "x"})
    assert [row["snippet"] for row in run.result["results"]] == [
        WITHOUT_CONTACTS,
        WITHOUT_CONTACTS,
        "",
        "üleminekuaeg",
        "Teema",
    ]
    assert run.result["total"] == 5


def test_the_real_search_gives_a_survey_file_without_contacts(asker):
    from app.search.indexing import rebuild_all

    survey = _file(b"PK\x03\x04 x", "vastused.xlsx", XLSX, "Metsandusvaidlus: " + ANSWERS)
    rebuild_all()
    run = tools.run(asker, "search_everything", {"query": "Metsandusvaidlus"})
    assert run.outcome == "ok", run.error
    assert str(survey.matter_id) in run.for_model()
    assert "mari@" not in run.for_model() and "5123" not in run.for_model()


@pytest.mark.parametrize(
    ("query", "others"),
    [
        ("alampalk", ["töötasu alammäär", "alampalga", "miinimumpalk"]),
        ("Alampalga tõus", ["töötasu alammäär", "alampalga", "miinimumpalk"]),
        ("töötasu alammäär", ["alampalga", "miinimumpalk"]),
        ("automaks", ["mootorsõidukimaks"]),
        ("aastaaruanne", None),
    ],
)
def test_a_search_names_the_subjects_other_words(asker, query, others):
    run = tools.run(asker, "search_everything", {"query": query})
    assert run.outcome == "ok", run.error
    assert run.result.get("search_also") == others


def test_every_other_word_leads_back_to_its_own_subject():
    for beginnings, searches in subjects.SAME_SUBJECT:
        assert all(any(b in words.lower() for b in beginnings) for words in searches)


def _reading(source: str, covered: str, *, next_id: str | None = None, cut: bool = False) -> Any:
    about = {"covered": covered, "truncated": bool(next_id), "next_id": next_id}
    return {"id": source, "metadata": {**about, **({"fragment_cut": {"x": 1}} if cut else {})}}


def test_a_file_read_in_part_is_known_as_such():
    first = _reading("doc:a", "lk 1–lk 2 (parts 1–2 of 3)", next_id="doc:a@3")
    last = _reading("doc:a@3", "lk 3 (parts 3–3 of 3)")
    long_sheet = _reading("doc:b", "Leht1 (parts 1–1 of 1)", next_id="frag:c@9", cut=True)
    rest = _reading("frag:c@9", "Leht1 (parts 1–1 of 1)")
    assert reading.in_part([first]) and reading.in_part([last])
    assert not reading.in_part([first, last])
    assert reading.in_part([long_sheet]) and not reading.in_part([long_sheet, rest])
    assert not reading.in_part([{"id": "matter:x", "metadata": {}}]) and not reading.in_part([])


def test_a_survey_quote_is_not_widened_and_a_part_says_so(asker, monkeypatch, settings):
    settings.MCP_FETCH_MAX_CHARS = 1_000
    text = "Peeter Pirn | Tähtaeg on liiga lühike | Mari Maasikas\n" + "Muu vastus. " * 300
    survey = _file(b"PK\x03\x04 long", "vastused.xlsx", XLSX, text)
    client = _script(
        _tool_use("t1", "fetch", {"id": f"doc:{survey.pk}"}),
        _final(
            points=[
                {
                    "text": "Vastaja pidas tähtaega lühikeseks.",
                    "sources": [{"call": 1, "quote": "Tähtaeg on liiga lühike"}],
                }
            ]
        ),
    )
    question = services.ask(asker, "Mida vastati?", client_factory=lambda left, rec: client)
    (source,) = question.card["sources"]
    assert source["quote"] == "Tähtaeg on liiga lühike"
    assert source["part"] is True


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


# -- koda's opinions that were found and not read ---------------------------------------------


def _opinion(title: str, day: str, *, summary: str = "", matter: Any = None, text: str = "") -> Any:
    import datetime as dt

    from app.submissions.enums import SubmissionStatus

    matter = matter or factories.MatterFactory(title="Määruse eelnõu")
    document = _file(f"%PDF-1.4 {title}{day}".encode(), text=text or "Sisu.", matter=matter)
    return factories.SubmissionFactory(
        matter=matter,
        title=title,
        summary=summary,
        status=SubmissionStatus.SENT,
        sent_at=dt.datetime.fromisoformat(day + "T10:00:00+00:00"),
        final_version=document.current_version,
    )


def _wages(count: int = 2) -> list[Any]:
    return [
        _opinion(f"Töötasu alammäära kehtestamine {n}", f"20{n:02}-11-01")
        for n in range(10, 10 + count)
    ]


def _asked(asker: Any, *turns: Any) -> Question:
    client = _script(*turns)
    return services.ask(
        asker, "Mida koda alampalgast arvas?", client_factory=lambda left, rec: client
    )


def _shown(user: Any, question: Question) -> Any:
    from app.stats_chat import sources

    return sources.shown(question.card, sources.Reader(user))["unread"]


def test_the_opinions_a_search_names_and_nobody_opens_stand_under_the_answer(asker, client):
    from django.urls import reverse

    from app.stats_chat import present

    older, newer = _wages()
    read = _opinion("Miinimumpalga direktiiv", "2020-11-13", text="Koda toetab üleminekuaega väga.")
    _opinion("Tööturumeetmed", "2022-05-01", text="Räägib ka töötasu alammäärast.")
    question = _asked(
        asker,
        _tool_use("t1", "search_everything", {"query": "alampalk"}),
        _tool_use("t2", "fetch", {"id": f"doc:{read.final_version.document_id}"}),
        _final(
            points=[
                {"text": "Toetas.", "sources": [{"call": 2, "quote": "toetab üleminekuaega väga"}]}
            ]
        ),
    )
    assert question.card["unread"] == [str(newer.pk), str(older.pk)]
    found = question.steps[0]["result"]["sent_opinions"]
    assert found["total"] == 3 and found["newest"][0]["id"] == f"sub:{read.pk}"
    client.force_login(asker)
    page = client.get(
        reverse("stats_chat:ask"), {"vestlus": str(question.conversation)}
    ).content.decode()
    assert present.UNREAD in page and newer.title in page and "1.11.2011" in page
    lines = present.source_lines({"unread": _shown(asker, question)})
    assert lines == [present.UNREAD, f"1.11.2011 {newer.title}", f"1.11.2010 {older.title}"]


def test_not_knowing_names_them_too_and_a_figure_does_not(asker):
    _wages()
    search = _tool_use("t1", "search_everything", {"query": "töötasu alammäär"})
    assert (
        len(_asked(asker, search, _final(status="cannot", answer="Ma ei tea.")).card["unread"]) == 2
    )
    assert _asked(asker, search, _final(answer="Neid on 2.")).card["unread"] == []


def test_ten_at_most_and_how_many_more_as_the_person_may_see_them_now(asker):
    rows = _wages(13)
    question = _asked(
        asker,
        _tool_use("t1", "search_everything", {"query": "alampalga"}),
        _final(status="cannot", answer="Ma ei tea."),
    )
    shown = _shown(asker, question)
    assert (shown["total"], shown["more"], len(shown["rows"])) == (13, 3, 10)
    rows[-1].matter.visibility = Visibility.RESTRICTED
    rows[-1].matter.save()
    head = factories.DepartmentHeadFactory()
    for person in (asker, head):
        shown = _shown(person, question)
        assert shown["total"] == 12
        assert rows[-1].title not in [row["title"] for row in shown["rows"]]
    assert _shown(factories.AdministratorFactory(), question) is None


def test_words_too_common_or_too_short_name_no_opinions(asker, monkeypatch):
    _wages(3)
    assert len(subjects.opinions_named(asker, ["töötasu alammäära"])) == 3
    assert subjects.opinions_named(asker, ["on ja"]) == []
    monkeypatch.setattr(subjects, "TOO_COMMON", 2)
    assert subjects.opinions_named(asker, ["töötasu alammäära"]) == []


def test_a_sum_with_a_space_in_a_text_is_known():
    from app.stats_chat import answer

    known = answer.known_numbers("laenud 200–75 000 eurot")
    assert answer.unverified_numbers("Laenud 200 kuni 75 000 eurot.", known) == []
    assert answer.unverified_numbers("Laenud kuni 76 000 eurot.", known) == ["76 000"]


def test_an_ending_is_forgiven_and_another_word_is_not(asker):
    tax = _opinion("Mootorsõidukimaksu seaduse eelnõu", "2023-10-31", summary="Automaksust.")
    _opinion("Maksuvõla automaatne ajatamine", "2024-07-02")
    wage = _opinion("Alampalga tõus", "2023-04-24")
    for query in ("automaks", "automaksu", "mootorsõidukimaks"):
        assert subjects.opinions_named(asker, [query]) == [tax]
    for query in ("alampalk", "alampalga"):
        assert subjects.opinions_named(asker, [query]) == [wage]
