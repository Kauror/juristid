"""`search_everything`: one question across every kind of record (docs/adr/0247).

It rides the ranked index (authorized in its own queryset) and adds Monitooring draft candidates
for callers the page is open to. Held here: it returns `search_records`' rows, a record the caller
may not read is not found, the candidates follow the page's audience rule (head, or everybody
once the head opened it), and the date filter and sort act on the records' own dates.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from app.matters.services import add_entry
from app.mcp_server import readers
from app.mcp_server.readers import InvalidArgument, NotFound
from app.register_watch import candidate_notices
from app.register_watch.models import TopicCandidate
from app.search.indexing import rebuild_all
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def public_origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


def _matter(owner, title, **extra):
    extra.setdefault("received_date", None)
    return factories.MatterFactory(owner=owner, title=title, **extra)


def _candidate(title):
    return TopicCandidate.objects.create(title=title, match_key=title.lower())


def _titles(answer):
    return [row["title"] for row in answer["results"]]


def test_it_returns_the_same_rows_as_search_records(specialist):
    matter = _matter(specialist, "Pakendiseaduse muutmine")
    add_entry(matter=matter, body="<p>Pakendiseadus vajab arutelu</p>", author=specialist)
    rebuild_all()

    everything = readers.search_everything(specialist, "pakendiseadus")
    records = readers.search_records(specialist, "pakendiseadus")

    assert everything["total"] == records["total"] >= 1
    assert everything["results"] == records["results"]
    assert everything["page"] == 1 and everything["per_page"] == 20
    assert everything["filters"]["sort"] == "relevance"


def test_a_user_who_reads_no_business_content_is_told_nothing(administrator):
    with pytest.raises(NotFound):
        readers.search_everything(administrator, "pakend")


def test_kinds_narrow_the_search(specialist):
    matter = _matter(specialist, "Pakendiseaduse muutmine")
    add_entry(matter=matter, body="<p>Pakendiseadus: märge</p>", author=specialist)
    rebuild_all()

    only_entries = readers.search_everything(specialist, "pakendiseadus", kinds=["ENTRY"])

    assert only_entries["results"]
    assert {row["source_kind"] for row in only_entries["results"]} == {"ENTRY"}


def test_the_date_filter_and_the_date_sort_use_the_records_own_dates(specialist):
    matter = _matter(specialist, "Energeetika arutelu")
    now = timezone.now()
    add_entry(
        matter=matter,
        body="<p>Vana energeetika märge</p>",
        author=specialist,
        occurred_at=now - timedelta(days=60),
    )
    add_entry(
        matter=matter,
        body="<p>Uus energeetika märge</p>",
        author=specialist,
        occurred_at=now - timedelta(days=2),
    )
    rebuild_all()
    cutoff = (timezone.localdate() - timedelta(days=30)).isoformat()

    recent = readers.search_everything(specialist, "energeetika", kinds=["ENTRY"], since=cutoff)
    newest_first = readers.search_everything(
        specialist, "energeetika", kinds=["ENTRY"], sort="date"
    )

    assert recent["total"] == 1
    days = [row["source_date"]["date"] for row in newest_first["results"]]
    assert days == sorted(days, reverse=True) and len(days) == 2


# -- draft candidates follow the Monitooring page's audience ------------------------------------


def test_the_head_finds_draft_candidates(department_head):
    _candidate("Pakendiseaduse muutmise eelnõu")

    answer = readers.search_everything(department_head, "pakendiseaduse eelnõu")

    row = next(r for r in answer["results"] if r["source_kind"] == "DRAFT_CANDIDATE")
    assert row["title"] == "Pakendiseaduse muutmise eelnõu"
    assert row["url"].startswith("https://juristid.example.test/")
    assert "model_assessment" in row


@pytest.mark.parametrize("who", ["specialist", "reader"])
def test_others_get_no_draft_candidates_until_the_head_opens_the_page(request, who):
    user = request.getfixturevalue(who)
    _candidate("Pakendiseaduse muutmise eelnõu")

    closed = readers.search_everything(user, "pakendiseaduse eelnõu")
    assert "DRAFT_CANDIDATE" not in {r["source_kind"] for r in closed["results"]}
    asked = readers.search_everything(user, "pakendiseaduse", kinds=["DRAFT_CANDIDATE"])
    assert asked["results"] == [] and asked["total"] == 0

    candidate_notices.set_everyone(True)
    opened = readers.search_everything(user, "pakendiseaduse eelnõu")
    assert "DRAFT_CANDIDATE" in {r["source_kind"] for r in opened["results"]}


# -- malformed arguments ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"kinds": ["NOPE"]},
        {"kinds": []},
        {"kinds": "ENTRY"},
        {"sort": "alphabetical"},
        {"since": "nonsense"},
        {"since": "2026-12-05", "until": "2026-12-01"},
        {"page": 6},
        {"page": 0},
    ],
)
def test_malformed_arguments_are_refused(specialist, kwargs):
    with pytest.raises(InvalidArgument):
        readers.search_everything(specialist, "pakend", **kwargs)
