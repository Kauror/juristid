"""Where a link lands, and what the destination looks like when it gets there.

Two defects from the same family, both of them about the moment *after* a click.

`Määra` on Minu asjad, and `Lisa tulemus…` / `Muuda` / `Vaatasin üle…` in a work
row's menu, all pointed at `#jargmiseks`. Nothing in the product renders that id
— the zone is `praegune-tegevus` — so the browser found no target, arrival left
the reader at the top of a long Matter page, and the form that writes a next
step stayed shut under a different heading. `Järgmise tegevuseta` was 79 for one
lawyer and 111 for the department, which made it the product's most repeated
request with a dead affordance (UX-003).

Arriving at the register had the mirror problem. `Täpsem otsing` opened itself
whenever a filter was active, which is precisely what a drill-down is, so
clicking a number to see the rows behind it produced 733 px of select boxes and
no visible result (UX-008).

The first test here is deliberately a *class* guard rather than four
assertions. Four links were wrong for one reason — the id was renamed and the
hrefs were not — and a test naming those four would not have caught the fifth.
"""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from app.matters.closure_services import close_matter
from app.matters.matter_create_services import create_matter
from app.workflow.enums import ActionKind, DateSemantics
from app.workflow.services import set_next_action

pytestmark = pytest.mark.django_db

#: Any in-app href that names a fragment. Excludes the ones a template writes as
#: a bare `#` for a control JavaScript owns — there are none, and the second
#: test asserts that.
FRAGMENT_HREF = re.compile(r'href="([^"]*#[^"]+)"')


@pytest.fixture
def today():
    return timezone.localdate()


def _matter(owner, title="Näidisteema"):
    return create_matter(title=title, owner=owner, reference_year=2026)


def _with_action(owner, today, title="Tegevusega teema"):
    matter = _matter(owner, title=title)
    set_next_action(
        matter=matter,
        text="Esitan arvamuse",
        kind=ActionKind.DO,
        date_semantics=DateSemantics.DEADLINE,
        target_date=today - timedelta(days=3),
        actor=owner,
    )
    return matter


def _body(client, url) -> str:
    response = client.get(url)
    assert response.status_code == 200, f"{url} answered {response.status_code}"
    return response.content.decode()


# ---------------------------------------------------------------------------
# Every fragment a page emits is a fragment the destination renders
# ---------------------------------------------------------------------------


def test_every_fragment_minu_asjad_emits_resolves_at_its_destination(client, specialist, today):
    """The whole class, not the four links that happened to be wrong.

    Both row shapes are on the page: one Matter carrying an overdue action, so
    the menu renders `Lisa tulemus…` / `Muuda`, and one with no action at all, so
    the `Järgmise tegevuseta` block renders `Määra`.
    """
    _with_action(specialist, today)
    _matter(specialist, title="Ilma tegevuseta")
    client.force_login(specialist)

    body = _body(client, reverse("matters:my_work"))
    hrefs = {match for match in FRAGMENT_HREF.findall(body) if "#" in match}
    assert hrefs, "the fixture should produce at least one fragment link"

    seen = set()
    for href in hrefs:
        path, _, fragment = href.partition("#")
        destination = body if path == "" else _body(client, path)
        assert f'id="{fragment}"' in destination, (
            f"{href} points at #{fragment}, which {path or 'this page'} does not render"
        )
        seen.add(fragment)

    # The ids the next-step controls are supposed to use, and nothing named
    # `jargmiseks`, which never existed. They moved with the workspace rebuild
    # — the row and the composer became `PRAEGUNE TEGEVUS` and the `Muuda`
    # disclosure — and again on 2026-09-20, when `+ Järgmine tegevus` left the
    # launcher and `Määra` on a stepless Matter started naming `+ Märge`
    # instead — and back to `+ Lisa tegevus` when `Tavaline` left `+ Lisa` on
    # 2026-10-07 (docs/adr/0143). The *class* guard above is what makes each of
    # those a rename rather than four more dead links (docs/adr/0075 §3, §10,
    # docs/adr/0097 §8.2).
    assert "jargmiseks" not in seen
    assert "lisa-marge" not in seen
    assert {"praegune-tegevus", "lisa-jargmine"} <= seen


