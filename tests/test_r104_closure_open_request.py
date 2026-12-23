# ruff: noqa: F811 - the fixtures imported from the contract suite are used as arguments
"""r104 J-14 (1): closing a Teema names its open opinion request (audit FUNA-04).

Owner decision J-14 of 30.11.2026 (alternative b), docs/adr/0152 amendment. What is pinned:

* a Teema whose only outstanding item is an undischarged «Arvamuse tähtaeg» is not closed
  unseen: the closure is refused with «avatud arvamuse küsimine (tähtaeg pp.kk)» and a
  digest; confirmed, it closes, and the request is **held, never answered** — after closing
  it is still on the Matter, and «Ava uuesti» still ends it as «lõppes teema sulgemisega»
  unless carried (docs/adr/0131 §12);
* the warning keeps listing what it listed before, word for word, with the request after it;
* a request the opinion already discharged, or no request at all, asks nothing new;
* a digest drawn before the request existed is refused as changed work;
* the Teema page's stage editor shows it and closes on the drawn digest;
* **Lovable's closure path is untouched**: on a synchronised Teema the request is neither
  counted for a person's closure under a hold nor holds a closure from Lovable, and the
  hold's digest is what it was (tests run in the contract suite's sync harness).
"""

from __future__ import annotations

import datetime as dt
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from app.core.dates import short_day_month

# `lovable_sync` in the module marks it as one that drives sync runs, so the suite's
# backup-proof stand-in applies (`tests/conftest.py`, `lovable_backup_proof_accepted`).
from app.legacy_import import lovable_sync  # noqa: F401
from app.matters.closure_services import change_stage, reopen_matter_into_stage
from app.matters.closure_work import (
    CHECKS_ONLY_LABEL,
    LIVE_WORK_CHANGED,
    LIVE_WORK_LABEL,
    REQUEST_ONLY_LABEL,
    juristid_only_work,
    live_work_at_closure,
)
from app.matters.matter_create_services import create_matter
from app.matters.matter_edit_services import matter_field_revision
from app.matters.models import Matter
from app.matters.response_deadlines import request_response_deadline
from app.workflow.enums import ActionStatus, Disposition
from app.workflow.follow_ups import FOLLOW_UP_CLOSURE_WARNING, FollowUpClosureUnconfirmed
from app.workflow.models import NextAction, StageVocabulary
from app.workflow.services import set_next_action
from tests.lovable_contract.fixtures import pilot_on, world  # noqa: F401 - fixtures

pytestmark = pytest.mark.django_db


def stage(key: str) -> StageVocabulary:
    return StageVocabulary.objects.get(key=key)


def requested(owner, *, days: int = 5) -> Matter:
    matter = create_matter(
        title="Arvamust ootav eelnõu", actor=owner, owner=owner, stage=stage("consultation")
    )
    request_response_deadline(
        matter=matter, deadline=timezone.localdate() + timedelta(days=days), actor=owner
    )
    matter.refresh_from_db()
    return matter


def refusal_of(matter: Matter, actor, confirmed: bool | str = False) -> FollowUpClosureUnconfirmed:
    with pytest.raises(FollowUpClosureUnconfirmed) as caught:
        change_stage(
            matter=matter,
            stage=stage("monitoring_stopped"),
            actor=actor,
            follow_ups_confirmed=confirmed,
        )
    return caught.value


def test_an_open_request_alone_stops_the_closure_and_is_named(specialist):
    matter = requested(specialist)
    day = short_day_month(matter.response_deadline)

    refusal = refusal_of(matter, specialist)

    assert str(refusal) == f"Vastamata jääb avatud arvamuse küsimine (tähtaeg {day})."
    assert refusal.label == REQUEST_ONLY_LABEL
    assert refusal.digest == live_work_at_closure(matter).digest
    matter.refresh_from_db()
    assert matter.is_open


