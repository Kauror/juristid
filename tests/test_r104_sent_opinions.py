"""What counts as a sent opinion — owner decisions J-04 / J-05 of 30.11.2026 (r104).

Each rule on a synthetic world, the count before (the rule as it stood) and
after, all read through the one reader (`reporting.opinions.opinion_facts`):

* **FUNB-01** — «Vastatud» without a document asks how and when: a written
  answer is a sent opinion on the stated day; an oral one is not an opinion.
  A row from before the question keeps the ending day (no reclassification).
* **FUNB-03** — the registered letter that was such an answer is tied to the
  request at registration: one opinion, not two.
* **FUNB-07** — a Postipoiss letter is never joined to a «märkusteta» answer.
* **Audited correction** — «Kustuta» takes a mistaken
  registration out of every count, keeps the event, and records who, when, why.
* **J-04** — each attribution is labelled where it is shown.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.legacy_import import postipoiss
from app.legacy_import.postipoiss_models import PostipoissPairing
from app.matters.enums import ResponseAnswerKind, ResponseDeadlineOutcome
from app.matters.locks import lock_matter_for_write
from app.matters.models import MatterResponseDeadline
from app.matters.response_deadlines import (
    ANSWER_DAY_IN_FUTURE,
    ANSWER_LINK_NOT_OFFERED,
    ANSWER_LINK_TOO_FAR,
    ANSWER_NEEDS_A_KIND,
    deadline_revision,
    ended_deadlines,
    link_answer_to_opinion,
    linkable_answers,
    request_response_deadline,
    resolve_response_deadline,
)
from app.reporting.opinions import (
    POSTIPOISS_LABEL,
    SOURCE_ANSWERED,
    SOURCE_SUBMISSION,
    opinion_facts,
)
from app.submissions.enums import SentAtPrecision, SubmissionKind, SubmissionStatus
from app.submissions.models import Submission
from app.submissions.services import (
    VOID_ONLY_A_RECORDED_SEND,
    attach_final_evidence,
    create_submission,
    mark_submission_sent,
    void_mistaken_registration,
)
from tests import factories
from tests.refusals import refused
from tests.test_postipoiss import PDF as LETTER_PDF
from tests.test_postipoiss import _letter, _package

pytestmark = pytest.mark.django_db


def _day(offset: int) -> dt.date:
    return timezone.localdate() + dt.timedelta(days=offset)


def _facts(user: Any, matter: Any) -> list[Any]:
    return [fact for fact in opinion_facts(user) if fact.matter.matter_id == matter.pk]


def _send(matter: Any, actor: Any, *, on: dt.date, kind: str = SubmissionKind.FORMAL_OPINION):
    submission = create_submission(matter=matter, title="Koja arvamus", actor=actor, kind=kind)
    attach_final_evidence(
        submission=submission,
        content=f"%PDF-1.4 r104 {matter.pk} {on} {kind}".encode(),
        original_filename="arvamus.pdf",
        mime_type="application/pdf",
        actor=actor,
    )
    submission.refresh_from_db()
    return mark_submission_sent(
        submission=submission,
        actor=actor,
        sent_at=timezone.make_aware(dt.datetime.combine(on, dt.time(10, 0))),
        sent_at_precision=SentAtPrecision.DATE,
    )


def _requested(actor: Any, deadline: dt.date) -> Any:
    matter = factories.MatterFactory(owner=actor, reference_year=2026)
    request_response_deadline(matter=matter, deadline=deadline, actor=actor)
    matter.refresh_from_db()
    return matter


def _answered(matter: Any, actor: Any, **detail: Any) -> MatterResponseDeadline:
    return resolve_response_deadline(
        matter=matter,
        outcome=ResponseDeadlineOutcome.ANSWERED,
        actor=actor,
        note="Vastasime ministeeriumile.",
        **detail,
    )


# ---------------------------------------------------------------------------
# FUNB-01 — how and when a note-only answer went
# ---------------------------------------------------------------------------


def test_a_written_answer_is_one_opinion_on_the_day_it_went(specialist):
    """Before (ADR 0214 §2–3 as accepted): +1 on the click day, 9 days late.
    After: +1 on the stated day, on time."""
    matter = _requested(specialist, _day(-7))

    _answered(matter, specialist, answer_kind=ResponseAnswerKind.WRITTEN, answered_on=_day(-9))

    (fact,) = _facts(specialist, matter)
    assert fact.source == SOURCE_ANSWERED
    assert fact.sent_on == _day(-9)
    assert fact.on_time is True


def test_an_oral_answer_ends_the_request_and_is_not_an_opinion(specialist):
    """Before: +1 «arvamus välja». After: 0 — the ending stays in history."""
    matter = _requested(specialist, _day(-2))

    row = _answered(matter, specialist, answer_kind=ResponseAnswerKind.ORAL, answered_on=_day(-3))

    assert _facts(specialist, matter) == []
    assert row.answer_kind == ResponseAnswerKind.ORAL and row.answered_on == _day(-3)
    (shown,) = ended_deadlines(matter, specialist)
    assert shown.outcome_label == "Vastatud suuliselt"
    event = ChangeEvent.objects.get(
        matter=matter, event_type=ChangeEventType.RESPONSE_DEADLINE_ENDED
    )
    assert event.payload["answer_kind"] == ResponseAnswerKind.ORAL
    assert event.payload["answered_on"] == _day(-3).isoformat()


def test_a_row_from_before_the_question_keeps_its_rule(specialist):
    """No reclassification: an ending nobody asked about (an existing row, an
    importer) still counts on its ending day."""
    matter = _requested(specialist, _day(-1))

    row = _answered(matter, specialist)

    assert row.answer_kind == "" and row.answered_on is None
    (fact,) = _facts(specialist, matter)
    assert fact.sent_on == timezone.localdate(row.ended_at)


def test_the_form_refuses_a_note_only_answer_without_its_kind(specialist):
    matter = _requested(specialist, _day(3))

    with refused(ANSWER_NEEDS_A_KIND):
        _answered(matter, specialist, answer_kind="")

    assert not MatterResponseDeadline.objects.filter(matter=matter).exists()


def test_an_answer_cannot_be_dated_in_the_future(specialist):
    matter = _requested(specialist, _day(3))

    with refused(ANSWER_DAY_IN_FUTURE):
        _answered(matter, specialist, answer_kind=ResponseAnswerKind.WRITTEN, answered_on=_day(1))


def test_an_answer_naming_an_opinion_is_not_asked_how(specialist):
    matter = _requested(specialist, _day(3))
    opinion = _send(matter, specialist, on=_day(-1))

    row = resolve_response_deadline(
        matter=matter,
        outcome=ResponseDeadlineOutcome.ANSWERED,
        actor=specialist,
        submission=opinion,
        answer_kind="",
    )

    assert row.answer_kind == "" and row.answered_on is None
    (fact,) = _facts(specialist, matter)
    assert fact.source == SOURCE_SUBMISSION


def test_the_header_asks_how_and_when(signed_in, specialist):
    matter = _requested(specialist, _day(-1))
    url = reverse("matters:response_deadline", kwargs={"pk": matter.pk})
    posted = {
        "tegevus": "lopeta",
        "revision": deadline_revision(matter),
        "previous_outcome": ResponseDeadlineOutcome.ANSWERED,
        "previous_note": "Arutasime ministeeriumiga koosolekul.",
    }

    refused_page = signed_in.post(url, posted, headers={"HX-Request": "true"})
    assert refused_page.status_code == 400
    assert ANSWER_NEEDS_A_KIND in refused_page.content.decode()

    saved = signed_in.post(
        url,
        {
            **posted,
            "previous_answer_kind": ResponseAnswerKind.ORAL,
            "previous_answered_on": f"{_day(-2).day}.{_day(-2).month}.{_day(-2).year}",
        },
        headers={"HX-Request": "true"},
    )
    assert saved.status_code == 200
    row = MatterResponseDeadline.objects.get(matter=matter)
    assert (row.answer_kind, row.answered_on) == (ResponseAnswerKind.ORAL, _day(-2))
    assert _facts(specialist, matter) == []


# ---------------------------------------------------------------------------
# FUNB-03 — the registered letter that was the answer
# ---------------------------------------------------------------------------


def _link(matter: Any, row: Any, submission: Any, actor: Any) -> Any:
    with transaction.atomic():
        locked = lock_matter_for_write(matter.pk)
        return link_answer_to_opinion(
            locked=locked, answer_id=row.pk, submission=submission, actor=actor
        )


def test_an_answer_and_its_letter_are_two_opinions_until_tied(specialist):
    """Before (alternative 1, kept for an untied pair): 2. After tying: 1."""
    matter = _requested(specialist, _day(-5))
    row = _answered(
        matter, specialist, answer_kind=ResponseAnswerKind.WRITTEN, answered_on=_day(-6)
    )
    letter = _send(matter, specialist, on=_day(-4))
    assert len(_facts(specialist, matter)) == 2

    _link(matter, row, letter, specialist)

    (fact,) = _facts(specialist, matter)
    assert fact.source == SOURCE_SUBMISSION
    assert fact.sent_on == _day(-4)
    assert fact.deadline == _day(-5)
    row.refresh_from_db()
    assert row.submission_id == letter.pk
    assert ChangeEvent.objects.filter(
        matter=matter, event_type=ChangeEventType.RESPONSE_DEADLINE_ANSWER_LINKED
    ).exists()


def test_a_letter_far_from_the_answer_is_not_tied(specialist):
    matter = _requested(specialist, _day(-20))
    row = _answered(
        matter, specialist, answer_kind=ResponseAnswerKind.WRITTEN, answered_on=_day(-20)
    )
    letter = _send(matter, specialist, on=_day(-1))

    with refused(ANSWER_LINK_TOO_FAR.format(days=7)):
        _link(matter, row, letter, specialist)

    assert len(_facts(specialist, matter)) == 2


def test_an_oral_answer_is_never_offered_for_a_letter(specialist):
    matter = _requested(specialist, _day(-2))
    row = _answered(matter, specialist, answer_kind=ResponseAnswerKind.ORAL, answered_on=_day(-2))
    letter = _send(matter, specialist, on=_day(-1))

    assert linkable_answers(matter) == []
    with refused(ANSWER_LINK_NOT_OFFERED):
        _link(matter, row, letter, specialist)
    assert len(_facts(specialist, matter)) == 1


def test_registering_the_letter_offers_and_ties_the_answer(signed_in, specialist, organisation):
    from tests.follow_ups import send_koja_arvamus

    matter = _requested(specialist, _day(-3))
    row = _answered(
        matter, specialist, answer_kind=ResponseAnswerKind.WRITTEN, answered_on=_day(-3)
    )
    page = signed_in.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
    assert f'name="vastas_varem" id="id_koja_arvamus_vastas_1" value="{row.pk}"' in (
        page.content.decode()
    )

    send_koja_arvamus(matter, specialist, [organisation], _day(-2), answers_earlier=row.pk)

    (fact,) = _facts(specialist, matter)
    assert fact.source == SOURCE_SUBMISSION and fact.deadline == _day(-3)


# ---------------------------------------------------------------------------
# FUNB-07 — a Postipoiss letter is never merged into a «märkusteta» answer
# ---------------------------------------------------------------------------


def test_a_postipoiss_letter_is_not_joined_to_a_no_objection_answer(tmp_path, specialist):
    """Before: the letter joined the «märkusteta» send → 0 opinions. After: 1."""
    matter = factories.MatterFactory(reference_year=2014, reference_number=85)
    postipoiss.load(_package(tmp_path, [_letter("V2014-0072", reference="2014_85")]), write=True)
    postipoiss.auto_apply(write=True)
    Submission.objects.filter(matter=matter).update(kind=SubmissionKind.NO_OBJECTION_RESPONSE)
    assert _facts(specialist, matter) == []
    other = b"%PDF-1.4\n% r104 opinion letter\n"
    postipoiss.load(
        _package(
            tmp_path / "second",
            [_letter("V2014-0075", reference="2014_85", files=(other,), letter_date="2014-03-12")],
            blobs=(other,),
        ),
        write=True,
    )

    report = postipoiss.auto_apply(write=True)

    assert report.joined_existing == 0 and report.submissions_created == 1
    assert not PostipoissPairing.objects.get(letter__kirja_id="V2014-0075").joined_existing
    (fact,) = _facts(specialist, matter)
    assert fact.sent_on == dt.date(2014, 3, 12)
    # A Postipoiss letter says so where the rows are listed (FUNB-02 remainder).
    assert fact.source_label == POSTIPOISS_LABEL
    assert LETTER_PDF  # the package helper's own bytes stay the first letter's


def test_a_postipoiss_letter_still_joins_an_opinion_within_seven_days(tmp_path, specialist):
    matter = factories.MatterFactory(reference_year=2014, reference_number=85)
    postipoiss.load(_package(tmp_path, [_letter("V2014-0072", reference="2014_85")]), write=True)
    postipoiss.auto_apply(write=True)
    other = b"%PDF-1.4\n% r104 same act\n"
    postipoiss.load(
        _package(
            tmp_path / "second",
            [_letter("V2014-0075", reference="2014_85", files=(other,), letter_date="2014-03-12")],
            blobs=(other,),
        ),
        write=True,
    )

    report = postipoiss.auto_apply(write=True)

    assert report.joined_existing == 1
    assert len(_facts(specialist, matter)) == 1


# ---------------------------------------------------------------------------
# The audited correction of a mistaken registration
# ---------------------------------------------------------------------------


def test_a_mistaken_registration_leaves_every_count_and_stays_in_history(specialist):
    matter = factories.MatterFactory(owner=specialist, reference_year=2026)
    kept = _send(matter, specialist, on=_day(-3))
    mistaken = _send(matter, specialist, on=_day(-2))
    assert len(_facts(specialist, matter)) == 2

    void_mistaken_registration(
        submission=mistaken, actor=specialist, reason="Sama kiri registreeriti kaks korda."
    )

    (fact,) = _facts(specialist, matter)
    assert fact.record_id == f"submission:{kept.pk}"
    mistaken.refresh_from_db()
    assert mistaken.status == SubmissionStatus.REGISTERED_IN_ERROR
    assert mistaken.sent_at is not None and mistaken.final_version_id is not None
    correction = ChangeEvent.objects.get(
        matter=matter, event_type=ChangeEventType.SUBMISSION_REGISTRATION_VOIDED
    )
    assert correction.actor == specialist
    assert correction.payload["reason"] == "Sama kiri registreeriti kaks korda."
    assert correction.payload["previous_status"] == SubmissionStatus.SENT
    # The send itself is never erased.
    assert (
        ChangeEvent.objects.filter(
            matter=matter, event_type=ChangeEventType.SUBMISSION_SENT
        ).count()
        == 2
    )


def test_a_mistaken_registration_is_no_activity_either(specialist):
    """TQ-A-01: the corrected send also leaves the activity readers.

    «Viimane tegevus» (register column and Teema page), Minu asjad «Viimased
    tegevused» and Osakond «Teemades muudatusi» read `work_sources`; a send
    that never went must not read there as «Arvamus saadetud» on its day.
    """
    from app.matters.activity import (
        ActivityBasis,
        activity_for_matter,
        work_activity_between,
    )
    from app.matters.models import Matter
    from app.matters.recent_activity import build_recent_activity

    matter = factories.MatterFactory(owner=specialist, reference_year=2026, received_date=None)
    mistaken = _send(matter, specialist, on=_day(-2))
    fact = activity_for_matter(matter, specialist)
    assert fact is not None and fact.basis == ActivityBasis.SUBMISSION

    void_mistaken_registration(submission=mistaken, actor=specialist, reason="Kirja ei saadetud.")

    fact = activity_for_matter(matter, specialist)
    assert fact is None or fact.basis != ActivityBasis.SUBMISSION
    rows = build_recent_activity(specialist, specialist).rows
    assert not [row for row in rows if row.matter.pk == matter.pk and "Arvamus" in row.label]
    active = work_activity_between(
        Matter.objects.filter(pk=matter.pk), specialist, _day(-3), _day(-1)
    )
    assert not active.exists()


def test_a_withdrawal_is_not_a_correction(specialist):
    """A withdrawn letter went out and stays counted (ADR 0214 §6); only the
    explicit correction removes one."""
    from app.submissions.services import withdraw_submission

    matter = factories.MatterFactory(owner=specialist, reference_year=2026)
    opinion = _send(matter, specialist, on=_day(-3))
    withdraw_submission(submission=opinion, actor=specialist, reason="Asendub uuega.")
    assert len(_facts(specialist, matter)) == 1

    void_mistaken_registration(submission=opinion, actor=specialist, reason="Kirja ei saadetud.")

    assert _facts(specialist, matter) == []


def test_a_correction_needs_a_recorded_send_and_no_reason(specialist):
    """The reason is optional since 2026-12-16: the row's × asks only «Kustuta
    see arvamus?» (docs/adr/0120 amendment)."""
    matter = factories.MatterFactory(owner=specialist, reference_year=2026)
    opinion = _send(matter, specialist, on=_day(-1))

    void_mistaken_registration(submission=opinion, actor=specialist, reason="  ")
    with refused(VOID_ONLY_A_RECORDED_SEND):
        void_mistaken_registration(submission=opinion, actor=specialist, reason="Uuesti.")

    assert (
        ChangeEvent.objects.filter(
            matter=matter, event_type=ChangeEventType.SUBMISSION_REGISTRATION_VOIDED
        ).count()
        == 1
    )


def test_a_deleted_opinion_leaves_the_teema_and_stays_in_the_change_log(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist, reference_year=2026)
    opinion = _send(matter, specialist, on=_day(-1))
    detail = reverse("matters:matter_detail", kwargs={"pk": matter.pk})
    assert reverse("submissions:void_registration", kwargs={"pk": opinion.pk}) in (
        signed_in.get(detail).content.decode()
    )

    signed_in.post(
        reverse("submissions:void_registration", kwargs={"pk": opinion.pk}),
        {"reason": "Kiri jäi saatmata.", "tagasi": "teema"},
    )

    body = signed_in.get(detail).content.decode()
    assert "ekslikult" not in body
    assert "Arvamus kustutatud" not in body
    changes = signed_in.get(reverse("matters:matter_changes", kwargs={"pk": matter.pk}))
    assert "Arvamus kustutatud" in changes.content.decode()
    assert _facts(specialist, matter) == []


# ---------------------------------------------------------------------------
# J-04 — each attribution says which it is
# ---------------------------------------------------------------------------


def test_each_attribution_is_labelled_where_it_is_shown(client, specialist, department_head):
    from app.matters.my_statistics import OWN

    client.force_login(department_head)
    osakond = client.get(reverse("matters:department")).content.decode()
    assert "ARVAMUSI VÄLJA: teema praeguse vastutaja järgi" not in osakond

    client.force_login(specialist)
    minu_asjad = client.get(reverse("matters:my_work")).content.decode()
    assert "Saatja järgi loeb «Minu statistika»" not in minu_asjad

    (sent,) = [figure for figure in OWN if figure.key == "saadetud"]
    assert "Teema hilisem üleandmine seda ei muuda" in sent.help


# ---------------------------------------------------------------------------
# Document import 9.12 — the imported letter attaches to the Lovable send
# ---------------------------------------------------------------------------


def _sync_answered(matter: Any, actor: Any, *, on: dt.date) -> MatterResponseDeadline:
    """A request the nightly synchronisation ended from Lovable's `valja`."""
    from app.legacy_import.lovable_sync import SYNC_ENDING_NOTE, is_sync_ending

    row = _answered(matter, actor)
    MatterResponseDeadline.objects.filter(pk=row.pk).update(
        ended_by=None,
        answered_on=on,
        note=f"{SYNC_ENDING_NOTE} saadetud {on:%d.%m.%Y}. Arvamuse dokument pole veel saadaval.",
    )
    row.refresh_from_db()
    assert is_sync_ending(ended_by_id=row.ended_by_id, note=row.note, submission_id=None)
    return row


