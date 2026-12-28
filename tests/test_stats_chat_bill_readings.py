"""«Küsi» reads «Teiste seisukohad», «Mis eelnõus muutus», «Uued eelnõud» and the coming
commencements (docs/adr/0260, amendment 27.12.2026): what it may quote and what it never gets."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

import pytest
from django.utils import timezone

from app.ai_helpers.enums import Helper, ProposalStatus
from app.core.enums import Visibility
from app.register_watch.models import TopicCandidate
from app.stats_chat import sources, tools
from tests import factories
from tests.test_ai_helper_positions import _follow, bill  # noqa: F401
from tests.test_bill_readings_tools import (
    CHANGES,
    POSITIONS,
    WORDS,
    _ask,
    _changes,
    _decide,
    _on,
    _positions,
    change,
    position,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


def test_a_long_list_comes_in_pages_that_fit_one_answer(specialist, bill):  # noqa: F811
    _on(Helper.POSITIONS)
    _on(Helper.BILL_CHANGES)
    matter = _follow(bill)
    long = "Pikk lause " * 300
    _positions(bill, *(position(f"Liit {n}", f"{n} {long}") for n in range(23)))
    _changes(bill, *(change(f"§ {n}.", before=long, after=long) for n in range(17)))
    for name, rows, sizes in ((POSITIONS, "positions", (20, 3)), (CHANGES, "changes", (15, 2))):
        run = tools.run(specialist, name, {"matter": str(matter.pk)})
        assert run.outcome == "ok" and "[cut:" not in run.for_model()
        pages = [_ask(specialist, name, matter=str(matter.pk), page=n) for n in (1, 2)]
        assert tuple(len(page[rows]) for page in pages) == sizes
        assert [page["has_more"] for page in pages] == [True, False]


def test_a_comparison_with_a_restricted_opinion_of_kodas_is_not_read(specialist, bill):  # noqa: F811
    _on(Helper.POSITIONS)
    matter = _follow(bill)
    other = factories.MatterFactory()
    version = factories.DocumentVersionFactory(document=factories.DocumentFactory(matter=other))
    opinion = factories.SubmissionFactory(matter=other, final_version=version)
    _positions(bill, position("Liit"), read=("fail-Liit", f"arvamus-{opinion.pk}"))
    asked = {"matter": str(matter.pk)}
    assert tools.run(specialist, POSITIONS, asked).result["total"] == 1
    type(other).objects.filter(pk=other.pk).update(visibility=Visibility.RESTRICTED)
    closed = tools.run(specialist, POSITIONS, asked).result
    assert closed["total"] == 0 and closed["bills"][0]["compared_on"] is None


def _built(run: Any, quote: str) -> list[dict[str, Any]]:
    point = {"text": "Lause.", "sources": [{"call": 1, "quote": quote}]}
    return sources.build([point], [run])[1]


def test_kysi_quotes_the_words_never_the_ais_reading(specialist, bill):  # noqa: F811
    from app.stats_chat import present

    _on(Helper.POSITIONS)
    matter = _follow(bill)
    said = position("Liit")
    _positions(bill, said)
    run = tools.run(specialist, POSITIONS, {"matter": str(matter.pk)})
    assert _built(run, "Liit on nõus.") == []
    (source,) = _built(run, "toetab aruandluskohustuse kaotamist")
    shown = present.source(source)
    assert (shown["name"], shown["quote"], shown["label"]) == (
        "Teiste seisukohad: Liit",
        WORDS,
        "AI: kinnitamata",
    )
    assert sources.Reader(specialist).may_open(source)
    _decide(matter, said, ProposalStatus.DISMISSED)
    assert not sources.Reader(specialist).may_open(source)


def test_kysi_quotes_a_draft_while_the_helper_is_on(specialist, bill):  # noqa: F811
    _on(Helper.BILL_CHANGES)
    matter = _follow(bill)
    _changes(bill, change("§ 2."))
    run = tools.run(specialist, CHANGES, {"matter": str(matter.pk)})
    assert _built(run, "Tähtaeg lüheneb.") == []
    for words in ("esitatakse 30 päeva jooksul", "esitatakse 10 päeva jooksul"):
        (source,) = _built(run, words)
        assert source["title"] == "Mis eelnõus muutus: 892 SE § 2."
        assert sources.Reader(specialist).may_open(source)
    _on(Helper.BILL_CHANGES, enabled=False)
    assert not sources.Reader(specialist).may_open(source)


def test_kysi_reads_new_drafts_and_dates_without_those_of_a_restricted_teema(settings):
    settings.MCP_OPEN_READ = True
    head = factories.UserFactory()
    hidden = factories.MatterFactory(title="Salajane teema", visibility=Visibility.RESTRICTED)
    open_one = factories.MatterFactory(title="Avalik teema")
    day = timezone.localdate() + dt.timedelta(days=5)
    for matter in (hidden, open_one):
        factories.EffectiveDateFactory(matter=matter, date_value=day)
        TopicCandidate.objects.create(
            title=f"Eelnõu: {matter.title}", match_key=str(matter.pk), matter=matter
        )
    seen = []
    for name, given in (
        ("get_upcoming_commencements", {}),
        ("list_draft_candidates", {"status": "all"}),
    ):
        run = tools.run(head, name, given)
        assert run.outcome == "ok", run.error
        seen.append(run.for_model())
    assert all("Avalik teema" in text and "Salajane" not in text for text in seen)


def test_a_closed_list_of_new_drafts_is_not_told_as_an_empty_one(settings, specialist):
    settings.MCP_OPEN_READ = False
    row = TopicCandidate.objects.create(title="Pakendiseaduse muutmine", match_key="x")
    closed = tools.run(specialist, "list_draft_candidates", {})
    assert "not open to this person" in closed.for_model() and "Pakendi" not in closed.for_model()
    one = tools.run(specialist, "get_draft_candidate", {"candidate": str(row.pk)})
    gone = tools.run(specialist, "get_draft_candidate", {"candidate": str(uuid.uuid4())})
    assert one.for_model() == gone.for_model() and one.error == tools.NOT_FOUND
    head = tools.run(factories.DepartmentHeadFactory(), "list_draft_candidates", {})
    assert head.outcome == "ok" and "Pakendi" in head.for_model()
