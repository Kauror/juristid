"""A Teema deleted for good leaves the stored questions too (docs/adr/0165 §5, 0260)."""

from __future__ import annotations

import io
import json
from typing import Any

import pytest
from django.urls import reverse
from openpyxl import load_workbook

from app.matters.deletion import (
    TOMBSTONE_TITLE,
    permanently_delete_matter,
    plan_matter_deletion,
)
from app.search.indexing import rebuild_all
from app.stats_chat import deleted_teema, services, sources
from app.stats_chat.models import Question
from tests import factories
from tests.test_stats_chat import _final, _script, _tool_use
from tests.test_stats_chat_reading import _file, asker  # noqa: F401
from tests.test_stats_chat_sources import QUOTE, TEXT

pytestmark = pytest.mark.django_db

TITLE = "Rebasekasvatuse piiramine"
OTHER = "Metsaveo korraldus"


def _delete(matter: Any) -> None:
    permanently_delete_matter(
        matter=matter,
        actor=factories.DepartmentHeadFactory(),
        confirmation=plan_matter_deletion(matter).digest,
    )


def _asked(user: Any, *calls: Any, question: str = "Mis teemad on?", **said: Any) -> Question:
    uses = [_tool_use(f"t{n}", name, args) for n, (name, args) in enumerate(calls, start=1)]
    client = _script(*uses, _final(**said))
    return services.ask(user, question, client_factory=lambda left, rec: client)


def _listed(user: Any, **said: Any) -> Question:
    table = {
        "title": f"Leitud: {TITLE}",
        "call": 1,
        "path": "results",
        "columns": [{"key": "title", "label": "Teema"}],
        "chart": "none",
    }
    return _asked(user, ("search_everything", {"query": "keskkond"}), tables=[table], **said)


def _shown(client: Any, user: Any, question: Question) -> list[str]:
    """The page and every download of the answer."""
    client.force_login(user)
    page = client.get(reverse("stats_chat:ask"), {"vestlus": str(question.conversation)})
    out = [page.content.decode()]
    for name, args in (
        ("table_csv", {"pk": question.pk, "index": 1}),
        ("table_xlsx", {"pk": question.pk, "index": 1}),
        ("answer_xlsx", {"pk": question.pk}),
    ):
        got = client.get(reverse(f"stats_chat:{name}", kwargs=args))
        assert got.status_code == 200, name
        if name == "table_csv":
            out.append(got.content.decode("utf-8-sig"))
            continue
        book = load_workbook(io.BytesIO(got.content))
        out.append(
            "\n".join(
                str(cell.value) for sheet in book for row in sheet.iter_rows() for cell in row
            )
        )
    return out


@pytest.fixture
def two(specialist):

    made = [
        factories.MatterFactory(owner=specialist, title=title, brief_summary="keskkond")
        for title in (TITLE, OTHER)
    ]
    rebuild_all()
    return made


def test_a_deleted_teema_leaves_the_table_and_every_download(client, asker, two):  # noqa: F811
    question = _listed(
        asker,
        question=f"Kas {TITLE} on lahti?",
        answer=f"{TITLE} ja {OTHER} on lahti.",
    )
    assert all(TITLE in shown and OTHER in shown for shown in _shown(client, asker, question))
    _delete(two[0])
    question.refresh_from_db()
    for shown in _shown(client, asker, question):
        assert TITLE not in shown and OTHER in shown
    stored = json.dumps([question.steps, question.card, question.unverified], ensure_ascii=False)
    assert TITLE not in stored and str(two[0].pk) not in stored
    assert question.text == f"Kas {TOMBSTONE_TITLE} on lahti?"
    assert question.card["answer"] == f"{TOMBSTONE_TITLE} ja {OTHER} on lahti."
    assert len(question.steps) == 1


def test_a_question_about_other_teemad_is_not_touched(asker, two):  # noqa: F811
    question = _listed(asker, answer="Vastus.")
    third = factories.MatterFactory(title="Kalapüügi kord")
    before = (question.steps, question.card, question.updated_at)
    _delete(third)
    question.refresh_from_db()
    assert (question.steps, question.card, question.updated_at) == before


def test_a_sentence_resting_on_the_deleted_teema_keeps_only_that_it_was_there(
    client,
    asker,  # noqa: F811
):
    document = _file(text=TEXT)
    point = {
        "text": "Koda soovis 17 kuu pikkust üleminekuaega.",
        "sources": [{"call": 1, "quote": QUOTE}],
    }
    question = _asked(asker, ("fetch", {"id": f"doc:{document.pk}"}), points=[point])
    assert question.card["points"]
    _delete(document.matter)
    question.refresh_from_db()
    stored = json.dumps([question.steps, question.card], ensure_ascii=False)
    assert "üleminekuaega" not in stored
    client.force_login(asker)
    page = client.get(reverse("stats_chat:ask"), {"vestlus": str(question.conversation)})
    assert sources.GONE in page.content.decode()