def _reference(matter: Any) -> str:
    return f"{matter.reference_year}_{matter.reference_number}"


def test_the_sync_ending_is_offered_for_the_letter(specialist):
    matter = _requested(specialist, _day(-3))
    row = _sync_answered(matter, specialist, on=_day(-2))

    assert linkable_answers(matter) == [row]


def test_an_imported_letter_attaches_to_the_lovable_send(tmp_path, specialist):
    """Before: the sync's «Vastatud» and the letter stood side by side, the
    Teema showing a send with no document. After: the letter names that ending."""
    from app.legacy_import.lovable_sync import is_sync_ending

    matter = _requested(specialist, _day(-3))
    row = _sync_answered(matter, specialist, on=_day(-2))
    postipoiss.load(
        _package(
            tmp_path,
            [
                _letter(
                    "V2026-0900", reference=_reference(matter), letter_date=str(_day(-1)), year=2026
                )
            ],
            blobs=(LETTER_PDF,),
        ),
        write=True,
    )

    report = postipoiss.auto_apply(write=True)

    assert report.submissions_created == 1 and report.answers_linked == 1
    row.refresh_from_db()
    assert row.submission == Submission.objects.get(matter=matter)
    assert not is_sync_ending(
        ended_by_id=row.ended_by_id, note=row.note, submission_id=row.submission_id
    )
    (fact,) = _facts(specialist, matter)
    assert fact.source == SOURCE_SUBMISSION and fact.deadline == _day(-3)


