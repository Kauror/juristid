"""A Minu asjad row's `⋯` forms arrive when the menu opens, not with the page (PERF-04, UX-16).

Audit r99: every row inlined its «Nihuta kuupäeva» and «Lisa meeldetuletus»
forms, and the calendar every eligible step's date-shift form — 645 KB for a
desk of eighty-three rows, most of it forms nobody opened. The page now carries
an empty slot per fold, and the slot fetches its form from
`app/matters/row_menu_views.py` the first time the menu opens.

What must not change is who is offered what: a fragment is answered exactly
where the page would have drawn it, and the save behind it is the same route
with the same checks. What must change is the weight: a hundred-row desk stays
under a fixed byte budget.
"""

from __future__ import annotations

import re
import uuid
from datetime import timedelta
from html import unescape

import pytest
from django.urls import reverse
from django.utils import timezone

from app.core.enums import Visibility
from app.matters.models import Matter
from app.notifications.models import PersonalReminder
from app.workflow.enums import ActionKind, ActionStatus, DateSemantics
from app.workflow.models import NextAction
from app.workflow.services import add_planned_action, set_next_action
from tests import factories

pytestmark = pytest.mark.django_db

MY_WORK = reverse("matters:my_work")

#: The hundred-row world below measured 926 KB with every form inline (r103,
#: c044e7ce: 236 date-shift forms, 84 reminder forms) and 450 KB with the forms
#: fetched on open. The headroom is for ordinary template growth, not for forms
#: coming back. PERF-04's 250 KB acceptance is not reached by this alone: most
#: of what is left is the rail calendar's popovers (~170 KB here), which repeat
#: each step's text per day and per list and are not row-menu forms.
HUNDRED_ROW_BUDGET = 500_000


def _step(matter, day, *, text="Saadan arvamuse", **extra):
    return set_next_action(
        matter=matter,
        text=text,
        kind=extra.pop("kind", ActionKind.DO),
        date_semantics=extra.pop("date_semantics", DateSemantics.DEADLINE),
        target_date=day,
        actor=matter.owner,
        **extra,
    )


def _shift_url(action, tagasi=MY_WORK):
    url = reverse(
        "matters:shift_action_date_form", kwargs={"pk": action.matter_id, "action_id": action.pk}
    )
    return f"{url}?tagasi={tagasi}"


def _remind_url(matter, key="NEXT_ACTION-0b0e5f2c-1111-4a4a-9c9c-000000000001"):
    return reverse("matters:row_remind_form", kwargs={"pk": matter.pk}) + f"?rida={key}"


def _slots(body: str) -> list[str]:
    return [unescape(url) for url in re.findall(r'class="rowmenu__slot" hx-get="([^"]+)"', body)]


# ---------------------------------------------------------------------------
# A. the page carries slots, not forms
# ---------------------------------------------------------------------------


def test_minu_asjad_carries_the_menus_but_none_of_their_forms(client, specialist):
    today = timezone.localdate()
    matter = factories.MatterFactory(owner=specialist)
    action = _step(matter, today + timedelta(days=2), text="Kerge rida")
    client.force_login(specialist)

    body = client.get(MY_WORK).content.decode()

    # Both folds are still offered on the row …
    assert "Nihuta kuupäeva" in body
    assert "Lisa meeldetuletus" in body
    # … and neither form is on the page until a menu opens.
    assert 'class="dateshift"' not in body
    assert 'class="remindform"' not in body
    assert 'name="nihe"' not in body
    slots = _slots(body)
    shift = reverse(
        "matters:shift_action_date_form", kwargs={"pk": matter.pk, "action_id": action.pk}
    )
    # The row's fold and the calendar's (its day popover and its list), each
    # sending the page's own address.
    assert slots.count(f"{shift}?tagasi=/minu-asjad/") >= 2
    remind = reverse("matters:row_remind_form", kwargs={"pk": matter.pk})
    assert f"{remind}?rida=NEXT_ACTION-{action.pk}" in slots


def test_the_row_menu_opening_fetches_both_folds(client, specialist):
    """The row's two slots listen to the row's `⋯`, so the forms are there before
    a keyboard reaches either fold; the calendar's listens to its own fold."""
    matter = factories.MatterFactory(owner=specialist)
    _step(matter, timezone.localdate() + timedelta(days=2))
    client.force_login(specialist)

    body = client.get(MY_WORK).content.decode()

    triggers = re.findall(r'class="rowmenu__slot"[^>]*hx-trigger="([^"]+)"', body)
    assert triggers.count("toggle once from:closest details.rowmenu") == 2
    assert triggers.count("toggle once from:closest details.wcal__shift") >= 1
    # No `[...]` filter: htmx runs with `allowEval` off (static/js/app.js), and
    # a filter would silently never fire.
    assert all("[" not in trigger for trigger in triggers)


