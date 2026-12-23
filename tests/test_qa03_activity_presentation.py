"""QA-03 / F-07, R9-03, R9-05, F-06: what Tegevused and Praegune tegevus say about an activity.

- F-07: «Teema määratud: <new owner>» in the row's headline, «Varem: …» under it.
- R9-03: a decided step carries what became of it since — Kehtiv, Tehtud,
  Asendatud … — so a planned row and its completion read as one activity.
- R9-05 (intended, not changed): the compact «Ootame tagasisidet» row does not
  name the audience — the owner's 7.10.2026 rule (October round K) stands; the
  round's name, page and note stay on its Tegevused row.
- F-06 (not changed): a dated record heads its day above the timestamped work of
  that day, newest-first within each (TEEMA_TARGET_SPEC §E, docs/adr/0105).

Every record is synthetic.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from app.matters.assignment_services import assign_matter
from app.matters.models import EngagementKind, MatterEngagement
from app.matters.timeline import matter_timeline
from app.workflow.services import complete_next_action, set_next_action
from tests import factories

pytestmark = pytest.mark.django_db


def test_an_assignment_names_the_new_owner(department_head):
    matter = factories.MatterFactory(owner=department_head)
    new_owner = factories.UserFactory(display_name="Marija Näidis")

    assign_matter(matter=matter, owner=new_owner, actor=department_head)

    items, _ = matter_timeline(matter=matter, user=department_head)
    lines = [i.event_line for i in items if i.event is not None and not i.summary_sentence]

    assert "Teema määratud: Marija Näidis" in lines


def test_a_completed_step_says_so_on_the_row_that_planned_it(specialist):
    matter = factories.MatterFactory(owner=specialist)
    action = set_next_action(
        matter=matter,
        text="Koosta arvamus",
        actor=specialist,
        target_date=timezone.localdate() + timedelta(days=7),
    )
    complete_next_action(action=action, actor=specialist)

    items, _ = matter_timeline(matter=matter, user=specialist)
    states = [
        i.next_step.state for i in items if i.next_step and i.next_step.text == "Koosta arvamus"
    ]

    assert states == ["Tehtud"]


def test_a_replaced_step_is_not_shown_as_live(specialist):
    matter = factories.MatterFactory(owner=specialist)
    set_next_action(matter=matter, text="Esimene plaan", actor=specialist)
    set_next_action(matter=matter, text="Teine plaan", actor=specialist)

    items, _ = matter_timeline(matter=matter, user=specialist)
    state = {i.next_step.text: i.next_step.state for i in items if i.next_step}

    # The current step is Praegune tegevus's; the replaced one says so here.
    assert state["Esimene plaan"] in {"Asendatud", "Tühistatud"}
    assert state.get("Teine plaan", "Kehtiv") == "Kehtiv"


def test_a_corrected_step_is_drawn_once(specialist):
    """UI test 22.12.2026 (P3-006): seven corrections left seven «Asendatud» rows."""
    from app.audit.enums import ChangeEventType
    from app.audit.models import ChangeEvent
    from app.matters.workspace import change_current_action

    matter = factories.MatterFactory(owner=specialist)
    day = timezone.localdate() + timedelta(days=7)
    step = set_next_action(matter=matter, text="Koosta arvamus", actor=specialist, target_date=day)
    for text, target in (
        ("Koosta arvamus", day + timedelta(days=1)),
        ("Koosta arvamuse mustand", day + timedelta(days=1)),
    ):
        step = change_current_action(
            matter=matter, actor=specialist, action_id=step.pk, text=text, target_date=target
        )

    items, _ = matter_timeline(matter=matter, user=specialist)
    steps = [i.next_step for i in items if i.next_step]

    assert "Asendatud" not in {s.state for s in steps}
    # Every save is still in the change log.
    saved = ChangeEvent.objects.filter(matter=matter, event_type=ChangeEventType.NEXT_ACTION_SET)
    assert saved.count() == 3


def test_the_waiting_row_does_not_name_the_audience(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    MatterEngagement.objects.create(
        matter=matter,
        kind=EngagementKind.EMAIL_CAMPAIGN,
        title="Kaubandusvaldkonna töögrupp",
        created_by=specialist,
        lifecycle_tracked=True,
        feedback_deadline=timezone.localdate() + timedelta(days=3),
    )
    client.force_login(specialist)

    html = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()

    # R9-05 is intended behaviour under the 7.10.2026 owner rule: the wait, its
    # day, Smaily / Alchemer and `Tehtud` — never the audience.
    start = html.index('data-feedback-wait="')
    row = html[start : html.index("</p>", start)]
    assert "Ootame tagasisidet" in row
    assert "Kaubandusvaldkonna töögrupp" not in row
    assert "data-wait-who" not in html
