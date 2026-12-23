"""No live write route behind no button (owner decision D9, 2026-10-17; DC-G1).

The codebase's own rule is «gone, not hidden» (ENG-050A, docs/adr/0170 §5),
and the 2026-10-17 audit found three write routes that no page posts to:

* `matters:update_position` wrote `Koja seisukoht` / `Põhjendus` with no UI
  and silently dropped an invalid form. **Removed**: a POST is a 404 and
  writes nothing (also in `tests/test_retired_write_doors.py`).
* `matters:start_plan_step` turned a *structured* step into a generic
  `NextAction`, which docs/adr/0168 §1 replaced with «open the step's own
  form». The rule was kept only by which link the template drew, so a stale
  or crafted POST could still do it. **Refused on the server**, in
  `activate_plan_step`.
* `matters:add_note` (`+ Lisa · Tavaline` until 2026-10-07) took a `Märge`,
  its files, a `Hetkeseis` and a next step. It stayed as a guarded fixture
  door for the test suites until their uses moved (D9's follow-up). **Removed**
  in INV-04: the tests run its form and use case through `tests/marge.py` or
  use the real routes, and `ADD_NOTE_TEST_DOOR_ENABLED` is gone with it.
"""

from __future__ import annotations

import pytest
from django.urls import NoReverseMatch, reverse

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.matters.matter_edit_services import set_position
from app.matters.models import Matter, MatterProceduralDevelopment
from app.matters.step_launch import FORMS_BY_OPERATION
from app.workflow.enums import ActionStatus, PlanStepState
from app.workflow.models import MatterPlanStep, NextAction
from app.workflow.plan import (
    STEP_OPENS_ITS_OWN_FORM,
    STRUCTURED_OPERATIONS,
    activate_plan_step,
    seed_standard_plan,
)
from tests import factories
from tests.refusals import refused

pytestmark = pytest.mark.django_db

STRUCTURED_KEYS = ("website-overview", "consult-members", "send-opinion")


@pytest.fixture
def planned(specialist):
    matter = factories.MatterFactory(owner=specialist)
    seed_standard_plan(matter=matter, actor=specialist)
    return matter


def _step(matter, key) -> MatterPlanStep:
    return MatterPlanStep.objects.get(matter=matter, template_step_key=key)


# =========================================================================
# update_position — removed
# =========================================================================


def test_update_position_no_longer_resolves() -> None:
    with pytest.raises(NoReverseMatch):
        reverse("matters:update_position", kwargs={"pk": "00000000-0000-0000-0000-000000000000"})


def test_a_stale_position_post_is_404_and_writes_nothing(signed_in, specialist):
    matter = factories.MatterFactory(owner=specialist)
    set_position(matter=matter, position_summary="Koda toetab.", actor=specialist)
    events = ChangeEvent.objects.filter(matter=matter).count()

    response = signed_in.post(
        f"/teemad/{matter.pk}/seisukoht/salvesta/",
        {"position_summary": "Hiline seisukoht", "rationale_summary": "Hiline põhjendus"},
    )

    assert response.status_code == 404
    matter.refresh_from_db()
    assert (matter.position_summary, matter.rationale_summary) == ("Koda toetab.", "")
    assert ChangeEvent.objects.filter(matter=matter).count() == events


# =========================================================================
# start_plan_step — a structured step is refused on the server
# =========================================================================


def test_the_structured_operations_are_the_ones_with_a_canonical_form() -> None:
    """`app.workflow` may not import the Teema page's launcher, so the set is
    restated there; this keeps the two from drifting (docs/adr/0168 §1)."""
    assert set(STRUCTURED_OPERATIONS) == set(FORMS_BY_OPERATION)


@pytest.mark.parametrize("key", STRUCTURED_KEYS)
def test_starting_a_structured_step_is_refused_by_the_service(planned, specialist, key):
    step = _step(planned, key)

    with refused(STEP_OPENS_ITS_OWN_FORM):
        activate_plan_step(matter=planned, step=step, actor=specialist)

    step.refresh_from_db()
    assert step.state == PlanStepState.SUGGESTED
    assert not NextAction.objects.filter(matter=planned).exists()