def test_an_answer_finished_after_the_deletion_does_not_bring_it_back(
    asker,  # noqa: F811
    two,
    monkeypatch,
):
    finished = services.loop.ask

    def ask(*args: Any, **kwargs: Any) -> Any:
        found = finished(*args, **kwargs)
        _delete(two[0])
        return found

    monkeypatch.setattr(services.loop, "ask", ask)
    question = _listed(asker, answer=f"{TITLE} on lahti.")
    question.refresh_from_db()
    assert TITLE not in json.dumps([question.steps, question.card], ensure_ascii=False)
    assert OTHER in json.dumps(question.card, ensure_ascii=False)


def test_a_document_read_while_its_teema_is_deleted_is_cleared_too(asker, monkeypatch):  # noqa: F811
    """The answer names the Teema only by what the fetched document says of it."""
    document = _file(text=TEXT)
    finished = services.loop.ask

    def ask(*args: Any, **kwargs: Any) -> Any:
        found = finished(*args, **kwargs)
        _delete(document.matter)
        return found

    monkeypatch.setattr(services.loop, "ask", ask)
    point = {"text": "Koda soovis 17 kuud.", "sources": [{"call": 1, "quote": QUOTE}]}
    question = _asked(asker, ("fetch", {"id": f"doc:{document.pk}"}), points=[point])
    question.refresh_from_db()
    assert question.card["points"][0]["text"] == ""
    assert "üleminekuaega" not in json.dumps([question.steps, question.card], ensure_ascii=False)


def _stored(rows: list[dict[str, Any]], keys: list[str], path: str = "rows") -> Question:
    table = {"call": 1, "path": path, "title": "Loend", "headers": keys, "keys": keys}
    table["rows"] = [[row[key] for key in keys] for row in rows]
    result: dict[str, Any] = {}
    node = result
    *above, last = path.split(".")
    for part in above:
        node = node.setdefault(part, {})
    node[last] = rows
    return Question(
        text="?", steps=[{"tool": "x", "outcome": "ok", "result": result}], card={"tables": [table]}
    )


def test_a_second_deletion_takes_its_own_row():
    ids = [f"0000000{n}-0000-7000-8000-000000000000" for n in range(1, 5)]
    rows = [{"id": f"matter:{pk}", "title": f"Teema number {pk[7]}"} for pk in ids]
    # A row that is not about the first Teema and writes its title out.
    rows.insert(0, {"id": "doc:a", "title": "Kiri: Teema number 1"})
    question = _stored(rows, ["title"])
    deleted_teema.clear(question, [ids[0]])
    deleted_teema.clear(question, [ids[2]])
    assert question.card["tables"][0]["rows"] == [
        [f"Kiri: {TOMBSTONE_TITLE}"],
        ["Teema number 2"],
        ["Teema number 4"],
    ]


def test_a_title_deep_in_another_record_goes_too():
    gone = "00000001-0000-7000-8000-000000000000"
    row = {
        "id": "matter:other",
        "title": OTHER,
        "chain": [{"id": f"matter:{gone}", "title": TITLE}],
        "notes": [{"said": f"Vt ka {TITLE}."}],
    }
    question = _stored([row], ["title"])
    deleted_teema.clear(question, [gone])
    left = question.steps[0]["result"]["rows"][0]
    assert left["title"] == OTHER and left["chain"] == [None]
    assert left["notes"] == [{"said": f"Vt ka {TOMBSTONE_TITLE}."}]


def test_a_table_inside_the_deleted_teemas_own_record_loses_its_rows():
    gone = "00000001-0000-7000-8000-000000000000"
    question = _stored([{"day": "1.2.2026"}], ["day"], path="matter.dates")
    question.steps[0]["result"]["matter"]["id"] = f"matter:{gone}"
    deleted_teema.clear(question, [gone])
    assert question.card["tables"][0]["rows"] == [] and question.steps[0]["result"] is None


def test_a_one_word_title_stays_an_ordinary_word():
    node = {"id": "matter:x", "title": "Käibemaks"}
    assert deleted_teema._names(node, "x") == set()


@pytest.mark.parametrize("status", ["REFUSED", "FAILED"])
def test_a_question_without_an_answer_stands_in_the_box_again(client, asker, status):  # noqa: F811
    import uuid

    question = Question.objects.create(
        user=asker, conversation=uuid.uuid4(), turn=1, text="Kordumatu küsimus", status=status
    )
    client.force_login(asker)
    page = client.get(reverse("stats_chat:ask"), {"vestlus": str(question.conversation)})
    state = client.get(reverse("stats_chat:state", kwargs={"pk": question.pk}))
    for answer in (page, state):
        body = answer.content.decode()
        assert ">Kordumatu küsimus</textarea>" in body
