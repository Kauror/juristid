"""The rail's «Arvamuse tähtajad» says what is still ahead, not what was sent.

Owner, 28.12.2026: «this does not have to say anything about sent stuff only
future» (docs/adr/0135, amendment of that day). The history itself is protected
in ``tests/test_response_deadline_history.py``; this file is about the card.
"""

from __future__ import annotations

import datetime as dt
from html.parser import HTMLParser

import pytest
from django.urls import reverse
from django.utils import timezone

from app.core.dates import format_estonian_date
from app.documents.enums import DocumentRole
from app.matters.closure_services import close_matter
from app.matters.closure_work import live_work_at_closure
from app.matters.enums import ResponseDeadlineChange, ResponseDeadlineOutcome
from app.matters.models import MatterResponseDeadline
from app.matters.response_deadlines import (
    change_response_deadline,
    deadline_revision,
    ended_deadlines,
    resolve_response_deadline,
)
from app.submissions.enums import SubmissionStatus
from app.submissions.services import sent_opinion_revision, withdraw_submission
from app.workflow.enums import Disposition
from tests import factories

pytestmark = pytest.mark.django_db

CARD = "arvamuse-tahtajad"
HEADING = "Arvamuse tähtajad"


def _day(n: int) -> dt.date:
    return timezone.localdate() + dt.timedelta(days=n)


class _Element(HTMLParser):
    """The attributes and the text of the one element with the given id."""

    def __init__(self, wanted: str) -> None:
        super().__init__()
        self.wanted, self.depth, self.words = wanted, 0, []
        self.found: list[dict[str, str | None]] = []

    def handle_starttag(self, tag, attrs):
        if self.depth:
            self.depth += tag == "div"
        elif dict(attrs).get("id") == self.wanted:
            self.found.append(dict(attrs))
            self.depth = 1

    def handle_endtag(self, tag):
        if self.depth and tag == "div":
            self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.words.append(data)


def _card(body: str, wanted: str = CARD) -> tuple[dict[str, str | None], str]:
    """The card's place on the page, which is always there, and what it says."""
    parser = _Element(wanted)
    parser.feed(body)
    (attributes,) = parser.found
    return attributes, " ".join(" ".join(parser.words).split())


def _page_card(client, matter) -> str:
    page = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
    attributes, words = _card(page.content.decode())
    # Nothing to say is nothing to see: no empty card, no heading.
    assert ("hidden" in attributes) is (words == "")
    return words


def _opinion_card(client, matter) -> str:
    """`Koja arvamus`, the card just above."""
    page = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
    return _card(page.content.decode(), "koja-arvamus")[1]


def _requested(owner, deadline):
    matter = factories.MatterFactory(owner=owner)
    change_response_deadline(matter=matter, deadline=deadline, actor=owner)
    matter.refresh_from_db()
    return matter


@pytest.fixture
def send(capture_evidence, organisation):
    def _send(matter, *, on, title="Koja arvamus"):
        version = capture_evidence(
            matter, b"%PDF-1.4 synthetic opinion", f"{title}.pdf", "application/pdf"
        )
        submission = factories.SubmissionFactory(
            matter=matter,
            title=title,
            status=SubmissionStatus.SENT,
            sent_at=timezone.make_aware(dt.datetime.combine(on, dt.time(12))),
            final_version=version,
        )
        submission.recipients.set([organisation])
        return submission

    return _send


def _answer(matter, actor, submission):
    resolve_response_deadline(
        matter=matter,
        outcome=ResponseDeadlineOutcome.ANSWERED,
        actor=actor,
        submission=submission,
    )
    matter.refresh_from_db()


@pytest.mark.parametrize("days", [12, 0, -3])
def test_an_open_deadline_after_a_sent_opinion_is_on_the_card(signed_in, specialist, send, days):
    """`Koja arvamus` names the opinion then, so this card alone states the day.
    A passed day nobody answered is still work ahead."""
    matter = _requested(specialist, _day(days))
    send(matter, on=_day(-5))
    day = format_estonian_date(_day(days))

    assert _page_card(signed_in, matter) == f"{HEADING} {day}"
    assert day not in _opinion_card(signed_in, matter)


