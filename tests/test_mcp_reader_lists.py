"""What the reading tools list, and what they say about the rest of it."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import connection
from django.utils import timezone

from app.feedback.models import PageComment
from app.intelligence.enums import ImportantDateKind
from app.legacy_import import opinion_search
from app.matters.entry_services import add_entry
from app.matters.enums import MatterDataClass
from app.mcp_server import readers, schemas
from app.mcp_server.instructions import ANONYMOUS_INSTRUCTIONS, INSTRUCTIONS
from app.register_watch import candidate_notices
from app.register_watch.models import TopicCandidate, WatchFinding, WatchSource, WatchTarget
from tests import factories

pytestmark = pytest.mark.django_db

QUESTION = "Mida koda arvas maamaksu ja pakendiaktsiisi kohta?"


@pytest.fixture(autouse=True)
def public_origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


def _matter(owner, title="Näidisteema", **extra):
    extra.setdefault("received_date", None)
    return factories.MatterFactory(owner=owner, title=title, **extra)


def _candidate(title):
    return TopicCandidate.objects.create(title=title, match_key=title.lower())


def _titles(answer):
    return [row["title"] for row in answer["results"]]


# -- the retry on any of the words -------------------------------------------------------------


def test_the_retry_finds_drafts_and_findings_by_any_word(department_head):
    _candidate("Maamaksuseaduse muutmise eelnõu")
    _candidate("Maamaksu ja pakendiaktsiisi eelnõu")
    _candidate("Hankeseaduse eelnõu")
    matter = _matter(department_head)
    target = WatchTarget.objects.create(
        matter=matter, source=WatchSource.ADR_MKM, identifier="x", origin="PHRASE", label="x"
    )
    WatchFinding.objects.create(
        target=target, matter=matter, title="Pakendiaktsiisi kiri", external_id="1"
    )

    answer = readers.search_everything(department_head, QUESTION)

    assert "any of its content words" in answer["relaxed_note"]
    # The one holding both words first, though all are as new.
    assert _titles(answer)[0] == "Maamaksu ja pakendiaktsiisi eelnõu"
    assert sorted(_titles(answer)) == [
        "Maamaksu ja pakendiaktsiisi eelnõu",
        "Maamaksuseaduse muutmise eelnõu",
        "Pakendiaktsiisi kiri",
    ]
    assert {row["match_label"] for row in answer["results"]} == {"Pealkirja sõna"}
    assert not any("words_matched" in row for row in answer["results"])


def test_a_first_question_still_wants_every_word(department_head):
    _candidate("Maamaksuseaduse muutmise eelnõu")
    _candidate("Maamaksu ja pakendiaktsiisi eelnõu")

    answer = readers.search_everything(department_head, "maamaksu pakendiaktsiisi")

    assert "relaxed_note" not in answer
    assert _titles(answer) == ["Maamaksu ja pakendiaktsiisi eelnõu"]
    assert answer["results"][0]["match_label"] == "Pealkirjas on kõik sõnad"


def test_the_archive_is_asked_for_any_word_too(department_head, monkeypatch):
    asked = []
    real = opinion_search.search_archive

    def watching(*, user, filters):
        asked.append(filters.query)
        return real(user=user, filters=filters)

    monkeypatch.setattr(opinion_search, "search_archive", watching)
    readers.search_everything(department_head, QUESTION)
    assert asked[-1] == "maamaksu or pakendiaktsiisi"


# -- how much there is, and how far it can be paged ----------------------------------------------


def test_records_past_the_last_page_are_counted_by_kind(department_head, monkeypatch):
    monkeypatch.setattr(readers, "EVERYTHING_PER_PAGE", 1)
    monkeypatch.setattr(readers, "MAX_EVERYTHING_PAGES", 2)
    for number in range(3):
        _candidate(f"Pakendiseaduse eelnõu {number}")

    last = readers.search_everything(department_head, "pakendiseaduse", page=2)

    assert last["total"] == 3 and last["has_more"] is False
    assert last["total_by_kind"] == {"DRAFT_CANDIDATE": 3}
    assert "first 2 of these 3" in last["beyond_last_page_note"]
    assert "kinds" in last["beyond_last_page_note"]


def test_a_list_that_can_be_paged_whole_says_nothing_more(department_head):
    _candidate("Pakendiseaduse eelnõu")
    answer = readers.search_everything(department_head, "pakendiseaduse")
    assert answer["beyond_last_page_note"] is None and answer["has_more"] is False


def test_the_last_page_a_tool_serves_promises_no_other():
    assert readers.TOOL_PAGES == schemas.MAX_PAGE
    assert readers._has_more(1, 20, 21) is True
    assert readers._has_more(1, 20, 20) is False
    assert readers._has_more(9, 20, 1000) is True
    assert readers._has_more(10, 20, 1000) is False
    assert readers._has_more(5, 20, 1000, last_page=5) is False


def test_the_last_page_of_a_long_commencement_list(specialist, monkeypatch):
    monkeypatch.setattr(readers, "COMMENCEMENTS_PER_PAGE", 1)
    monkeypatch.setattr(readers, "TOOL_PAGES", 2)
    matter = _matter(specialist)
    for _ in range(3):
        factories.EffectiveDateFactory(matter=matter, date_value=timezone.localdate())

    assert readers.upcoming_commencements(specialist, page=1)["has_more"] is True
    last = readers.upcoming_commencements(specialist, page=2)
    assert last["total"] == 3 and last["has_more"] is False


def test_the_last_page_of_a_long_history_says_why_it_ends(specialist, monkeypatch):
    monkeypatch.setattr(readers, "ACTIVITY_PER_PAGE", 1)
    monkeypatch.setattr(readers, "TOOL_PAGES", 2)
    matter = _matter(specialist)
    for number in range(4):
        add_entry(matter=matter, body=f"<p>Märge {number}</p>", author=specialist)

    first = readers.matter_activity(specialist, str(matter.pk), page=1)
    last = readers.matter_activity(specialist, str(matter.pk), page=2)
    assert (first["has_more"], first["page_limit_reached"]) == (True, False)
    assert (last["has_more"], last["page_limit_reached"]) == (False, True)


# -- which records are listed --------------------------------------------------------------------


def test_a_past_window_still_lists_everything_overdue(specialist):
    today = timezone.localdate()
    missed = _matter(specialist, "Hiljem mööda lastud")
    factories.ImportantDateFactory(
        matter=missed,
        kind=ImportantDateKind.OTHER,
        date_value=today - timedelta(days=3),
    )

    answer = readers.upcoming_deadlines(
        specialist,
        start=(today - timedelta(days=30)).isoformat(),
        end=(today - timedelta(days=20)).isoformat(),
    )

    assert answer["total"] == 0
    assert [row["matter"]["title"] for row in answer["overdue"]] == ["Hiljem mööda lastud"]


def test_commencements_leave_test_matters_out(specialist):
    for title, data_class in (
        ("Päris", MatterDataClass.REAL),
        ("Katse", MatterDataClass.TEST),
    ):
        matter = _matter(specialist, title, data_class=data_class)
        factories.EffectiveDateFactory(matter=matter, date_value=timezone.localdate())
        factories.ImportantDateFactory(
            matter=matter,
            kind=ImportantDateKind.PLANNED_COMMENCEMENT,
            date_value=timezone.localdate(),
        )

    answer = readers.upcoming_commencements(specialist)

    assert answer["total"] == 1 and answer["informational_total"] == 1
    assert "Katse" not in str(answer)


def test_test_matters_do_not_push_real_activity_out(specialist, monkeypatch):
    monkeypatch.setattr(readers, "ACTIVITY_READ_LIMIT", 2)
    add_entry(matter=_matter(specialist, "Päris"), body="<p>Vana</p>", author=specialist)
    trial = _matter(specialist, "Katse", data_class=MatterDataClass.TEST)
    for number in range(3):
        add_entry(matter=trial, body=f"<p>Uus {number}</p>", author=specialist)

    answer = readers.recent_activity(specialist)

    assert [row["matter"]["title"] for row in answer["activities"]] == ["Päris"]
    assert answer["read_limit_reached"] is False
    assert readers.recent_activity(specialist, include_test_data=True)["read_limit_reached"] is True


@pytest.mark.parametrize("way", ["enable_seqscan", "enable_indexscan"])
def test_comments_of_one_moment_keep_one_order(specialist, way):
    for number in (1, 2, 3):
        PageComment.objects.create(
            number=number, author=specialist, page_family="teema", path="/x/", body="x"
        )
    PageComment.objects.update(created_at=timezone.now())
    with connection.cursor() as cursor:
        cursor.execute(f"SET LOCAL {way} = off")

    [group] = readers.feedback_list(specialist, status="all")["groups"]

    assert [comment["code"] for comment in group["comments"]] == ["TS-0003", "TS-0002", "TS-0001"]


def test_the_plain_search_says_that_it_falls_back():
    for text in (INSTRUCTIONS, ANONYMOUS_INSTRUCTIONS):
        assert "cannot say so" in " ".join(text.split())


def test_the_retry_keeps_the_pages_audience(specialist):
    _candidate("Maamaksuseaduse eelnõu")
    assert readers.search_everything(specialist, QUESTION)["total"] == 0
    candidate_notices.set_everyone(True)
    assert readers.search_everything(specialist, QUESTION)["total"] == 1