@pytest.mark.parametrize("key", STRUCTURED_KEYS)
def test_a_crafted_alusta_for_a_structured_step_is_400_and_writes_nothing(signed_in, planned, key):
    step = _step(planned, key)

    response = signed_in.post(
        reverse("matters:start_plan_step", kwargs={"pk": planned.pk, "step_id": step.pk}),
        {"text": "Käsitsi alustatud"},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 400
    assert STEP_OPENS_ITS_OWN_FORM in response.content.decode()
    step.refresh_from_db()
    assert step.state == PlanStepState.SUGGESTED
    assert not NextAction.objects.filter(matter=planned).exists()
    assert not ChangeEvent.objects.filter(
        matter=planned, event_type=ChangeEventType.PLAN_STEP_ACTIVATED
    ).exists()


def test_a_generic_step_still_starts(signed_in, planned):
    step = _step(planned, "read-material")

    response = signed_in.post(
        reverse("matters:start_plan_step", kwargs={"pk": planned.pk, "step_id": step.pk}),
        {},
        headers={"HX-Request": "true"},
    )

    assert response.status_code == 200
    action = NextAction.objects.get(matter=planned, status=ActionStatus.OPEN)
    assert action.plan_step_id == step.pk


# =========================================================================
# add_note — removed (INV-04)
# =========================================================================

NOTE = {"title": "Sünteetiline märge", "occurred_on": ""}


def test_add_note_no_longer_resolves() -> None:
    with pytest.raises(NoReverseMatch):
        reverse("matters:add_note", kwargs={"pk": "00000000-0000-0000-0000-000000000000"})


@pytest.mark.parametrize("real_data", [False, True])
def test_a_post_to_the_old_marge_address_is_404_and_writes_nothing(
    signed_in, specialist, settings, real_data
):
    """Whatever the environment: there is no flag left that could reopen it."""
    settings.REAL_DATA_ALLOWED = real_data
    settings.DEV_LOGIN_ENABLED = not real_data
    matter = factories.MatterFactory(owner=specialist)

    response = signed_in.post(
        f"/teemad/{matter.pk}/lisa/marge/", NOTE, headers={"HX-Request": "true"}
    )

    assert response.status_code == 404
    assert not MatterProceduralDevelopment.objects.filter(matter=matter).exists()
    assert Matter.objects.get(pk=matter.pk).stage_id == matter.stage_id


def test_no_setting_names_the_old_door() -> None:
    import config.settings as deployed
    from app.core.deployment import BOOLEAN_ENVIRONMENT_VARIABLES

    assert not hasattr(deployed, "ADD_NOTE_TEST_DOOR_ENABLED")
    assert "ADD_NOTE_TEST_DOOR_ENABLED" not in BOOLEAN_ENVIRONMENT_VARIABLES


def test_the_browser_suite_plants_a_marge_through_the_panel_rules(
    client, specialist, monkeypatch, capsys
):
    """`e2e.conftest.record_marge` no longer posts to the route; it runs this
    script in the server's shell. Run here, it files as the session's person
    and answers 400 for what the form refuses, as the route did."""
    import json

    from e2e import conftest as browser

    matter = factories.MatterFactory(owner=specialist)
    client.force_login(specialist)
    monkeypatch.setenv("E2E_MARGE_MATTER", str(matter.pk))
    monkeypatch.setenv("E2E_MARGE_SESSION", client.session.session_key)
    spec = {"occurred_on": "", "stage": "", "as_next_step": False, "confirm": False}
    monkeypatch.setenv(
        "E2E_MARGE_SPECS",
        json.dumps(
            [
                {**spec, "title": "Istutatud märge", "files": [["kiri.pdf", "JVBERi0xLjQ="]]},
                {**spec, "title": "", "files": []},
            ]
        ),
    )

    exec(compile(browser._MARGE_SCRIPT, "<marge>", "exec"), {})  # noqa: S102

    assert capsys.readouterr().out.split() == ["200", "400"]
    record = MatterProceduralDevelopment.objects.get(matter=matter)
    assert (record.title, record.created_by_id) == ("Istutatud märge", specialist.pk)