def test_an_imported_letter_schedules_no_follow_up(tmp_path, specialist):
    from app.workflow.models import OpinionFollowUp

    matter = _requested(specialist, _day(-3))
    _sync_answered(matter, specialist, on=_day(-2))
    postipoiss.load(
        _package(
            tmp_path,
            [
                _letter(
                    "V2026-0901", reference=_reference(matter), letter_date=str(_day(-1)), year=2026
                )
            ],
            blobs=(LETTER_PDF,),
        ),
        write=True,
    )

    postipoiss.auto_apply(write=True)

    assert not OpinionFollowUp.objects.filter(submission__matter=matter).exists()


def test_a_letter_far_from_the_lovable_send_is_not_attached(tmp_path, specialist):
    matter = _requested(specialist, _day(-30))
    row = _sync_answered(matter, specialist, on=_day(-30))
    postipoiss.load(
        _package(
            tmp_path,
            [
                _letter(
                    "V2026-0902", reference=_reference(matter), letter_date=str(_day(-1)), year=2026
                )
            ],
            blobs=(LETTER_PDF,),
        ),
        write=True,
    )

    report = postipoiss.auto_apply(write=True)

    assert report.submissions_created == 1 and report.answers_linked == 0
    row.refresh_from_db()
    assert row.submission_id is None


