"""«Küsi»: each sentence with its source, checked by the application and asked for again each
time (docs/adr/0260, amendment 27.12.2026). The model is a fake client."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from typing import Any

import pytest
from django.urls import reverse
from django.utils import timezone

from app.core.enums import Visibility
from app.documents.scan_models import FileScan, FileScanState
from app.stats_chat import loop, services, sources, tools
from app.stats_chat.enums import QuestionStatus
from app.stats_chat.models import Question
from tests.test_stats_chat import _final, _script, _tool_use
from tests.test_stats_chat_reading import _file, _version, asker  # noqa: F401

pytestmark = pytest.mark.django_db
TEXT = "Esimene lause. Koda toetab „pikemat”  üleminekuaega\nkuni 17 kuud, kui kulud on teada."
QUOTE = 'Koda toetab "pikemat" üleminekuaega kuni 17 kuud'
SAID = "Koda soovis 17 kuu pikkust üleminekuaega."


def _point(text: str = SAID, quote: str = QUOTE, call: int = 1) -> dict[str, Any]:
    return {"text": text, "sources": [{"call": call, "quote": quote}]}


def _asked(user: Any, document: Any, *points: Any, **said: Any) -> Question:
    client = _script(
        _tool_use("t1", "fetch", {"id": f"doc:{document.pk}"}),
        _final(points=list(points), **said),
    )
    return services.ask(user, "Mida koda arvas?", client_factory=lambda left, rec: client)


def _page(client: Any, user: Any, question: Question) -> str:
    client.force_login(user)
    found = client.get(reverse("stats_chat:ask"), {"vestlus": str(question.conversation)})
    return found.content.decode()


def test_a_sentence_is_shown_with_the_documents_own_words_name_and_link(client, asker):  # noqa: F811
    document = _file(text=TEXT)
    question = _asked(asker, document, _point())
    assert question.status == QuestionStatus.ANSWERED and question.unverified == []
    (source,) = question.card["sources"]
    assert (
        source["quote"] == "Koda toetab „pikemat” üleminekuaega kuni 17 kuud, kui kulud on teada."
    )
    assert source["title"] == document.title
    assert source["version"] == str(document.current_version_id)
    page = _page(client, asker, question)
    assert SAID in page and source["quote"] in page and "Allikad" in page
    assert f'href="{source["url"]}"' in page and str(document.pk) in source["url"]


@pytest.mark.parametrize(
    ("quote", "call"),
    [
        ("Koda toetab lühemat üleminekuaega", 1),  # not in the text
        ("Koda", 1),  # stands anywhere, proves nothing
        ("", 1),
        (QUOTE, 2),  # no such call
        (QUOTE, 0),
    ],
)
def test_a_sentence_whose_source_does_not_hold_is_left_out(client, asker, quote, call):  # noqa: F811
    question = _asked(asker, _file(text=TEXT), _point(), _point("Väljamõeldis.", quote, call))
    assert [p["text"] for p in question.card["points"]] == [SAID]
    assert question.card["left_out"] == 1 and "Väljamõeldis" not in str(question.card)
    assert "Üks lause jäi näitamata, sest selle allikat ei leitud." in _page(
        client, asker, question
    )


@pytest.mark.parametrize(
    "said",
    [
        {"answer": "Koda toetas seda."},
        {"answer": "Koda ei öelnud midagi.", "status": "cannot"},
        {"points": [_point("Väljamõeldis.", "seda tekstis ei ole")]},
    ],
)
def test_without_a_source_the_answer_is_that_it_does_not_know(asker, said):  # noqa: F811
    points = said.pop("points", []) if "points" in said else []
    question = _asked(asker, _file(text=TEXT), *points, **said)
    assert question.status == QuestionStatus.CANNOT
    assert question.card["answer"] == sources.UNKNOWN and question.card["points"] == []


def test_a_sentence_beside_the_sourced_ones_is_not_shown(asker):  # noqa: F811
    question = _asked(asker, _file(text=TEXT), _point(), answer="Allikata väide.")
    assert question.card["answer"] == SAID


def test_a_number_its_own_source_does_not_hold_is_marked(asker):  # noqa: F811
    document = _file(text=TEXT)
    document.title = "Arvamus"  # the numbered name of a made-up one could be the 19th
    document.save(update_fields=["title"])
    question = _asked(asker, document, _point("Koda soovis 17, mitte 19 kuud."))
    assert question.unverified == ["19"]


def _deleted(document: Any) -> None:
    type(document).objects.filter(pk=document.pk).update(removed_at=timezone.now())


def _restricted(document: Any) -> None:
    document.visibility_override = Visibility.RESTRICTED
    document.save(update_fields=["visibility_override"])


def _teema_deleted(document: Any) -> None:
    type(document.matter).objects.filter(pk=document.matter_id).update(deleted_at=timezone.now())


def _locked(document: Any) -> None:
    FileScan.objects.create(
        sha256=hashlib.sha256(b"%PDF-1.4 a").hexdigest(), state=FileScanState.FOUND, detail="x"
    )


@pytest.mark.parametrize("closed", [_deleted, _restricted, _teema_deleted, _locked])
def test_a_closed_source_takes_its_sentence_and_quote_along(
    client,
    asker,  # noqa: F811
    closed,
    monkeypatch,
):
    document = _file(text=TEXT)
    document.title = "Eriline failinimi"
    document.save(update_fields=["title"])
    question = _asked(asker, document, _point("Koda soovis 17, mitte 19 kuud."))
    assert "Eriline failinimi" in _page(client, asker, question)
    closed(document)
    page = _page(client, asker, question)
    assert sources.GONE in page
    for piece in ("Eriline failinimi", "üleminekuaega", "mitte 19", "arve ei leidu"):
        assert piece not in page
    told: list[Any] = []
    monkeypatch.setattr(
        loop, "ask", lambda *a, earlier, **k: told.extend(earlier) or loop.Outcome("failed")
    )
    services.ask(asker, "Ja edasi?", question.conversation)
    assert told == [("Mida koda arvas?", sources.GONE)]
    book = client.get(reverse("stats_chat:answer_xlsx", kwargs={"pk": question.pk}))
    assert _cells(book.content).count("üleminekuaega") == 0


def _cells(content: bytes) -> str:
    import io

    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(content))
    return "\n".join(str(c.value) for sheet in book for row in sheet.iter_rows() for c in row)


def test_the_excel_file_names_the_sources(client, asker):  # noqa: F811
    question = _asked(asker, _file(text=TEXT), _point())
    client.force_login(asker)
    book = client.get(reverse("stats_chat:answer_xlsx", kwargs={"pk": question.pk}))
    text = _cells(book.content)
    assert SAID in text and "[1] " in text and "kuni 17 kuud, kui kulud on teada.»" in text


def test_a_newer_version_changes_neither_the_quote_nor_the_answer(client, asker):  # noqa: F811
    document = _file(text=TEXT)
    question = _asked(asker, document, _point())
    _version(document, b"%PDF-1.4 new", "uus.pdf", "application/pdf", "Hoopis teine tekst.")
    page = _page(client, asker, question)
    assert SAID in page and "„pikemat”" in page and sources.GONE not in page


def test_the_page_shows_where_in_the_file_and_what_was_not_read(client, asker):  # noqa: F811
    from app.documents.derivatives import DocumentTextFragment

    document = _file(text="Sissejuhatus on siin.")
    page_one = DocumentTextFragment.objects.get(derivative__version_id=document.current_version_id)
    DocumentTextFragment.objects.create(
        derivative=page_one.derivative, ordinal=2, text=TEXT, locator_label="lk 2"
    )
    question = _asked(asker, document, _point())
    question.card["read_to_the_limit"] = 6
    question.save(update_fields=["card"])
    page = _page(client, asker, question)
    assert f"{document.title}, lk 2" in page
    assert "Lugesin 6 dokumenti, rohkem ühe küsimuse jaoks ei mahtunud." in page


def _proposals(basis: str) -> Any:
    item = {
        "koda_words": "Teeme ettepaneku jätta kohustus välja.",
        "result": "Jah",
        "basis": basis,
        "source": {
            "source_title": "Seletuskiri",
            "passage": "Kohustus ei laiene väikesele tööandjale.",
            "url": "https://example.test/seletuskiri",
        },
        "opinion": {"id": "sub:x", "title": "Arvamus", "sent": "2025-05-06", "url": "/a"},
        "matter": {"title": "Tööaeg"},
    }
    return SimpleNamespace(name="get_koda_proposals", outcome="ok", result={"proposals": [item]})


@pytest.mark.parametrize(
    ("basis", "label"), [("confirmed", "Juristi kinnitatud"), ("ai", "AI: kinnitamata")]
)
def test_a_proposals_result_says_who_says_so(basis, label):
    from app.stats_chat import present

    points, found, left_out = sources.build(
        [_point(quote="Kohustus ei laiene väikesele"), _point(quote="jätta kohustus välja")],
        [_proposals(basis)],
    )
    assert left_out == 0 and [p["sources"] for p in points] == [[1], [2]]
    shown = [present.source(row) for row in found]
    assert [row["label"] for row in shown] == [label, ""]
    assert shown[1]["where"] == "Tööaeg · 6.5.2025"
    # As drawn: Juristid's own page, and the result in a paragraph of its own.
    assert (shown[0]["name"], shown[0]["url"]) == (sources.PROPOSALS_TITLE, "/a")
    card = {
        "points": [{**p, "gone": False} for p in (points[1], points[1], points[0])],
        "sources": [{**row, "number": n} for n, row in enumerate(found, start=1)],
    }
    assert [(p["kind"], len(p["points"])) for p in sources.paragraphs(card)] == [
        ("said", 2),
        ("result", 1),
    ]


def test_a_search_result_is_no_source():
    run = SimpleNamespace(
        name="search_everything", outcome="ok", result={"results": [{"snippet": TEXT}]}
    )
    assert sources.build([_point()], [run]) == ([], [], 1)


def test_an_address_that_is_no_web_address_is_not_a_link():
    from app.stats_chat import present

    assert present.source({"title": "x", "url": "javascript:alert(1)"})["url"] == ""


def test_a_card_without_sources_is_shown_as_it_was_stored(asker):  # noqa: F811
    card = {"answer": "40 arvamust.", "tables": []}
    assert sources.shown(card, sources.Reader(asker)) == card


def test_a_real_proposals_passage_is_a_source_while_it_stands(specialist, settings):
    from app.ai_helpers.enums import ProposalStatus
    from app.ai_helpers.models import ProposalOutcome
    from tests.test_proposal_results import AI_YES, _mixed
    from tests.test_statistika_proposal_outcomes import _on

    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"
    _on()
    _mixed(AI_YES)
    ProposalOutcome.objects.update(quote="Kohustus ei laiene väikesele tööandjale.")
    run = tools.run(specialist, "get_koda_proposals", {})
    _, (source,), left_out = sources.build([_point(quote="ei laiene väikesele tööandjale")], [run])
    assert left_out == 0 and source["outcome"] and source["basis"] == "ai"
    assert sources.Reader(specialist).may_open(source)
    ProposalOutcome.objects.update(status=ProposalStatus.DISMISSED)
    assert not sources.Reader(specialist).may_open(source)


LETTER = (
    "Kiri 04.11.2026 nr 4/12.\nKoda teeb ettepaneku muuta eelnõu § 7. lõiget ja\n"
    "näha ette vähemalt 12-kuuline\nüleminekuaeg. Samuti ei ole see piisav."
)


@pytest.mark.parametrize(
    ("copied", "shown"),
    [
        (
            "näha ette vähemalt 12-kuuline",
            "Koda teeb ettepaneku muuta eelnõu § 7. lõiget ja näha ette vähemalt 12-kuuline "
            "üleminekuaeg.",
        ),
        ("Samuti ei ole see piisav.", "Samuti ei ole see piisav."),
        ("Samuti ei ole see", "Samuti ei ole see piisav."),
        ("üleminekuaeg. Samuti ei ole", None),  # over a sentence's end: both whole
    ],
)
def test_a_copied_line_is_shown_as_the_sentence_it_stands_in(copied, shown):
    """The trial of 27.12.2026: the model copies one printed line of a letter."""
    words = sources._found(copied, LETTER, whole_sentence=True)
    if shown is None:
        shown = LETTER.replace("\n", " ").partition("nr 4/12. ")[2]
    assert words == shown
    assert words in LETTER.replace("\n", " ")  # word for word, line breaks as spaces


def test_a_sentence_too_long_to_show_is_cut_where_it_says_so():
    long = "Algus " + "sõna " * 60 + "koda toetab seda mõtet " + "veel " * 60 + "lõpp."
    words = sources._found("koda toetab seda mõtet", long, whole_sentence=True)
    assert words == "…koda toetab seda mõtet…"
    assert sources._found("ei ole siin sellist", long, whole_sentence=True) == ""


def test_the_day_a_letter_was_sent_is_a_known_number(asker):  # noqa: F811
    said = "Koda saatis kirja 4.11.2026."
    question = _asked(asker, _file(text=LETTER), _point(said, "Koda teeb ettepaneku muuta"))
    assert question.unverified == []
    other = _asked(asker, _file(text=LETTER), _point("Saadeti 5.11.2026.", "Koda teeb ettepaneku"))
    # The year alone is known only while it is the current one.
    assert other.unverified[0] == "5.11"


def test_the_shown_sentence_has_only_the_pages_own_words(asker):  # noqa: F811
    """The reader puts «[lk 1]» between pages; no quote may take it in."""
    from app.documents.derivatives import DocumentTextFragment

    document = _file(text="Koda toetab pikemat\nüleminekuaega, sest")
    page = DocumentTextFragment.objects.get(derivative__version__document=document)
    page.pk, page.ordinal, page.text = None, 2, "ettevõtjad vajavad aega.\nMuud märkused puuduvad."
    page._state.adding = True
    page.save()
    question = _asked(
        asker,
        document,
        _point("Koda toetas.", "Koda toetab pikemat"),
        _point("Aega on vaja.", "ettevõtjad vajavad aega"),
    )
    assert [s["quote"] for s in question.card["sources"]] == [
        "Koda toetab pikemat üleminekuaega, sest…",
        "ettevõtjad vajavad aega.",
    ]