def test_confirmed_it_closes_and_the_request_is_held_not_answered(specialist):
    matter = requested(specialist)
    deadline = matter.response_deadline

    change_stage(
        matter=matter,
        stage=stage("monitoring_stopped"),
        actor=specialist,
        follow_ups_confirmed=live_work_at_closure(matter).digest,
    )

    matter.refresh_from_db()
    assert not matter.is_open
    # Held with the file, never classified as answered or submitted.
    assert matter.response_deadline == deadline
    assert matter.response_requested_at is not None
    # «Ava uuesti» without carrying it ends it as before (ADR 0131 §12).
    reopen_matter_into_stage(matter=matter, stage=stage("consultation"), actor=specialist)
    matter.refresh_from_db()
    assert matter.is_open and matter.response_deadline is None


def test_the_existing_warning_is_kept_and_the_request_follows_it(specialist):
    matter = requested(specialist)
    set_next_action(matter=matter, text="Praegune", actor=specialist)
    day = short_day_month(matter.response_deadline)

    refusal = refusal_of(matter, specialist)

    assert str(refusal) == (
        "Teema sulgemisel lõpetatakse ka pooleli töö: praegune tegevus. Kui midagi neist "
        "tuleb jätkata, vii see enne sulgemist teisele, seotud teemale. "
        f"Vastamata jääb avatud arvamuse küsimine (tähtaeg {day})."
    )
    assert refusal.label == LIVE_WORK_LABEL


def test_a_check_with_a_request_keeps_adr_0146_words_and_box(specialist):
    from app.organisations.models import Organisation
    from tests.follow_ups import day as follow_up_day
    from tests.follow_ups import send_koja_arvamus

    matter = create_matter(
        title="Kontrollitav", actor=specialist, owner=specialist, stage=stage("awaiting_entry")
    )
    ministry = Organisation.objects.create(name="Näidisministeerium")
    send_koja_arvamus(matter, specialist, [ministry], follow_up_day(-1))
    # A new request after the opinion went out: not answered by the earlier send.
    request_response_deadline(
        matter=matter, deadline=timezone.localdate() + timedelta(days=9), actor=specialist
    )
    matter.refresh_from_db()

    refusal = refusal_of(matter, specialist)

    assert str(refusal).startswith(FOLLOW_UP_CLOSURE_WARNING + " Vastamata jääb avatud")
    assert refusal.label == CHECKS_ONLY_LABEL


def test_a_discharged_or_absent_request_asks_nothing(specialist):
    """A pre-tracking deadline a sent opinion discharged is not open work."""
    from tests import factories

    plain = create_matter(
        title="Ilma küsimiseta", actor=specialist, owner=specialist, stage=stage("consultation")
    )
    assert live_work_at_closure(plain).is_empty

    legacy = factories.MatterFactory(
        owner=specialist,
        stage=stage("consultation"),
        response_deadline=timezone.localdate() + timedelta(days=3),
    )
    from tests.test_opinion_archive_surfaces import sent_submission

    sent_submission(legacy, sent=timezone.localdate() - timedelta(days=1))
    assert live_work_at_closure(legacy).request_deadline is None

    change_stage(matter=legacy, stage=stage("monitoring_stopped"), actor=specialist)
    legacy.refresh_from_db()
    assert not legacy.is_open


def test_a_digest_drawn_before_the_request_is_refused_as_changed(specialist):
    matter = create_matter(
        title="Hiljem küsitud", actor=specialist, owner=specialist, stage=stage("consultation")
    )
    set_next_action(matter=matter, text="Praegune", actor=specialist)
    drawn = live_work_at_closure(matter).digest
    request_response_deadline(
        matter=matter, deadline=timezone.localdate() + timedelta(days=4), actor=specialist
    )
    matter.refresh_from_db()

    refusal = refusal_of(matter, specialist, confirmed=drawn)

    assert str(refusal).startswith(LIVE_WORK_CHANGED)
    assert "avatud arvamuse küsimine" in str(refusal)
    matter.refresh_from_db()
    assert matter.is_open