def test_an_opinion_imported_before_attaches_to_the_lovable_send(tmp_path, specialist):
    """Owner, 9.12: the earlier import's letters are tied to the Lovable send too."""
    matter = _requested(specialist, _day(-3))
    postipoiss.load(
        _package(
            tmp_path,
            [
                _letter(
                    "V2026-0903",
                    reference=_reference(matter),
                    letter_date=str(_day(-1)),
                    year=2026,
                )
            ],
            blobs=(LETTER_PDF,),
        ),
        write=True,
    )
    postipoiss.auto_apply(write=True)  # before the sync ended the request
    row = _sync_answered(matter, specialist, on=_day(-2))

    assert postipoiss.attach_earlier(write=False).attached == 1
    row.refresh_from_db()
    assert row.submission_id is None  # the rehearsal rolled back

    assert postipoiss.attach_earlier(write=True).attached == 1
    row.refresh_from_db()
    assert row.submission == Submission.objects.get(matter=matter)
    assert postipoiss.attach_earlier(write=True).attached == 0  # nothing twice


def test_two_earlier_opinions_near_the_send_are_left_for_a_person(specialist):
    matter = _requested(specialist, _day(-4))
    _send(matter, specialist, on=_day(-3))
    _send(matter, specialist, on=_day(-1))
    row = _sync_answered(matter, specialist, on=_day(-2))

    report = postipoiss.attach_earlier(write=True)

    assert report.attached == 0 and len(report.left) == 1
    row.refresh_from_db()
    assert row.submission_id is None