def test_a_reader_is_offered_the_reminder_slot_and_no_shift(client, reader):
    matter = factories.MatterFactory(owner=reader)
    factories.NextActionFactory(
        matter=matter,
        text="Lugeja rida",
        target_date=timezone.localdate() + timedelta(days=3),
        responsible=reader,
    )
    client.force_login(reader)

    body = client.get(MY_WORK).content.decode()

    slots = _slots(body)
    assert slots and all("/meeldetuletus/vorm/" in url for url in slots)


# ---------------------------------------------------------------------------
# B. «Nihuta kuupäeva»: the fragment is the form the page used to inline
# ---------------------------------------------------------------------------


def test_the_shift_fragment_is_the_form_for_that_step(client, specialist):
    day = timezone.localdate() + timedelta(days=5)
    matter = factories.MatterFactory(owner=specialist)
    action = _step(matter, day, text="Nihutan siit")
    client.force_login(specialist)

    url = reverse(
        "matters:shift_action_date_form", kwargs={"pk": matter.pk, "action_id": action.pk}
    )
    response = client.get(url, {"tagasi": "/minu-asjad/?kalender=kuu&kalendri_aeg=2026-12"})

    assert response.status_code == 200
    assert response["Cache-Control"] == "private, no-store"
    body = response.content.decode()
    assert body.count("<form") == 1
    save = reverse("matters:shift_action_date", kwargs={"pk": matter.pk, "action_id": action.pk})
    assert f'action="{save}"' in body
    assert f'name="kuupaev" value="{day.isoformat()}"' in body
    for key, delta in (("paev", 1), ("nadal", 7)):
        assert f'name="uus_{key}" value="{(day + timedelta(days=delta)).isoformat()}"' in body
    assert "Nihuta kuupäeva: Nihutan siit" in body
    assert 'name="tagasi" value="/minu-asjad/?kalender=kuu&amp;kalendri_aeg=2026-12"' in body
    assert "Muuda täpsemalt" in body


def test_a_fetched_shift_form_saves_through_the_same_route(client, specialist):
    """Round trip: what the fragment says is what the save accepts."""
    day = timezone.localdate() + timedelta(days=5)
    matter = factories.MatterFactory(owner=specialist)
    action = _step(matter, day)
    client.force_login(specialist)

    body = client.get(_shift_url(action, "/minu-asjad/%3Fkalender%3Dkuu")).content.decode()
    fields = dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', body))
    action_url = unescape(re.search(r'<form class="dateshift"[^>]*action="([^"]+)"', body, re.S)[1])

    response = client.post(action_url, {**fields, "nihe": "nadal"})

    assert response.status_code == 302
    assert response["Location"] == "/minu-asjad/?kalender=kuu"
    moved = NextAction.objects.get(matter=matter, status=ActionStatus.OPEN)
    assert moved.target_date == day + timedelta(days=7)


def test_a_planned_step_gets_its_own_form(client, specialist):
    day = timezone.localdate() + timedelta(days=9)
    matter = factories.MatterFactory(owner=specialist)
    _step(matter, timezone.localdate() + timedelta(days=2))
    later = add_planned_action(matter=matter, text="Hiljem", target_date=day, actor=specialist)
    client.force_login(specialist)

    body = client.get(_shift_url(later)).content.decode()

    assert f'name="kuupaev" value="{day.isoformat()}"' in body
    assert f"#planeeritud-{later.pk}" in body