def test_no_control_is_a_bare_hash(client, specialist, today):
    """`href="#"` is a link that scrolls to the top and looks like an action."""
    _with_action(specialist, today)
    client.force_login(specialist)

    body = _body(client, reverse("matters:my_work"))

    assert 'href="#"' not in body


# ---------------------------------------------------------------------------
# The two destinations, and which control lives where
# ---------------------------------------------------------------------------


def test_the_row_menu_sends_completion_to_the_zone_that_completes(client, specialist, today):
    """`Lisa tulemus…` and `Vaatasin üle…` name the place a step is finished.

    That place is `PRAEGUNE TEGEVUS` now, and finishing means describing what
    was done: the box is the control, and saving it completes the step
    (docs/adr/0075 §3). Sending these to the *editor* — `Muuda`, which changes
    what the task is — would be the same mistake in a tidier form.

    The first of them read `Märgi tehtuks` until R2-02 §11. Both words were
    true of the destination and neither was true of the click, which is the
    combination nobody catches by reading the menu.
    """
    matter = _with_action(specialist, today)
    client.force_login(specialist)

    body = _body(client, reverse("matters:my_work"))
    row = body[body.index("Lisa tulemus…") - 400 : body.index("Lisa tulemus…")]

    assert f"{matter.pk}/#praegune-tegevus" in row or "#praegune-tegevus" in row
    detail = _body(client, reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
    assert "Mida tegid?" in detail


def test_setting_a_next_step_sends_the_reader_to_the_form_that_writes_one(
    client, specialist, today
):
    """`Määra` names the one place a next step is written.

    The `Järgmise tegevuseta` block's CTA specifically. `Aktiivsed teemad`
    carries a second control also labelled `Määra` — a decorative span inside a
    row-wide link to the Matter (`partials/portfolio_row.html`) — which is a
    different shape and is deliberately left alone by this wave.
    """
    _matter(specialist, title="Ilma tegevuseta")
    client.force_login(specialist)

    body = _body(client, reverse("matters:my_work"))
    marker = body.index("quietrow__cta")
    cta = body[marker : marker + 200]

    # `#lisa-jargmine`: on a Matter with **no** open step that is
    # `PRAEGUNE TEGEVUS → + Lisa tegevus` (docs/adr/0126 §1), and these rows
    # are exactly those Matters. It named `#lisa-marge` (`+ Märge · Tavaline`)
    # until `Tavaline` left `+ Lisa` on 2026-10-07 (docs/adr/0143); left there,
    # `Määra` would open a deadline form.
    assert "#lisa-jargmine" in cta
    assert "#lisa-marge" not in cta
    assert ">Määra<" in cta
    # And the stepless Matter really draws it.
    detail = _body(client, cta.split('href="', 1)[1].split("#", 1)[0])
    assert 'id="lisa-jargmine"' in detail


# ---------------------------------------------------------------------------
# The landing targets exist on every Matter page, which is what the fallback
# in static/js/ux.js relies on
# ---------------------------------------------------------------------------


def test_the_current_action_zone_is_a_focusable_landing_target(client, specialist, today):
    matter = _with_action(specialist, today)
    client.force_login(specialist)

    detail = _body(client, reverse("matters:matter_detail", kwargs={"pk": matter.pk}))

    assert 'id="praegune-tegevus" tabindex="-1"' in detail


@pytest.mark.parametrize("closed", [False, True])
def test_the_zone_is_on_every_open_matter_and_on_no_closed_one(client, specialist, today, closed):
    """The fallback's premise, asserted rather than assumed.

    `overview.html` renders the write surfaces only for a writer on an open
    Matter, so `#lisa-jargmine` can legitimately be absent. For a reader arrival
    falls back to `#praegune-tegevus`, which every open Matter has (docs/adr/0075
    §5). A closed Matter has neither (owner, 28.12.2026), and arrival stays at the
    top of the page, where the banner says it is closed.
    """
    matter = _with_action(specialist, today)
    if closed:
        close_matter(
            follow_ups_confirmed=True, matter=matter, actor=specialist, disposition="COMPLETED"
        )
    client.force_login(specialist)

    detail = _body(client, reverse("matters:matter_detail", kwargs={"pk": matter.pk}))

    assert ('id="praegune-tegevus"' in detail) is not closed
    if closed:
        assert 'id="lisa-jargmine"' not in detail


def test_a_reader_gets_the_zone_but_no_write_controls(client, reader, specialist, today):
    matter = _with_action(specialist, today)
    client.force_login(reader)

    detail = _body(client, reverse("matters:matter_detail", kwargs={"pk": matter.pk}))

    assert 'id="praegune-tegevus"' in detail
    assert 'id="lisa-jargmine"' not in detail
    assert "Mida tegid?" not in detail


# ---------------------------------------------------------------------------
# UX-008 — the drill-down lands on rows, not on the filter form
# ---------------------------------------------------------------------------


def test_a_filtered_register_does_not_open_the_filter_panel(client, specialist, today):
    _with_action(specialist, today)
    client.force_login(specialist)

    body = _body(client, f"{reverse('matters:matter_list')}?too=hilinenud&olek=avatud")
    panel = body[body.index('id="tapsem-otsing"') : body.index('id="tapsem-otsing"') + 120]

    assert "open" not in panel


def test_the_plain_register_still_does_not_open_it_either(client, specialist):
    _matter(specialist)
    client.force_login(specialist)

    body = _body(client, reverse("matters:matter_list"))
    panel = body[body.index('id="tapsem-otsing"') : body.index('id="tapsem-otsing"') + 120]

    assert "open" not in panel


def test_the_active_filters_are_still_stated_as_chips(client, specialist, today):
    """Nothing is hidden by closing the panel — the chips are the better
    affordance and they are what must keep working."""
    _with_action(specialist, today)
    client.force_login(specialist)

    body = _body(client, f"{reverse('matters:matter_list')}?too=hilinenud&olek=avatud")

    assert "Tühjenda kõik" in body
    assert "Üle tähtaja" in body


def test_every_next_step_fragment_is_one_the_arrival_handler_opens():
    """A link that scrolls to a shut panel is a link that did nothing visible.

    `test_every_fragment_minu_asjad_emits_resolves_at_its_destination` above
    proves the destination *renders* the id. That is necessary and not enough:
    the controls these links point at are collapsed, so the browser centres a
    shut box and leaves the reader looking at a chip. `ux.js`'s
    `arriveAtNextStep` is what opens it, and it acts only on the ids in
    `NEXT_STEP_TARGETS` — so an href and that list disagreeing is a link that
    resolves, scrolls, and does nothing.

    Which is exactly what happened when `Määra` was repointed from
    `#lisa-jargmine` to `#lisa-marge` and the list was left alone: the fragment
    existed, the guard above stayed green, and arrival opened nothing
    (docs/adr/0097 §8.2). `lisa-marge` left the list again when `Tavaline`
    left `+ Lisa` on 2026-10-07 (docs/adr/0143): its default child is now a
    deadline form, which no next-step link should open.
    """
    from pathlib import Path

    from django.conf import settings

    source = (Path(settings.BASE_DIR) / "static" / "js" / "ux.js").read_text(encoding="utf-8")
    declaration = re.search(r"NEXT_STEP_TARGETS\s*=\s*\[(.*?)\]", source, re.S)
    assert declaration, "ux.js no longer declares NEXT_STEP_TARGETS"
    known = set(re.findall(r'"([^"]+)"', declaration.group(1)))

    # The two a next-step control may name — the zone, and `Muuda` / `+ Lisa
    # tegevus` inside it — and never `+ Lisa`, whose default is a deadline.
    assert {"praegune-tegevus", "lisa-jargmine"} <= known, known
    assert "lisa-marge" not in known, known


# ---------------------------------------------------------------------------
# A planned row's menu opens that planned row, never the current step
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("surface", ["my_work", "person_work"])
def test_a_planned_rows_menu_opens_its_own_forms_and_not_the_current_steps(
    client, specialist, department_head, today, surface
):
    """`Lisa tulemus…` / `Muuda` on a planned row name that row's own panels.

    A planned action is not the current step (docs/adr/0143). Its result is
    recorded with its own `✓ Tehtud` and its words changed with its own `Muuda`
    (docs/adr/0144 §1) — `planeeritud-tehtud-<pk>` and `planeeritud-<pk>` on the
    Teema page. The menu linked both to the current step's forms
    (`#praegune-tegevus`, `#lisa-jargmine`), so recording the planned call's
    result finished the current step instead and promoted the planned one
    (bounty A-01). Minu asjad and a person's work list share the row.
    """
    from app.workflow.services import add_planned_action

    matter = create_matter(title="Plaaniga teema", owner=specialist, reference_year=2026)
    set_next_action(
        matter=matter,
        text="Kohtumine ministeeriumiga",
        kind=ActionKind.DO,
        date_semantics=DateSemantics.DEADLINE,
        target_date=today + timedelta(days=6),
        actor=specialist,
    )
    planned = add_planned_action(
        matter=matter,
        text="Helistan ministeeriumi",
        target_date=today + timedelta(days=3),
        actor=specialist,
    )

    if surface == "my_work":
        client.force_login(specialist)
        url = reverse("matters:my_work")
    else:
        client.force_login(department_head)
        url = reverse("matters:person_work", kwargs={"pk": specialist.pk})
    body = _body(client, url)

    rows = {
        text: chunk
        for chunk in body.split('<div class="workrow2')[1:]
        for text in ("Helistan ministeeriumi", "Kohtumine ministeeriumiga")
        if f'<span class="workrow2__action">{text}</span>' in chunk
    }
    assert set(rows) == {"Helistan ministeeriumi", "Kohtumine ministeeriumiga"}, rows.keys()

    matter_path = reverse("matters:matter_detail", kwargs={"pk": matter.pk})
    planned_row = rows["Helistan ministeeriumi"]
    assert f'href="{matter_path}#planeeritud-tehtud-{planned.pk}">Lisa tulemus…<' in planned_row
    assert f'href="{matter_path}#planeeritud-{planned.pk}">Muuda<' in planned_row
    assert "#praegune-tegevus" not in planned_row
    assert "#lisa-jargmine" not in planned_row

    # The current step's row still names the current step's forms.
    current_row = rows["Kohtumine ministeeriumiga"]
    assert f'href="{matter_path}#praegune-tegevus">Lisa tulemus…<' in current_row
    assert f'href="{matter_path}#lisa-jargmine">Muuda<' in current_row

    # And the Teema page draws both planned panels, each posting to this
    # planned action and nothing else.
    client.force_login(specialist)
    detail = _body(client, matter_path)
    done_url = reverse(
        "matters:complete_planned_action", kwargs={"pk": matter.pk, "action_id": planned.pk}
    )
    after_done_id = detail.split(f'id="planeeritud-tehtud-{planned.pk}"', 1)[1]
    done_panel = after_done_id.split("</details>", 1)[0]
    assert f'hx-post="{done_url}"' in done_panel
    assert f'id="planeeritud-{planned.pk}"' in detail


def test_the_arrival_handler_opens_a_planned_rows_panels():
    """`ux.js` opens the planned panels the row menu now names (bounty A-01)."""
    from pathlib import Path

    from django.conf import settings

    source = (Path(settings.BASE_DIR) / "static" / "js" / "ux.js").read_text(encoding="utf-8")
    declaration = re.search(r"PLANNED_TARGET\s*=\s*/(.*?)/;", source)
    assert declaration, "ux.js no longer recognises a planned row's arrival"
    pattern = re.compile(declaration.group(1))
    pk = "0b7b7f2e-4b1a-4c55-9d7e-0d4f0e6b1c2a"
    assert pattern.match(f"planeeritud-tehtud-{pk}")
    assert pattern.match(f"planeeritud-{pk}")
    assert not pattern.match(f"jarelkontroll-{pk}")