def test_the_answer_window_drives_both_the_choice_and_its_explanation(specialist, monkeypatch):
    """A-22: the report said «7 päeva» whatever `ANSWER_LINK_DAYS` was."""
    matter = _requested(specialist, _day(-4))
    _send(matter, specialist, on=_day(-3))
    _send(matter, specialist, on=_day(-1))
    row = _sync_answered(matter, specialist, on=_day(-2))

    monkeypatch.setattr("app.matters.response_deadlines.ANSWER_LINK_DAYS", 0)
    narrow = postipoiss.attach_earlier(write=False)
    assert (narrow.attached, narrow.left) == (0, [])  # neither send is the same day

    monkeypatch.setattr("app.matters.response_deadlines.ANSWER_LINK_DAYS", 2)
    wide = postipoiss.attach_earlier(write=False)
    assert wide.attached == 0
    assert len(wide.left) == 1
    assert wide.left[0].endswith(": 2 arvamust 2 päeva sees")
    row.refresh_from_db()
    assert row.submission_id is None


def test_the_rail_drops_document_not_available_once_a_file_exists(specialist):
    """KO 17.12 (2026_270): «Arvamuse tähtajad» said «Arvamuse dokument pole veel
    saadaval» beside `Koja arvamus` showing that very file. The stored note keeps
    the sync's words; what the rail shows follows the file."""
    matter = _requested(specialist, _day(-3))
    row = _sync_answered(matter, specialist, on=_day(-2))

    (before,) = ended_deadlines(matter, specialist)
    assert "pole veel saadaval" in before.note

    _send(matter, specialist, on=_day(-2))

    (after,) = ended_deadlines(matter, specialist)
    assert "pole veel saadaval" not in after.note
    assert after.note.startswith("Lovable") and after.note.endswith(".")
    row.refresh_from_db()
    assert "pole veel saadaval" in row.note