def test_a_return_address_off_this_site_is_not_echoed(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    action = _step(matter, timezone.localdate() + timedelta(days=5))
    client.force_login(specialist)

    for hostile in ("//evil.example/minu-asjad/", "https://evil.example/", "javascript:alert(1)"):
        body = client.get(_shift_url(action, hostile)).content.decode()
        assert 'name="tagasi" value=""' in body, hostile


@pytest.mark.parametrize("who", ["reader", "administrator"])
def test_somebody_who_may_not_write_gets_no_shift_form(client, request, specialist, who):
    """The page never draws the fold for them; the fragment is a 404, as the save is."""
    matter = factories.MatterFactory(owner=specialist)
    action = _step(matter, timezone.localdate() + timedelta(days=5))
    client.force_login(request.getfixturevalue(who))

    assert client.get(_shift_url(action)).status_code == 404


def test_an_unknown_teema_or_step_is_not_found(client, specialist):
    """Every business role reads every Teema (docs/adr/0181), so the outsider is
    the administrator above; for a writer, ids that name nothing are a 404."""
    matter = factories.MatterFactory(owner=specialist)
    action = _step(matter, timezone.localdate() + timedelta(days=5))
    client.force_login(specialist)

    for pk, action_id in ((uuid.uuid4(), action.pk), (matter.pk, uuid.uuid4())):
        url = reverse("matters:shift_action_date_form", kwargs={"pk": pk, "action_id": action_id})
        assert client.get(url).status_code == 404


def test_a_step_of_another_teema_is_not_found(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    action = _step(matter, timezone.localdate() + timedelta(days=5))
    other = factories.MatterFactory(owner=specialist)
    client.force_login(specialist)

    url = reverse("matters:shift_action_date_form", kwargs={"pk": other.pk, "action_id": action.pk})
    assert client.get(url).status_code == 404


def test_a_step_the_row_would_not_offer_it_for_is_not_found(client, specialist):
    """A WAIT step's review date, and a step that is already finished, keep their
    own forms: no fragment, exactly as no fold was drawn."""
    today = timezone.localdate()
    waiting = factories.MatterFactory(owner=specialist)
    wait = _step(
        waiting,
        today + timedelta(days=5),
        text="Ootan vastust",
        kind=ActionKind.WAIT,
        date_semantics=DateSemantics.EXPECTED_AROUND,
    )
    done_matter = factories.MatterFactory(owner=specialist)
    first = _step(done_matter, today + timedelta(days=5), text="Esimene")
    _step(done_matter, today + timedelta(days=6), text="Teine")
    assert NextAction.objects.get(pk=first.pk).status != ActionStatus.OPEN
    client.force_login(specialist)

    assert client.get(_shift_url(wait)).status_code == 404
    assert client.get(_shift_url(first)).status_code == 404


def test_the_shift_fragment_is_a_read(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    action = _step(matter, timezone.localdate() + timedelta(days=5))
    client.force_login(specialist)

    response = client.post(_shift_url(action))

    assert response.status_code == 405


# ---------------------------------------------------------------------------
# C. «Lisa meeldetuletus»
# ---------------------------------------------------------------------------


def test_the_remind_fragment_is_the_form_for_that_row(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    client.force_login(specialist)
    key = "NEXT_ACTION-0b0e5f2c-1111-4a4a-9c9c-000000000001"

    response = client.get(_remind_url(matter, key))

    assert response.status_code == 200
    body = response.content.decode()
    assert body.count("<form") == 1
    create = reverse("notifications:personal_create", kwargs={"matter_id": matter.pk})
    assert f'action="{create}"' in body
    assert f'id="meeldetuletus-{key}-paev"' in body
    assert f'for="meeldetuletus-{key}-markus"' in body
    assert 'name="tagasi" value="minu_asjad_rida"' in body


def test_a_reader_may_fetch_and_save_a_reminder(client, reader):
    """A reminder is the reader's own presentation state, so a READER has one too."""
    matter = factories.MatterFactory(owner=reader)
    client.force_login(reader)

    body = client.get(_remind_url(matter)).content.decode()
    action_url = unescape(
        re.search(r'<form class="remindform"[^>]*action="([^"]+)"', body, re.S)[1]
    )
    day = timezone.localdate() + timedelta(days=4)

    response = client.post(
        action_url,
        {"tagasi": "minu_asjad_rida", "remind_on": day.strftime("%d.%m.%Y"), "note": "Vaata"},
    )

    assert response.status_code == 302
    assert PersonalReminder.objects.filter(recipient=reader, matter=matter).count() == 1


def test_a_remind_form_for_a_hidden_teema_is_not_found(client, specialist, administrator):
    hidden = factories.MatterFactory(owner=specialist, visibility=Visibility.RESTRICTED)
    assert not Matter.objects.visible_to(administrator).filter(pk=hidden.pk).exists()
    client.force_login(administrator)

    assert client.get(_remind_url(hidden)).status_code == 404


@pytest.mark.parametrize("key", ["", "x", '"><script>', "NEXT_ACTION-" + "a" * 60])
def test_a_remind_form_never_echoes_a_key_that_is_not_a_row_key(client, specialist, key):
    """`rida` only names the input ids; anything else names them after the Teema."""
    matter = factories.MatterFactory(owner=specialist)
    client.force_login(specialist)

    response = client.get(
        reverse("matters:row_remind_form", kwargs={"pk": matter.pk}), {"rida": key}
    )

    assert response.status_code == 200
    body = response.content.decode()
    assert f'id="meeldetuletus-teema-{matter.pk}-paev"' in body
    assert "<script>" not in body


def test_an_anonymous_caller_is_sent_to_sign_in(client, normal_matter):
    response = client.get(_remind_url(normal_matter))

    assert response.status_code == 302
    assert "next=/teemad/" in response["Location"]


# ---------------------------------------------------------------------------
# D. the weight
# ---------------------------------------------------------------------------


def test_a_hundred_row_desk_stays_within_its_byte_budget(client, specialist):
    """PERF-04 / UX-16's regression test: a hundred dated steps, each one a
    row with both folds and most of them in the calendar month too."""
    today = timezone.localdate()
    for index in range(100):
        matter = factories.MatterFactory(owner=specialist, title=f"Mahutesti teema {index:03d}")
        _step(matter, today + timedelta(days=1 + index % 28), text=f"Mahutesti samm {index:03d}")
    client.force_login(specialist)

    body = client.get(MY_WORK).content

    assert body.count(b"data-workrow") >= 60
    assert body.count(b'class="rowmenu__slot"') >= 120
    assert b'<form class="dateshift"' not in body
    assert len(body) < HUNDRED_ROW_BUDGET, len(body)