@pytest.mark.parametrize("days", [12, 0, -3])
def test_a_deadline_koja_arvamus_already_states_is_not_said_twice(signed_in, specialist, days):
    matter = _requested(specialist, _day(days))

    assert _page_card(signed_in, matter) == ""
    assert format_estonian_date(_day(days)) in _opinion_card(signed_in, matter)


def _opinion_file(capture_evidence, matter):
    """An opinion filed on the Teema with no send recorded for it."""
    capture_evidence(
        matter,
        b"%PDF-1.4 synthetic opinion file",
        "arvamus.pdf",
        "application/pdf",
        role=DocumentRole.KODA_SUBMISSION_FINAL,
    )


def test_an_opinion_file_with_no_send_does_not_lose_the_deadline(
    signed_in, specialist, capture_evidence
):
    """`Koja arvamus` lists the file in the deadline's place, though nothing is
    recorded as sent; the open day must then be on this card."""
    matter = _requested(specialist, _day(6))
    _opinion_file(capture_evidence, matter)
    day = format_estonian_date(_day(6))

    assert day not in _opinion_card(signed_in, matter)
    assert _page_card(signed_in, matter) == f"{HEADING} {day}"


def test_a_teema_that_never_had_a_deadline_has_no_card(signed_in, specialist):
    assert _page_card(signed_in, factories.MatterFactory(owner=specialist)) == ""


def test_an_answered_deadline_and_its_opinion_are_not_on_the_card(signed_in, specialist, send):
    matter = _requested(specialist, _day(-12))
    _answer(matter, specialist, send(matter, on=_day(0)))

    assert _page_card(signed_in, matter) == ""
    # Hidden from the card, not from the record.
    (ended,) = ended_deadlines(matter, specialist)
    assert ended.outcome == ResponseDeadlineOutcome.ANSWERED and ended.late_by == 12


def test_the_synchronisations_own_ending_is_not_on_the_card(signed_in, specialist):
    matter = _requested(specialist, _day(-12))
    resolve_response_deadline(
        matter=matter,
        outcome=ResponseDeadlineOutcome.ANSWERED,
        actor=specialist,
        note="Lovable'i järgi saadetud 23.12.2026.",
    )

    assert _page_card(signed_in, matter) == ""


@pytest.mark.parametrize(
    "outcome", [ResponseDeadlineOutcome.NOT_ANSWERING, ResponseDeadlineOutcome.CANCELLED]
)
def test_a_deadline_that_ended_without_an_answer_is_not_on_the_card(signed_in, specialist, outcome):
    matter = _requested(specialist, _day(-1))
    resolve_response_deadline(matter=matter, outcome=outcome, actor=specialist)

    assert _page_card(signed_in, matter) == ""


def test_a_moved_deadline_shows_only_the_day_that_holds(signed_in, specialist, send):
    matter = _requested(specialist, _day(3))
    send(matter, on=_day(-5))
    change_response_deadline(
        matter=matter,
        deadline=_day(30),
        actor=specialist,
        change=ResponseDeadlineChange.MOVED,
        expected_revision=deadline_revision(matter),
    )

    assert _page_card(signed_in, matter) == f"{HEADING} {format_estonian_date(_day(30))}"
    assert MatterResponseDeadline.objects.filter(matter=matter).count() == 1


def test_a_closed_teemas_deadline_is_not_on_the_card(signed_in, specialist, send):
    matter = _requested(specialist, _day(20))
    send(matter, on=_day(-5))
    assert _page_card(signed_in, matter) != ""
    close_matter(
        matter=matter,
        disposition=Disposition.MONITORING_STOPPED,
        actor=specialist,
        follow_ups_confirmed=live_work_at_closure(matter).digest,
    )

    assert _page_card(signed_in, matter) == ""


