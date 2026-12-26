"""What a deleted opinion no longer does, and what saving an opinion's data keeps right."""

from __future__ import annotations

import datetime as dt

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.core.errors import DomainError
from app.documents.enums import DocumentRole
from app.documents.services import add_evidence_version, create_document
from app.submissions.enums import SubmissionStatus
from app.submissions.models import SubmissionSentFile
from app.submissions.opinions import opinion_rail
from app.submissions.services import (
    correct_sent_opinion,
    create_submission,
    set_recipients,
    set_submission_tags,
    set_submission_website_overviews,
    void_mistaken_registration,
)
from app.submissions.workspace import recipient_options
from tests import factories
from tests.follow_ups import PDF, register_sent

pytestmark = pytest.mark.django_db


@pytest.fixture
def ministry(db):
    return factories.OrganisationFactory(name="Näidisministeerium")


@pytest.fixture
def sent(normal_matter, specialist, ministry):
    return register_sent(
        normal_matter, specialist, [ministry], timezone.localdate() - dt.timedelta(days=3)
    )


def _further_file(submission, actor):
    document = create_document(
        matter=submission.matter,
        title="Lisa",
        role=DocumentRole.KODA_SUBMISSION_FINAL,
        created_by=actor,
    )
    version = add_evidence_version(
        document=document,
        content=PDF + b"lisa",
        original_filename="lisa.pdf",
        mime_type="application/pdf",
        uploaded_by=actor,
    )
    SubmissionSentFile.objects.create(submission=submission, version=version, position=1)
    return document


def _messages(response):
    return [str(message) for message in get_messages(response.wsgi_request)]


def test_a_further_file_of_a_deleted_opinion_is_not_listed_as_an_opinion(sent, specialist):
    _further_file(sent, specialist)
    void_mistaken_registration(submission=sent, actor=specialist)

    assert opinion_rail(sent.matter, viewer=specialist) == []


def test_a_deleted_opinions_addressee_is_not_offered_as_a_filter(sent, specialist, ministry):
    assert ministry in recipient_options(specialist)
    void_mistaken_registration(submission=sent, actor=specialist)
    assert ministry not in recipient_options(specialist)


def test_a_deleted_opinion_is_not_corrected(sent, specialist, client):
    void_mistaken_registration(submission=sent, actor=specialist)
    client.force_login(specialist)

    with pytest.raises(DomainError, match="Ainult saadetud arvamuse"):
        correct_sent_opinion(
            submission=sent,
            sent_at=sent.sent_at,
            sent_at_precision=sent.sent_at_precision,
            summary="Teine sisu",
            kind=sent.kind,
            actor=specialist,
        )
    with pytest.raises(DomainError, match="Ainult saadetud arvamuse"):
        set_submission_tags(submission=sent, tags=[factories.TagFactory()], actor=specialist)
    assert client.get(reverse("submissions:metadata", args=[sent.pk])).status_code == 404
    sent.refresh_from_db()
    assert sent.summary == ""
    assert sent.status == SubmissionStatus.REGISTERED_IN_ERROR


def test_taking_every_recipient_away_is_recorded(normal_matter, specialist, ministry):
    draft = create_submission(
        matter=normal_matter, title="Arvamus", actor=specialist, recipients=[ministry]
    )
    events = ChangeEvent.objects.filter(
        event_type=ChangeEventType.SUBMISSION_RECIPIENTS_CHANGED, object_id=draft.pk
    )
    before = events.count()

    set_recipients(submission=draft, addressees=[], actor=specialist)

    assert events.count() == before + 1
    assert events.latest("occurred_at").payload["addressees"] == []


@pytest.mark.parametrize(
    ("save", "table"),
    [
        (
            lambda submission: set_submission_tags(submission=submission, tags=[]),
            "submissions_submissiontagassignment",
        ),
        (
            lambda submission: set_submission_website_overviews(
                submission=submission, overviews=[]
            ),
            "submissions_submissionwebsiteoverviewlink",
        ),
    ],
)
def test_the_opinion_is_locked_before_its_links_are_read(sent, save, table):
    with CaptureQueriesContext(
        connection,
    ) as queries:
        save(sent)
    statements = [query["sql"] for query in queries]
    locked = next(
        at
        for at, sql in enumerate(statements)
        if 'FROM "submissions_submission"' in sql and "FOR NO KEY UPDATE" in sql
    )
    assert locked < next(at for at, sql in enumerate(statements) if f'"{table}"' in sql)


def test_a_channel_that_does_not_fit_is_said_and_nothing_is_sent(
    normal_matter, specialist, ministry, client
):
    draft = create_submission(
        matter=normal_matter, title="Arvamus", actor=specialist, recipients=[ministry]
    )
    client.force_login(specialist)

    response = client.post(
        reverse("submissions:mark_sent", args=[draft.pk]),
        {"recipients": [str(ministry.pk)], "channel": "x" * 201},
    )

    (said,) = _messages(response)
    assert said.startswith("Kanal: ")
    draft.refresh_from_db()
    assert draft.status == SubmissionStatus.DRAFT


def test_a_day_that_is_refused_says_why(normal_matter, specialist, ministry, client):
    document = create_document(
        matter=normal_matter,
        title="Arvamus",
        role=DocumentRole.KODA_SUBMISSION_FINAL,
        created_by=specialist,
    )
    add_evidence_version(
        document=document,
        content=PDF,
        original_filename="arvamus.pdf",
        mime_type="application/pdf",
        uploaded_by=specialist,
    )
    client.force_login(specialist)
    tomorrow = timezone.localdate() + dt.timedelta(days=1)

    response = client.post(
        reverse("submissions:register_sent", args=[normal_matter.pk]),
        {
            "saadetud-document": str(document.pk),
            "saadetud-title": "Arvamus",
            "saadetud-kind": "FORMAL_OPINION",
            "saadetud-recipients": [str(ministry.pk)],
            "saadetud-sent_on": f"{tomorrow:%d.%m.%Y}",
        },
    )

    (said,) = _messages(response)
    assert "täida" not in said
    assert "Saadetud: " in said


def test_a_recipient_set_that_did_not_change_is_not_recorded(normal_matter, specialist, ministry):
    empty = create_submission(matter=normal_matter, title="Arvamus", actor=specialist)
    named = create_submission(
        matter=normal_matter, title="Teine", actor=specialist, recipients=[ministry]
    )

    set_recipients(submission=empty, addressees=[], actor=specialist)
    set_recipients(submission=named, addressees=[ministry], actor=specialist)

    assert not ChangeEvent.objects.filter(
        event_type=ChangeEventType.SUBMISSION_RECIPIENTS_CHANGED
    ).exists()
