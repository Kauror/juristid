"""`list_draft_candidates` and `get_draft_candidate`: Monitooring «Uued eelnõud» (docs/adr/0243 §4).

The audience rule is the page's own and is the first thing held here: the head, or everybody once
the head opened the page. After it come the population, the summary, the related-Teema rule and the
labels: the model's strength and reason are its opinion, a candidate has no deadline of its own.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from app.matters.enums import MatterDataClass
from app.mcp_server import readers
from app.mcp_server.readers import InvalidArgument, NotFound
from app.register_watch import candidate_notices
from app.register_watch.models import (
    CandidateItem,
    CandidateStatus,
    Strength,
    TopicCandidate,
    WatchSource,
)
from tests import factories

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def public_origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


def _candidate(title="Pakendiseaduse muutmise eelnõu", *, days_ago=0, **kwargs):
    kwargs.setdefault("match_key", title.lower())
    row = TopicCandidate.objects.create(title=title, **kwargs)
    TopicCandidate.objects.filter(pk=row.pk).update(
        listed_at=timezone.now() - timedelta(days=days_ago)
    )
    row.refresh_from_db()
    return row


def _item(candidate, external_id, source=WatchSource.ADR_MKM, **kwargs):
    kwargs.setdefault("title", "Eelnõu kooskõlastamiseks")
    return CandidateItem.objects.create(
        candidate=candidate, source=source, external_id=external_id, **kwargs
    )


def _refusal(call):
    with pytest.raises(NotFound) as caught:
        call()
    return str(caught.value)


# -- who may see it: the page's own rule -------------------------------------------------


def test_the_head_sees_the_page_even_when_it_is_not_open_to_everyone(department_head):
    _candidate()

    assert readers.draft_candidates(department_head)["total"] == 1


@pytest.mark.parametrize("role", ["specialist", "reader"])
def test_a_colleague_is_refused_until_the_head_opens_the_page(role, request, department_head):
    user = request.getfixturevalue(role)
    row = _candidate()

    with pytest.raises(NotFound):
        readers.draft_candidates(user)
    with pytest.raises(NotFound):
        readers.draft_candidate(user, str(row.pk))

    candidate_notices.set_everyone(True)
    assert readers.draft_candidates(user)["total"] == 1
    assert readers.draft_candidate(user, str(row.pk))["id"] == str(row.pk)

    candidate_notices.set_everyone(False)
    with pytest.raises(NotFound):
        readers.draft_candidates(user)


def test_the_refusal_is_the_same_for_an_existing_and_a_missing_candidate(specialist):
    row = _candidate()
    existing = _refusal(lambda: readers.draft_candidate(specialist, str(row.pk)))
    missing = _refusal(lambda: readers.draft_candidate(specialist, str(uuid.uuid4())))

    assert existing == missing


def test_an_administrator_without_a_business_role_reads_nothing(administrator):
    candidate_notices.set_everyone(True)
    with pytest.raises(NotFound):
        readers.draft_candidates(administrator)


# -- the list ------------------------------------------------------------------------------


def test_the_default_is_the_pages_waiting_list_newest_first(department_head):
    _candidate("Vanem", days_ago=5)
    _candidate("Uuem", days_ago=1)
    _candidate("Märgitud", days_ago=3, status=CandidateStatus.DISMISSED)

    answer = readers.draft_candidates(department_head)

    assert [row["title"] for row in answer["candidates"]] == ["Uuem", "Vanem"]
    assert answer["filters"]["status"] == "waiting"
    assert answer["page_url"].startswith("https://juristid.example.test/monitooring/")


def test_a_row_labels_the_model_text_as_opinion_and_unjudged_reads_unjudged(department_head):
    _candidate("Hinnatud", strength=Strength.STRONG, reason="Puudutab pakendiettevõtjaid.")
    _candidate("Hindamata", strength="")

    rows = {row["title"]: row for row in readers.draft_candidates(department_head)["candidates"]}

    assert rows["Hinnatud"]["model_assessment"] == {
        "is_model_opinion": True,
        "strength": "STRONG",
        "strength_label": "Tugev",
        "reason": "Puudutab pakendiettevõtjaid.",
    }
    assert rows["Hindamata"]["model_assessment"]["strength"] == "UNJUDGED"
    assert rows["Hindamata"]["model_assessment"]["strength_label"] == "Hindamata"
    assert "is_fact" not in rows["Hinnatud"]


def test_rows_say_where_the_page_puts_them(department_head):
    _candidate("Näidatud", strength=Strength.STRONG)
    _candidate("Peidetud", strength=Strength.WEAK)
    _candidate("Nimetu", match_key="")

    groups = {
        row["title"]: row["page_group"]
        for row in readers.draft_candidates(department_head)["candidates"]
    }

    assert groups == {"Näidatud": "shown", "Peidetud": "folded", "Nimetu": "nameless"}


def test_document_dates_and_sources_come_from_the_documents(department_head):
    row = _candidate()
    _item(row, "a", occurred_on=dt.date(2026, 11, 20))
    _item(row, "b", source=WatchSource.RIIGIKOGU, occurred_on=dt.date(2026, 12, 2))

    [shown] = readers.draft_candidates(department_head)["candidates"]

    assert shown["first_document"]["date"] == "2026-11-20"
    assert shown["latest_document"]["date"] == "2026-12-02"
    assert shown["document_count"] == 2
    assert len(shown["sources"]) == 2 and "Riigikogu" in shown["sources"]


def test_filters_narrow_before_counting(department_head):
    ministry = _candidate("Ministeeriumi", strength=Strength.STRONG, days_ago=10)
    _item(ministry, "m")
    parliament = _candidate("Riigikogu", strength=Strength.POSSIBLE, days_ago=2)
    _item(parliament, "r", source=WatchSource.RIIGIKOGU)

    def titles(**kwargs):
        answer = readers.draft_candidates(department_head, **kwargs)
        return [row["title"] for row in answer["candidates"]]

    assert titles(strength="STRONG") == ["Ministeeriumi"]
    assert titles(source="RIIGIKOGU") == ["Riigikogu"]
    assert titles(source="MINISTRY") == ["Ministeeriumi"]
    today = timezone.localdate()
    assert titles(since=(today - timedelta(days=5)).isoformat()) == ["Riigikogu"]
    assert titles(until=(today - timedelta(days=5)).isoformat()) == ["Ministeeriumi"]
    assert readers.draft_candidates(department_head, strength="STRONG")["summary"]["total"] == 1


def test_the_summary_counts_the_whole_filter_not_the_page(department_head):
    for number in range(readers.CANDIDATES_PER_PAGE + 2):
        _candidate(f"Eelnõu {number:02d}", strength=Strength.POSSIBLE, days_ago=10)

    first = readers.draft_candidates(department_head)
    second = readers.draft_candidates(department_head, page=2)

    assert first["summary"]["total"] == readers.CANDIDATES_PER_PAGE + 2 == first["total"]
    assert len(first["candidates"]) == readers.CANDIDATES_PER_PAGE and first["has_more"] is True
    assert len(second["candidates"]) == 2 and second["has_more"] is False


def test_the_summary_says_taken_up_set_aside_and_how_long_it_waited(department_head):
    _candidate("Ootel 1", days_ago=10, strength=Strength.STRONG)
    _candidate("Ootel 2", days_ago=20, strength="")
    added = _candidate(
        "Lisatud", days_ago=9, status=CandidateStatus.ADDED, strength=Strength.STRONG
    )
    attached = _candidate("Seotud", days_ago=8, status=CandidateStatus.ATTACHED)
    dismissed = _candidate("Kõrvale", days_ago=7, status=CandidateStatus.DISMISSED)
    for row, waited in ((added, 4), (attached, 2), (dismissed, 6)):
        TopicCandidate.objects.filter(pk=row.pk).update(
            decided_at=row.listed_at + timedelta(days=waited)
        )

    summary = readers.draft_candidates(department_head, status="all")["summary"]

    assert summary["total"] == 5
    assert summary["by_status"] == {"waiting": 2, "added": 1, "attached": 1, "dismissed": 1}
    assert summary["taken_up"] == 2 and summary["set_aside"] == 1
    assert summary["by_strength_model_opinion"]["STRONG"] == 2
    assert summary["by_strength_model_opinion"]["UNJUDGED"] == 3
    assert summary["median_days_waiting_now"] == 15
    assert summary["median_days_to_decision"] == 4


def test_an_empty_list_says_zero_and_no_median(department_head):
    summary = readers.draft_candidates(department_head)["summary"]

    assert summary["total"] == 0
    assert summary["median_days_waiting_now"] is None


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"status": "bogus"}, "status must be one of"),
        ({"strength": "HUGE"}, "strength must be one of"),
        ({"source": "EU"}, "source must be RIIGIKOGU or MINISTRY"),
        ({"since": "2026-13-01"}, "since must be an ISO date"),
        ({"since": "2026-12-05", "until": "2026-12-01"}, "until must not be before since"),
        ({"page": 11}, "page must be between 1 and 10"),
    ],
)
def test_bad_arguments_are_refused_by_name(department_head, kwargs, message):
    with pytest.raises(InvalidArgument, match=message):
        readers.draft_candidates(department_head, **kwargs)


# -- the related Teema: the page's own rule -------------------------------------------------


def test_a_related_teema_is_named_only_when_it_is_real_and_the_reader_may_open_it(
    department_head,
):
    real = factories.MatterFactory(owner=department_head, title="Päris teema")
    test = factories.MatterFactory(
        owner=department_head, title="Proovi teema", data_class=MatterDataClass.TEST
    )
    _candidate("Päris seos", related_matter=real)
    _candidate("Proovi seos", related_matter=test)
    _candidate("Seosetu")

    rows = {
        row["title"]: row["related_matter"]
        for row in readers.draft_candidates(department_head)["candidates"]
    }

    assert rows["Päris seos"]["reference"] == real.display_reference
    assert rows["Päris seos"]["url"].startswith("https://juristid.example.test/teemad/")
    assert rows["Proovi seos"] is None and rows["Seosetu"] is None


def test_a_deleted_teema_is_not_named(department_head):
    gone = factories.MatterFactory(owner=department_head, title="Kustutatud")
    _candidate("Seos kustutatuga", related_matter=gone)
    type(gone).objects.filter(pk=gone.pk).update(deleted_at=timezone.now())

    [row] = readers.draft_candidates(department_head)["candidates"]

    assert row["related_matter"] is None


# -- one candidate ---------------------------------------------------------------------------


def test_one_candidate_with_its_documents_decision_and_resulting_teema(department_head):
    teema = factories.MatterFactory(owner=department_head, title="Tekkinud teema")
    row = _candidate(
        "Otsustatud eelnõu",
        status=CandidateStatus.ADDED,
        matter=teema,
        strength=Strength.STRONG,
        reason="Mõjutab ettevõtjaid.",
        reopened_at=timezone.now(),
    )
    TopicCandidate.objects.filter(pk=row.pk).update(
        decided_by=department_head, decided_at=timezone.now()
    )
    _item(
        row,
        "d1",
        title="Eelnõu tekst",
        occurred_on=dt.date(2026, 11, 3),
        url="https://adr.example.test/doc/1",
        detail="1-2/26-9, Majandusministeerium",
    )
    _item(row, "d2", title="Hilisem kiri", occurred_on=dt.date(2026, 11, 9), url="http://x.test/a")

    answer = readers.draft_candidate(department_head, str(row.pk))

    assert answer["status"] == "ADDED"
    assert answer["resulting_matter"]["reference"] == teema.display_reference
    assert answer["decision"]["decided_by"] == department_head.display_name
    assert answer["decision"]["status_label"] == "Lisatud teemaks"
    assert answer["reopened_after_riigikogu"] is True
    assert answer["model_assessment"]["is_model_opinion"] is True
    docs = answer["documents"]
    assert [d["date"]["date"] for d in docs] == ["2026-11-03", "2026-11-09"]
    assert docs[0]["register_url"] == "https://adr.example.test/doc/1"
    assert docs[1]["register_url"] is None  # only https register addresses are passed on
    assert "no deadline of its own" in answer["deadline_note"]
    assert answer["riigikogu_invitations"] == []


def test_a_waiting_candidate_has_no_decision(department_head):
    row = _candidate()

    answer = readers.draft_candidate(department_head, str(row.pk))

    assert answer["decision"] is None and answer["resulting_matter"] is None
    assert answer["reopened_after_riigikogu"] is False


def test_a_committee_opinion_date_is_returned_only_when_an_invitation_exists(department_head):
    from app.riigikogu.enums import DeadlineKind, ExtractionStatus
    from app.riigikogu.models import ExternalDeadline, Invitation, ParliamentDocument

    row = _candidate("Kutsega eelnõu")
    document = ParliamentDocument.objects.create(
        uuid=uuid.uuid4(),
        title="Kiri kojale",
        first_seen_at=timezone.now(),
        last_seen_at=timezone.now(),
        letter_date=dt.date(2026, 12, 1),
    )
    Invitation.objects.create(
        document=document,
        candidate=row,
        committee="Majanduskomisjon",
        hearing_on=dt.date(2026, 12, 15),
    )
    ExternalDeadline.objects.create(
        kind=DeadlineKind.OPINION_REQUEST,
        document=document,
        due_on=dt.date(2026, 12, 10),
        extraction=ExtractionStatus.CHECK,
    )

    [invitation] = readers.draft_candidate(department_head, str(row.pk))["riigikogu_invitations"]

    assert invitation["committee"] == "Majanduskomisjon"
    assert invitation["hearing_on"]["date"] == "2026-12-15"
    assert invitation["letter_date"]["date"] == "2026-12-01"
    assert invitation["opinion_deadline"] == {
        "kind": "committee_opinion_request",
        "is_external_fact": True,
        "date": "2026-12-10",
        "time": None,
        "verified": False,
    }


def test_an_invitation_without_a_date_has_no_deadline(department_head):
    from app.riigikogu.models import Invitation, ParliamentDocument

    row = _candidate("Kutse ilma tähtajata")
    document = ParliamentDocument.objects.create(
        uuid=uuid.uuid4(), title="Kiri", first_seen_at=timezone.now(), last_seen_at=timezone.now()
    )
    Invitation.objects.create(document=document, candidate=row)

    [invitation] = readers.draft_candidate(department_head, str(row.pk))["riigikogu_invitations"]

    assert invitation["opinion_deadline"] is None


def test_an_unknown_or_malformed_id_is_not_found_or_refused(department_head):
    with pytest.raises(NotFound):
        readers.draft_candidate(department_head, str(uuid.uuid4()))
    with pytest.raises(InvalidArgument, match="candidate must be a candidate id"):
        readers.draft_candidate(department_head, "2026_225")


def test_no_operational_data_leaks_through_either_tool(department_head):
    from app.register_watch.models import SweepRun

    SweepRun.objects.create(
        started_at=timezone.now(),
        ai_model="model-x-secret",
        ai_input_tokens=123456,
        errors=[{"allikas": "ADR", "viga": "intra.example.test timed out"}],
    )
    row = _candidate(ai_attempts=2)
    _item(row, "x")

    blob = json.dumps(
        [
            readers.draft_candidates(department_head),
            readers.draft_candidate(department_head, str(row.pk)),
        ]
    )

    for secret in (
        "model-x-secret",
        "123456",
        "intra.example.test",
        "ai_attempts",
        "ai_input_tokens",
    ):
        assert secret not in blob