def test_an_old_deadline_a_sent_opinion_discharged_is_not_on_the_card(
    signed_in, specialist, send, capture_evidence
):
    """From before requests were tracked: the header says «lõpetatud» (§3)."""
    matter = factories.MatterFactory(owner=specialist, response_deadline=_day(5))
    _opinion_file(capture_evidence, matter)
    assert _page_card(signed_in, matter) == f"{HEADING} {format_estonian_date(_day(5))}"

    send(matter, on=_day(0))

    assert _page_card(signed_in, matter) == ""


def _withdrawn_answer(specialist, send):
    matter = _requested(specialist, _day(-10))
    opinion = send(matter, on=_day(-5))
    _answer(matter, specialist, opinion)
    withdraw_submission(submission=opinion, reason="Sünteetiline", actor=specialist)
    return matter


def test_a_withdrawn_answer_stays_on_the_card_until_somebody_looks(signed_in, specialist, send):
    words = _page_card(signed_in, _withdrawn_answer(specialist, send))

    assert words.startswith(f"{HEADING} {format_estonian_date(_day(-10))} · vajab ülevaatamist")
    assert "Seotud arvamus võeti tagasi." in words


# ---------------------------------------------------------------------------
# The card follows a save that redraws only a part of the page
# ---------------------------------------------------------------------------


def _correct_day(client, matter, submission, organisation, day):
    response = client.post(
        reverse(
            "matters:update_sent_opinion",
            kwargs={"pk": matter.pk, "submission_id": submission.pk},
        ),
        {
            "sent_on": f"{day.day}.{day.month}.{day.year}",
            "kind": submission.kind,
            "summary": submission.summary,
            "recipients": [str(organisation.pk)],
            "revision": sent_opinion_revision(submission),
        },
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200, response.content.decode()
    submission.refresh_from_db()
    attributes, words = _card(response.content.decode())
    assert attributes["hx-swap-oob"] == "true"
    assert ("hidden" in attributes) is (words == "")
    return words


def test_a_corrected_opinion_takes_the_card_away_and_brings_it_back(
    signed_in, specialist, organisation, send
):
    """An opinion standing after the withdrawn one leaves nothing to look at, so
    correcting its day moves the card both ways with no reload between."""
    matter = _withdrawn_answer(specialist, send)
    other = send(matter, on=_day(-7), title="Varasem arvamus")
    assert "vajab ülevaatamist" in _page_card(signed_in, matter)

    assert _correct_day(signed_in, matter, other, organisation, _day(-2)) == ""
    assert "vajab ülevaatamist" in _correct_day(signed_in, matter, other, organisation, _day(-7))


@pytest.mark.parametrize("tab", ["dokumendid", "registrid", "ai"])
@pytest.mark.parametrize("sent", [True, False])
def test_a_deadline_ended_from_another_tab_leaves_both_cards_there(
    signed_in, specialist, send, tab, sent
):
    """Those tabs carry the rail and are answered with the header and the two cards."""
    matter = _requested(specialist, _day(6))
    if sent:
        send(matter, on=_day(-5))
    page = reverse("matters:matter_detail", kwargs={"pk": matter.pk})
    # «AI» answers 404 while no helper has anything to show, so its rail is read
    # from the Teema page: one `_header_context` draws all of them.
    before = signed_in.get(page if tab == "ai" else f"{page}{tab}/").content.decode()
    # On the tab as on the Teema: the day stands on exactly one of the two.
    day = format_estonian_date(_day(6))
    assert (day in _card(before)[1]) is sent
    assert (day in _card(before, "koja-arvamus")[1]) is not sent

    response = signed_in.post(
        reverse("matters:response_deadline", kwargs={"pk": matter.pk}),
        {
            "tegevus": "lopeta",
            "revision": deadline_revision(matter),
            "previous_outcome": ResponseDeadlineOutcome.NOT_ANSWERING,
        },
        headers={"HX-Request": "true", "HX-Current-URL": f"http://testserver{page}{tab}/"},
    )

    assert response.status_code == 200
    body = response.content.decode()
    attributes, words = _card(body)
    assert attributes["hx-swap-oob"] == "true" and words == ""
    assert day not in _card(body, "koja-arvamus")[1]
