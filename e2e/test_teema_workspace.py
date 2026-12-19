"""`PRAEGUNE TEGEVUS` and `LISA TEEMALE`, driven the way a person drives them.

`tests/test_teema_workspace.py` proves what gets stored. This file proves the
things that only exist in a browser: that one operation's panel closes when
another opens, that a file dropped into a fact's own form arrives under that
fact's own chronology row, that a refusal reopens exactly the panel it came
from, and that the whole zone survives Back, a refresh and a narrow viewport
(docs/adr/0075).
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from e2e.conftest import (
    FEEDBACK_PICKER,
    MARTIN,
    SAADETI_KOJALE,
    add_panel_is_open,
    choose_organisation,
    chronology,
    create_matter,
    finish_current_action,
    open_add_panel,
    open_done_form,
    record_marge,
    set_next_step,
    sign_in,
)

pytestmark = pytest.mark.e2e

PDF = b"%PDF-1.4 synthetic content for the browser suite\n"


def _future(days: int) -> str:
    value = date.today() + timedelta(days=days)
    return f"{value.day}.{value.month}.{value.year}"


def _pdf(tmp_path, name: str, marker: bytes = b"") -> str:
    path = tmp_path / name
    path.write_bytes(PDF + marker)
    return str(path)


def set_step(page, text: str, days: int = 7) -> None:
    """Give this Matter a next step, through whichever control it offers.

    `set_next_step` decides which that is: `Muuda` beside an open task, or
    `+ Lisa tegevus` in the same zone when there is none (docs/adr/0126 §1).
    """
    set_next_step(page, text, _future(days))
    expect(page.locator(".curact__text")).to_have_text(text)


# ---------------------------------------------------------------------------
# The whole loop, end to end
# ---------------------------------------------------------------------------


def test_the_current_action_loop_from_task_to_result_to_the_next_one(page, base_url, tmp_path):
    """Type the result, attach a file, save — the task is done, the chronology
    has it, and the next step is a separate deliberate act (docs/adr/0075 §3,
    §5)."""
    sign_in(page, base_url, MARTIN)
    url = create_matter(page, base_url, "Töölaua brauserikatse: täisring")
    set_step(page, "Vaadata uus eelnõu versioon üle")

    zone = page.locator("#praegune-tegevus")
    open_done_form(page)
    zone.locator(".composer__body").fill("Vaatasin versiooni üle ja tegin märkused.")
    zone.locator("#praegune-tegevus-vorm input[type=file]").set_input_files(
        _pdf(tmp_path, "markused.pdf")
    )
    zone.locator("#praegune-tegevus-vorm button[type=submit]").click()
    page.wait_for_load_state("networkidle")

    # The task is gone, its result is on the chronology, and the file is under
    # the row that carries it.
    expect(page.locator("#praegune-tegevus")).to_contain_text("Järgmine tegevus on määramata")
    expect(chronology(page)).to_contain_text("Vaatasin versiooni üle")
    expect(chronology(page).locator("a.uxtl__file", has_text="markused.pdf")).to_have_count(1)

    # And no step is opened on the completing save's behalf: the next one is a
    # separate deliberate act. It is offered right here, though — the zone that
    # asked about the finished task now draws `+ Lisa tegevus`, closed,
    # and the launcher still has no chip for it (docs/adr/0075 §5,
    # docs/adr/0097 §8.2, docs/adr/0126 §1, §3).
    # The action row's first choice under the zone since UI-09, closed.
    cta = page.locator("#lisa-teemale #lisa-jargmine")
    expect(cta).to_have_count(1)
    expect(page.locator('label[for="lisa-jargmine-valik"]')).to_have_text("+ Lisa tegevus")
    expect(page.locator("#lisa-jargmine-valik")).not_to_be_checked()
    expect(page.get_by_text("+ Järgmine tegevus", exact=True)).to_have_count(0)

    set_step(page, "Saata arvamus ministeeriumile", 10)

    # And it survives a refresh.
    page.goto(url)
    page.wait_for_load_state("networkidle")
    expect(page.locator(".curact__text")).to_have_text("Saata arvamus ministeeriumile")
    expect(chronology(page)).to_contain_text("Vaatasin versiooni üle")
    expect(chronology(page).locator("a.uxtl__file", has_text="markused.pdf")).to_have_count(1)


def test_a_marge_while_a_task_is_open_leaves_the_task_alone(page, base_url):
    """A `Märge` is a fact about the file, not the task's result.

    Saved through `add_note` by `record_marge`, since `+ Lisa · Tavaline` left
    the launcher on 2026-10-07 (docs/adr/0143) and the endpoint did not.
    """
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, "Töölaua brauserikatse: märge")
    set_step(page, "Oodata ministeeriumi vastust")

    assert record_marge(page, "Ministeerium helistas reedel.") == 200

    expect(chronology(page)).to_contain_text("Ministeerium helistas reedel")
    expect(page.locator(".curact__text")).to_have_text("Oodata ministeeriumi vastust")
    # The step is still open, and `✓ Tehtud` still offers to finish it.
    expect(page.locator('#praegune-tegevus [aria-controls="tehtud"]')).to_have_text("✓ Tehtud")


# ---------------------------------------------------------------------------
# One panel open at a time
# ---------------------------------------------------------------------------


#: One panel per operation this zone offers, families and sub-choices alike.
#:
#: `teema-lopeta` is `Lõpeta teema`, restored by docs/adr/0131's amendment of
#: 2026-10-25; `marge-tavaline` left with `Tavaline` (2026-10-07,
#: docs/adr/0143) — `Arvamuse tähtaeg` is `+ Lisa`'s first choice now.
PANELS = (
    "marge-arvamuse-tahtaeg",
    "marge-tahtaeg",
    "marge-joustumine",
    "marge-toovoit",
    "lisa-kaasamine",
    "kaasamine-alusta",
    "kaasamine-tagasiside",
    "arvamus-koja",
    "lisa-koduleht",
    "teema-lopeta",
)


def test_opening_one_panel_closes_whichever_was_open(page, base_url):
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, "Töölaua brauserikatse: üks korraga")

    # Within one group. `+ Lisa`'s four are one group and `+ Kaasamine`'s
    # two are another (`+ Arvamus / tagasiside` keeps one choice since
    # docs/adr/0170), and opening one of a family's
    # choices must not close the family it lives in — which is what the nesting
    # is for (docs/adr/0097 §8).
    for group in (
        ("marge-arvamuse-tahtaeg", "marge-tahtaeg", "marge-joustumine", "marge-toovoit"),
        ("kaasamine-alusta", "kaasamine-tagasiside"),
        ("lisa-kaasamine", "lisa-koduleht", "teema-lopeta"),
    ):
        previous = ""
        for panel_id in group:
            open_add_panel(page, panel_id)
            assert add_panel_is_open(page, panel_id), panel_id
            if previous:
                assert not add_panel_is_open(page, previous), previous
            previous = panel_id


def test_each_panel_saves_its_own_record_and_nothing_else(page, base_url, tmp_path):
    """One operation per save, proved by what reaches the chronology."""
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, "Töölaua brauserikatse: iga oma salvestus")

    open_add_panel(page, "marge-toovoit")
    page.locator("#marge-toovoit [name=victory_change]").fill("Üleminekuaeg pikendati")
    # The day a win was achieved. The box arrives holding today and this test
    # is about the files rather than the date, so it takes what is there
    # (docs/adr/0097 §7).
    page.locator("#marge-toovoit input[type=file]").set_input_files(
        [_pdf(tmp_path, "toend.pdf"), _pdf(tmp_path, "lisatoend.pdf", b"kaks")]
    )
    page.locator("#marge-toovoit button[type=submit]").click()
    page.wait_for_load_state("networkidle")

    victory = chronology(page).locator(".uxtl__item", has_text="Töövõit").first
    expect(victory).to_be_visible()
    expect(victory).to_contain_text("Üleminekuaeg pikendati")
    # Both files are under that row, and neither drew a row of its own
    # (brief §25).
    expect(victory.locator("a.uxtl__file")).to_have_count(2)
    expect(chronology(page).get_by_text("lisas dokumendi")).to_have_count(0)
    # The Matter is still open: a win closes nothing.
    expect(page.locator(".badge--state")).to_contain_text("Aktiivne")

    open_add_panel(page, "marge-joustumine")
    page.locator("#marge-joustumine [name=effective_title]").fill("Pakendiseaduse muudatused")
    page.locator("#marge-joustumine [name=effective_on]").fill(_future(-3))
    page.locator("#marge-joustumine input[type=file]").set_input_files(
        _pdf(tmp_path, "seadus.pdf", b"kolm")
    )
    page.locator("#marge-joustumine button[type=submit]").click()
    page.wait_for_load_state("networkidle")

    commencement = (
        chronology(page).locator(".uxtl__item", has_text="Pakendiseaduse muudatused").first
    )
    expect(commencement).to_be_visible()
    expect(commencement.locator("a.uxtl__file", has_text="seadus.pdf")).to_have_count(1)
    # And the earlier win kept its own two files rather than gaining a third.
    expect(
        chronology(page).locator(".uxtl__item", has_text="Töövõit").first.locator("a.uxtl__file")
    ).to_have_count(2)


def test_an_engagement_is_started_then_its_replies_are_added(page, base_url, tmp_path):
    """`Alusta kaasamist`, then `Lisa tagasiside` on the same round (docs/adr/0142).

    The second visit opens on `Lisa tagasiside` by itself, because the round is
    open, and the replies land on the received-feedback record tied to that
    round — its own files, counted on the round's row. The round is chosen by
    hand: one open round is never preselected by guess (docs/adr/0170 §1).
    """
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, "Töölaua brauserikatse: kaasamine")

    open_add_panel(page, "kaasamine-alusta")
    page.locator("#kaasamine-alusta [name=audience]").fill("liikmed")
    page.locator("#kaasamine-alusta button[type=submit]").click()
    page.wait_for_load_state("networkidle")

    open_add_panel(page, "lisa-kaasamine")
    expect(page.locator("#kaasamine-tagasiside-valik")).to_be_checked()
    reply = page.locator("#kaasamine-tagasiside")
    engagement = reply.locator("[name=engagement]")
    expect(engagement).to_have_value("")
    engagement.select_option(index=1)
    expect(engagement.locator("option:checked")).to_contain_text("liikmed")
    # A linked round fixes the provenance at «Saadeti Kojale» (docs/adr/0170).
    expect(reply.locator(f'input[name=provenance][value="{SAADETI_KOJALE}"]')).to_be_checked()
    # No `Märkus` (owner's review, 2026-10-12): everything relevant goes into
    # `Seisukoht`.
    expect(reply.get_by_label("Seisukoht")).to_be_visible()
    expect(reply.locator("[name=stated_on]")).to_be_visible()
    expect(reply.locator("input[type=file]")).to_have_count(1)
    expect(reply.locator("[name=lawyer_note]")).to_have_count(0)
    expect(reply.locator(".cx-f__lab", has_text="Märkus")).to_have_count(0)
    expect(reply.locator("textarea")).to_have_count(1)
    choose_organisation(page, FEEDBACK_PICKER)
    reply.locator("[name=summary]").fill("Kaks liiget vastasid, mõlemad toetavad.")
    reply.locator("input[type=file]").set_input_files(
        [_pdf(tmp_path, "vastus1.pdf"), _pdf(tmp_path, "vastus2.pdf", b"kaks")]
    )
    reply.locator("button[type=submit]").click()
    page.wait_for_load_state("networkidle")

    # The answer's own row — the round's row quotes the words too since
    # docs/adr/0167 §3, so it is told apart by not being the round.
    answer = (
        chronology(page)
        .locator(".uxtl__item", has_text="Kaks liiget vastasid")
        .filter(has_not_text="Kaasamine: liikmed")
        .first
    )
    expect(answer).to_be_visible()
    expect(answer.locator("a.uxtl__file")).to_have_count(2)
    round_row = chronology(page).locator(".uxtl__item", has_text="Kaasamine: liikmed").first
    expect(round_row).to_contain_text("Seotud seisukohti 1")
    # Saving the feedback finished the round (owner's decision, 2026-10-07).
    expect(round_row.get_by_text("Lõpeta kaasamine", exact=True)).to_have_count(0)

    # Both modes stay one click away (the save closed the family again). The
    # only round is finished now, and it still takes a later answer: it is
    # offered, marked «lõpetatud» (docs/adr/0167 §2), and chosen by hand —
    # never preselected (docs/adr/0170 §1).
    open_add_panel(page, "kaasamine-alusta")
    expect(page.locator("#kaasamine-alusta [name=audience]")).to_be_visible()
    page.locator("label[for=kaasamine-tagasiside-valik]").click()
    later = page.locator("#kaasamine-tagasiside")
    engagement = later.locator("[name=engagement]")
    expect(engagement).to_have_value("")
    engagement.select_option(index=1)
    expect(engagement.locator("option:checked")).to_contain_text("lõpetatud")
    choose_organisation(page, FEEDBACK_PICKER)
    later.locator("[name=summary]").fill("Kolmas liige vastas hiljem.")
    later.locator("button[type=submit]").click()
    page.wait_for_load_state("networkidle")

    expect(
        chronology(page).locator(".uxtl__item", has_text="Kolmas liige vastas hiljem").first
    ).to_be_visible()
    round_row = chronology(page).locator(".uxtl__item", has_text="Kaasamine: liikmed").first
    expect(round_row).to_contain_text("Seotud seisukohti 2")


# ---------------------------------------------------------------------------
# Refusals answer themselves
# ---------------------------------------------------------------------------


def test_a_refused_panel_reopens_itself_and_no_other(page, base_url):
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, "Töölaua brauserikatse: keeldumine")

    open_add_panel(page, "marge-toovoit")
    page.locator("#marge-toovoit button[type=submit]").click()
    page.wait_for_load_state("networkidle")

    expect(page.locator("#marge-toovoit")).to_be_visible()
    expect(page.locator("#marge-toovoit")).to_contain_text("Kirjuta, mis muutus")
    # `lisa-marge` stays open: `Töövõit` is a choice *inside* it, so the family
    # holding its refused child open is the nesting working (docs/adr/0097 §8).
    assert add_panel_is_open(page, "lisa-marge")
    for other in ("marge-arvamuse-tahtaeg", "lisa-kaasamine", "marge-tahtaeg"):
        assert not add_panel_is_open(page, other), other


def test_a_blank_result_is_refused_beside_the_field_it_belongs_to(page, base_url):
    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, "Töölaua brauserikatse: tühi tulemus")
    set_step(page, "Saata kiri ministeeriumile")

    open_done_form(page)
    page.locator("#praegune-tegevus-vorm button[type=submit]").click()
    page.wait_for_load_state("networkidle")

    expect(page.locator("#praegune-tegevus")).to_contain_text("Kirjelda, mida tegid.")
    expect(page.locator(".curact__text")).to_have_text("Saata kiri ministeeriumile")


# ---------------------------------------------------------------------------
# Back, refresh, and a quiet console
# ---------------------------------------------------------------------------


def test_back_and_refresh_leave_the_workspace_correct(page, base_url):
    sign_in(page, base_url, MARTIN)
    url = create_matter(page, base_url, "Töölaua brauserikatse: tagasi")
    set_step(page, "Helistada ministeeriumisse")
    finish_current_action(page, "Helistasin ja sain vastuse.")

    page.goto(f"{base_url}/teemad/")
    page.wait_for_load_state("networkidle")
    page.go_back()
    page.wait_for_load_state("networkidle")
    page.goto(url)
    page.wait_for_load_state("networkidle")

    expect(page.locator("#praegune-tegevus")).to_contain_text("Järgmine tegevus on määramata")
    expect(chronology(page)).to_contain_text("Helistasin ja sain vastuse")


def test_the_workspace_writes_nothing_to_the_console(page, base_url):
    problems: list[str] = []
    page.on(
        "console",
        lambda message: (
            problems.append(message.text) if message.type in {"error", "warning"} else None
        ),
    )
    page.on("pageerror", lambda error: problems.append(str(error)))

    sign_in(page, base_url, MARTIN)
    create_matter(page, base_url, "Töölaua brauserikatse: konsool")
    for panel_id in PANELS:
        open_add_panel(page, panel_id)
    set_step(page, "Kontrollida ministeeriumi vastust")
    finish_current_action(page, "Kontrollisin; vastust ei ole.")

    assert not problems, f"the workspace logged: {problems}"


# ---------------------------------------------------------------------------
# Responsive
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("width", (1440, 1024, 420))
def test_the_workspace_is_operable_at_every_width(page, base_url, width):
    sign_in(page, base_url, MARTIN)
    page.set_viewport_size({"width": width, "height": 900})
    create_matter(page, base_url, f"Töölaua brauserikatse: {width}px")
    set_step(page, "Vaadata pikk ja põhjalik eelnõu versioon veel korra üle")

    assert not page.evaluate(
        "() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1"
    ), f"the Teema page scrolls sideways at {width}px"

    zone = page.locator("#praegune-tegevus")
    expect(zone.locator(".curact__text")).to_be_visible()
    open_done_form(page)
    for control in (
        ".composer__body",
        ".curact__form .cx-drop",
        ".curact__form button[type=submit]",
    ):
        box = zone.locator(control).bounding_box()
        assert box is not None and box["width"] > 0, control
        assert box["x"] + box["width"] <= width + 1, control

    # The launcher wraps rather than pushing the page wider, and an opened
    # mini-form stays inside the viewport (brief §38).
    open_add_panel(page, "marge-tahtaeg")
    assert not page.evaluate(
        "() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1"
    ), f"an open panel makes the page scroll sideways at {width}px"
    body = page.locator("#marge-tahtaeg .cx-panel__body").bounding_box()
    assert body["x"] >= -1 and body["x"] + body["width"] <= width + 1