def test_the_header_stage_editor_shows_it_and_closes_on_the_drawn_digest(signed_in, specialist):
    matter = requested(specialist)
    url = reverse("matters:update_field", kwargs={"pk": matter.pk, "field": "stage"})
    payload = {
        "stage": str(stage("monitoring_stopped").pk),
        "revision": matter_field_revision(matter, "stage"),
    }

    response = signed_in.post(url, payload, HTTP_HX_REQUEST="true")

    assert response.status_code == 400
    body = response.content.decode()
    assert "avatud arvamuse küsimine" in body
    assert f">{REQUEST_ONLY_LABEL}</button>" in body
    payload["confirm_follow_up_closure"] = response["X-Closure-Digest"]
    response = signed_in.post(url, payload, HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    matter.refresh_from_db()
    assert not matter.is_open and matter.response_deadline is not None


# ---------------------------------------------------------------------------
# Lovable's closure path is untouched (TL-02): the contract suite's sync harness
# ---------------------------------------------------------------------------


def _harness():
    from tests.lovable_contract.world import AVA, decisions, ref

    return AVA, decisions, ref


def test_lovables_closure_with_an_open_request_closes_as_before(world):
    """Lovable closes a synchronised Teema whose request it also states: no hold, the
    night closes it with Lovable's reason, and the request is not part of anything."""
    from app.legacy_import.lovable_sync_models import SyncOutcome

    _ava, decisions, ref = _harness()
    world.lovable.edit(ref(1), arvamuse_tahtaeg="2099-11-18")
    world.run()
    matter = world.matter(ref(1))
    assert matter.response_deadline == dt.date(2099, 11, 18)
    assert live_work_at_closure(matter).request_deadline is None
    assert juristid_only_work(matter).is_empty

    world.lovable.edit(ref(1), hetkeseis="jõustunud", jargmiseks="", tegevuse_tahtaeg=None)
    run = world.run()

    one = world.matter(ref(1))
    assert (one.is_open, one.disposition) == (False, Disposition.COMPLETED)
    assert decisions(run, ref(1))["stage"].outcome == SyncOutcome.APPLIED
    assert run.counts["held_local_work"] == 0


def test_a_hold_and_its_lawyer_closure_count_what_they_counted_before(world):
    """With Juristid-only work holding Lovable's closure, the request changes neither the
    hold's counts and digest nor the lawyer's own closure of the held Teema."""
    from app.legacy_import.lovable_closure_hold import release_preview
    from app.legacy_import.lovable_sync import HOLD_WORK
    from app.legacy_import.lovable_sync_models import LovableSyncDecision
    from app.matters.closure_services import close_matter
    from app.matters.closure_work import LOCAL_WORK_AT_CLOSURE
    from app.matters.website_overview_services import plan_website_overview

    ava, _decisions, ref = _harness()
    world.lovable.edit(ref(1), arvamuse_tahtaeg="2099-11-18")
    world.run()
    matter = world.matter(ref(1))
    overview = plan_website_overview(matter=matter, actor=world.person(ava))
    world.lovable.edit(ref(1), hetkeseis="jõustunud")
    world.run()
    matter = world.matter(ref(1))
    assert matter.is_open

    held = juristid_only_work(matter)
    assert held.request_deadline is None
    assert (held.overviews, held.overview_ids) == (1, (str(overview.pk),))
    hold = LovableSyncDecision.objects.filter(reason=LOCAL_WORK_AT_CLOSURE, field="stage").latest(
        "pk"
    )
    assert hold.current[HOLD_WORK] == {
        "planned": 0,
        "checks": 0,
        "overviews": 1,
        "waits": 0,
        "digest": held.digest,
    }
    preview = release_preview(matter)
    assert preview is not None and preview.digest == held.digest

    whole = live_work_at_closure(matter)
    assert whole.request_deadline is None
    close_matter(
        matter=matter,
        disposition=Disposition.MONITORING_STOPPED,
        actor=world.person(ava),
        follow_ups_confirmed=whole.digest,
    )
    matter.refresh_from_db()
    assert not matter.is_open
    assert matter.response_deadline == dt.date(2099, 11, 18)
    assert not NextAction.objects.filter(matter=matter, status=ActionStatus.OPEN).exists()
