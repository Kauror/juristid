"""«Küsi andmetelt» on the page (docs/adr/0260 §2–§5): the card, its picture and CSV, the
feedback, the tab on Statistika and the Haldus page.

Questions are stored rows here; the model loop has its own tests (tests/test_stats_chat.py).
"""

from __future__ import annotations

import csv
import io
import uuid
from decimal import Decimal
from typing import Any

import pytest
from django.urls import reverse

from app.audit.enums import SecurityEventType
from app.audit.models import SecurityAuditEvent
from app.stats_chat import access, limits, present
from app.stats_chat.enums import Audience, Feedback, QuestionStatus
from app.stats_chat.models import ChatSettings, ChatSettingsChange, Question
from tests import factories
from tests.admin_session import apply_admin_gate, full_admin, technical_admin, verified

TABLE = {
    "call": 1,
    "path": "rows",
    "title": "Teemad aastate kaupa",
    "keys": ["year", "count"],
    "headers": ["Aasta", "Teemasid"],
    "rows": [[2024, 12], [2025, 30], [2026, 7]],
    "chart": "bar",
    "chart_x": "year",
    "chart_y": ["count"],
    "truncated": False,
}


@pytest.fixture
def on(settings, monkeypatch, tmp_path):
    settings.STATS_CHAT_ENABLED = True
    key_file = tmp_path / "register-watch.env"
    key_file.write_text("ANTHROPIC_API_KEY=test-key-not-real\n")
    settings.STATS_CHAT_KEY_FILE = str(key_file)
    monkeypatch.setattr(limits, "month_spend", lambda today=None: limits.Spend(Decimal("0"), ()))
    return settings


@pytest.fixture
def gate(settings):
    return apply_admin_gate(settings)


def _allow(*users: Any) -> None:
    row = access.current_settings()
    row.audience = Audience.LISTED
    row.save()
    row.people.set(users)


def _answered(user: Any, **extra: Any) -> Question:
    fields: dict[str, Any] = {
        "user": user,
        "conversation": uuid.uuid4(),
        "text": "Mitu teemat oli igal aastal?",
        "status": QuestionStatus.ANSWERED,
        "model": "claude-opus-5-5",
        "rounds": 2,
        "steps": [
            {
                "tool": "query_data",
                "arguments": {"entity": "matters", "group_by": ["year"]},
                "outcome": "ok",
                "duration_ms": 41,
            }
        ],
        "card": {
            "answer": "2025. aastal oli teemasid kõige rohkem.",
            "definition": "Teema loetakse aasta järgi, mil see avati.",
            "suggestion": "",
            "tables": [TABLE],
            "dropped": [],
        },
    }
    fields.update(extra)
    return Question.objects.create(**fields)


# -- the card ----------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_card_shows_the_answer_its_table_and_bars_without_the_technical_working(client, on):
    user = factories.UserFactory()
    _allow(user)
    client.force_login(user)
    question = _answered(user, unverified=["45"])
    html = client.get(
        reverse("stats_chat:ask") + f"?vestlus={question.conversation}"
    ).content.decode()
    assert "2025. aastal oli teemasid kõige rohkem." in html
    assert "Teemad aastate kaupa" in html and '<td class="kusi__num">30</td>' in html
    assert 'class="kusibars"' in html and "--share: 100.0%" in html
    assert "Kuidas see arvutati" in html and "Teema loetakse aasta järgi" in html
    # Owner, 16.12.2026: no tool names, arguments, timings or model for the user.
    assert "query_data" not in html and "claude-opus" not in html and " ms<" not in html
    assert "kontrolli tabelist: 45" in html
    assert reverse("stats_chat:table_xlsx", kwargs={"pk": question.pk, "index": 1}) in html
    assert reverse("stats_chat:answer_xlsx", kwargs={"pk": question.pk}) in html
    assert reverse("stats_chat:table_csv", kwargs={"pk": question.pk, "index": 1}) in html


@pytest.mark.django_db
def test_a_technical_administrator_also_sees_the_tool_steps(client, on, monkeypatch):
    """The steps follow `may_open_system` (a verified technical administrator)."""
    from app.haldus import sections

    user = factories.UserFactory()
    _allow(user)
    client.force_login(user)
    question = _answered(user)
    monkeypatch.setattr(sections, "may_open_system", lambda request: True)
    html = client.get(
        reverse("stats_chat:ask") + f"?vestlus={question.conversation}"
    ).content.decode()
    assert "<code>query_data</code>" in html and "claude-opus-5-5" in html


def test_cells_read_as_a_person_reads_them():
    table = {
        "keys": ["received_date:year", "share", "partial", "area", "sent"],
        "headers": ["Aasta", "Osakaal, %", "Aasta pooleli", "Valdkond", "Saadetud"],
        "rows": [
            ["2025-01-01", 54.27135678391960, False, "Maksud ja toll", "2025-03-05"],
            ["2026-01-01", 65.19823788546256, True, None, "2026-11-30"],
        ],
    }
    view = present.table_view(table, 1)
    assert [[c["text"] for c in row] for row in view["rows"]] == [
        ["2025", "54,3", "Ei", "Maksud ja toll", "5.3.2025"],
        ["2026", "65,2", "Jah", "Määramata", "30.11.2026"],
    ]
    assert [h["numeric"] for h in view["headers"]] == [False, True, False, False, False]
    assert present.number_text(12345) == "12\u00a0345"
    assert present.cell_text(None, present.NUMBER) == "—"
    assert present.cell_text("2026-03-01", present.MONTH) == "03.2026"


def test_dates_that_all_fall_on_the_first_of_a_month_keep_their_day():
    """Acts enter into force on 1 January: a list of such days read «2027»."""
    table = {
        "keys": ["effective_date", "next_date", "d:month", "items.0.d:year"],
        "headers": ["Jõustub", "Järgmine", "Kuu", "Aasta"],
        "rows": [
            ["2027-01-01", "2026-12-01", "2027-01-01", "2027-01-01"],
            ["2027-01-01", "2027-01-01", "2026-12-01", "2026-01-01"],
        ],
    }
    assert [[c["text"] for c in row] for row in present.table_view(table, 1)["rows"]] == [
        ["1.1.2027", "1.12.2026", "01.2027", "2027"],
        ["1.1.2027", "1.1.2027", "12.2026", "2026"],
    ]


def test_bars_are_drawn_only_from_numbers():
    kinds = present.kinds(TABLE)
    drawn = present.bars(TABLE, kinds)
    assert drawn is not None and drawn["time"] is False  # integer years read as numbers
    assert [i["share_css"] for i in drawn["items"]] == ["40.0", "100.0", "23.3"]
    assert present.bars({**TABLE, "chart": "none"}, kinds) is None
    assert present.bars({**TABLE, "rows": [[2024, "palju"], [2025, 3]]}, kinds) is None
    assert present.bars({**TABLE, "chart_y": ["missing"]}, kinds) is None
    many = [[year, 1] for year in range(1900, 1900 + present.MAX_BARS + 1)]
    assert present.bars({**TABLE, "rows": many}, kinds) is None
    years = {**TABLE, "keys": ["received_date:year", "count"], "chart_x": "received_date:year"}
    years = {**years, "rows": [["2024-01-01", 12], [None, 3]]}
    timed = present.bars(years, present.kinds(years))
    assert timed["time"] is True and timed["items"][1]["label"] == "Määramata"
    assert timed["items"][1]["unset"] is True


@pytest.mark.django_db
def test_record_text_in_the_card_is_escaped(client, on):
    """No mark_safe any more: titles, headers and categories reach the page as text."""
    user = factories.UserFactory()
    _allow(user)
    client.force_login(user)
    hostile = "<script>alert(1)</script>"
    table = {**TABLE, "title": hostile, "headers": [hostile, hostile], "rows": [[hostile, 1]]}
    question = _answered(user, card={"answer": "x", "tables": [table]})
    html = client.get(
        reverse("stats_chat:ask") + f"?vestlus={question.conversation}"
    ).content.decode()
    assert "<script>alert(1)" not in html and "&lt;script&gt;alert(1)" in html


@pytest.mark.django_db
def test_a_table_and_the_whole_answer_download_as_excel_for_the_asker_only(client, on):
    import io

    from openpyxl import load_workbook

    user, other = factories.UserFactory(), factories.UserFactory()
    _allow(user, other)
    table = {
        **TABLE,
        "keys": ["year", "share", "partial"],
        "headers": ["Aasta", "Osakaal, %", "Aasta pooleli"],
        "rows": [["2025-01-01", 54.271356, False], ["2026-01-01", 65.19823, True]],
    }
    question = _answered(user, card={"answer": "Vastus.", "definition": "Nii.", "tables": [table]})
    one = reverse("stats_chat:table_xlsx", kwargs={"pk": question.pk, "index": 1})
    whole = reverse("stats_chat:answer_xlsx", kwargs={"pk": question.pk})

    client.force_login(other)
    assert client.get(one).status_code == 404 and client.get(whole).status_code == 404
    client.force_login(user)
    assert (
        client.get(
            reverse("stats_chat:table_xlsx", kwargs={"pk": question.pk, "index": 2})
        ).status_code
        == 404
    )

    sheet = load_workbook(io.BytesIO(client.get(one).content)).worksheets[0]
    assert [list(r) for r in sheet.iter_rows(values_only=True)] == [
        ["Aasta", "Osakaal, %", "Aasta pooleli"],
        [2025, 54.27, "Ei"],
        [2026, 65.2, "Jah"],
    ]
    book = load_workbook(io.BytesIO(client.get(whole).content))
    assert book.sheetnames[0] == "Vastus" and len(book.sheetnames) == 2
    first = [r[0] for r in book["Vastus"].iter_rows(values_only=True)]
    assert "Küsimus: Mitu teemat oli igal aastal?" in first and "Vastus: Vastus." in first
    assert (
        SecurityAuditEvent.objects.filter(event_type=SecurityEventType.EXPORT_GENERATED).count()
        == 2
    )


@pytest.mark.django_db
def test_a_card_table_downloads_as_csv_for_its_asker_only_and_is_audited(client, on):
    user, other = factories.UserFactory(), factories.UserFactory()
    _allow(user, other)
    question = _answered(user)
    url = reverse("stats_chat:table_csv", kwargs={"pk": question.pk, "index": 1})

    client.force_login(other)
    assert client.get(url).status_code == 404
    client.force_login(user)
    assert (
        client.get(
            reverse("stats_chat:table_csv", kwargs={"pk": question.pk, "index": 2})
        ).status_code
        == 404
    )

    reply = client.get(url)
    assert reply.status_code == 200
    body = reply.content.decode("utf-8-sig")
    assert body.splitlines()[:2] == ["Aasta;Teemasid", "2024;12"]
    event = SecurityAuditEvent.objects.get(event_type=SecurityEventType.EXPORT_GENERATED)
    assert event.detail["export"] == "stats_chat.table"
    assert "Mitu teemat" not in str(event.detail)


@pytest.mark.django_db
def test_a_card_table_csv_neutralises_cells_a_spreadsheet_would_run(client, on):
    """The cells come from tool results: Teema titles and organisation names that
    people typed (QA-15). A formula among them is written as text."""
    user = factories.UserFactory()
    _allow(user)
    table = {**TABLE, "headers": ["=Pealkiri", "Teemasid"]}
    table["rows"] = [['=HYPERLINK("http://example.invalid","x")', 3], ["@SUM(1)", -4]]
    question = _answered(user)
    question.card = {**question.card, "tables": [table]}
    question.save(update_fields=["card"])
    client.force_login(user)

    reply = client.get(reverse("stats_chat:table_csv", kwargs={"pk": question.pk, "index": 1}))

    rows = list(csv.reader(io.StringIO(reply.content.decode("utf-8-sig")), delimiter=";"))
    assert rows == [
        ["'=Pealkiri", "Teemasid"],
        ['\'=HYPERLINK("http://example.invalid","x")', "3"],
        ["'@SUM(1)", "-4"],
    ]


@pytest.mark.django_db
def test_feedback_is_stored_on_ones_own_question_only(client, on):
    user, other = factories.UserFactory(), factories.UserFactory()
    _allow(user, other)
    question = _answered(user)
    url = reverse("stats_chat:feedback", kwargs={"pk": question.pk})

    client.force_login(other)
    client.post(url, {"hinnang": Feedback.WRONG})
    question.refresh_from_db()
    assert question.feedback == ""

    client.force_login(user)
    reply = client.post(url, {"hinnang": Feedback.WRONG, "markus": "  arv   on vale "})
    assert reply.status_code == 302
    question.refresh_from_db()
    assert (question.feedback, question.feedback_note) == (Feedback.WRONG, "arv on vale")


# -- the tab -----------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_kusi_tab_shows_on_statistika_only_for_who_may_ask(client, settings):
    user, outsider = factories.UserFactory(), factories.UserFactory()
    ask_url = reverse("stats_chat:ask")
    client.force_login(user)
    assert f'href="{ask_url}"' not in client.get(reverse("reporting:dashboard")).content.decode()

    settings.STATS_CHAT_ENABLED = True
    _allow(user)
    assert f'href="{ask_url}"' in client.get(reverse("reporting:dashboard")).content.decode()
    client.force_login(outsider)
    assert f'href="{ask_url}"' not in client.get(reverse("reporting:dashboard")).content.decode()


# -- Haldus ------------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_haldus_page_is_for_a_verified_technical_administrator_while_on(client, settings, gate):
    url = reverse("stats_chat:admin")
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    assert client.get(url).status_code in (302, 404)
    assert "Küsi andmetelt" not in client.get(reverse("haldus:index")).content.decode()

    settings.STATS_CHAT_ENABLED = True
    page = client.get(url)
    assert page.status_code == 200
    html = page.content.decode()
    assert "Kes küsib" in html and "<strong>puudub</strong>" in html
    assert "Küsi andmetelt" in client.get(reverse("haldus:index")).content.decode()

    client.logout()
    admin, admin_secret = full_admin()
    verified(client, admin, admin_secret)
    assert client.get(url).status_code in (302, 403, 404)


@pytest.mark.django_db
def test_the_administrator_sets_who_asks_and_the_limits_and_it_is_logged(client, settings, gate):
    settings.STATS_CHAT_ENABLED = True
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    person = factories.UserFactory()
    reply = client.post(
        reverse("stats_chat:admin_save"),
        {"kes": Audience.LISTED, "inimesed": [str(person.pk)], "paevas": "10", "kulupiir": "12,50"},
    )
    assert reply.status_code == 302
    row = ChatSettings.objects.get()
    assert (row.audience, row.daily_limit, row.monthly_cap_eur) == (
        Audience.LISTED,
        10,
        Decimal("12.50"),
    )
    assert list(row.people.all()) == [person]
    change = ChatSettingsChange.objects.get()
    assert change.actor == tech and change.before["audience"] == Audience.NOBODY


@pytest.mark.django_db
def test_a_refused_setting_changes_nothing(client, settings, gate):
    settings.STATS_CHAT_ENABLED = True
    tech, secret = technical_admin()
    full_admin()
    verified(client, tech, secret)
    for bad in ({"kulupiir": "0"}, {"kulupiir": "abc"}, {"paevas": "999"}, {"kes": "KÕIK"}):
        form = {"kes": Audience.EVERYONE, "paevas": "10", "kulupiir": "30"} | bad
        client.post(reverse("stats_chat:admin_save"), form)
    row = ChatSettings.objects.get()
    assert row.audience == Audience.NOBODY
    assert not ChatSettingsChange.objects.exists()


@pytest.mark.django_db
def test_a_long_or_odd_table_title_still_makes_a_valid_sheet_name(client, on):
    import io

    from openpyxl import load_workbook

    user = factories.UserFactory()
    _allow(user)
    client.force_login(user)
    long_title = "Rahandusministeeriumile saadetud arvamused [2022/2026]: valdkonnad*? \\ kaupa"
    question = _answered(
        user,
        card={
            "answer": "x",
            "tables": [{**TABLE, "title": long_title}, {**TABLE, "title": long_title}],
        },
    )
    reply = client.get(reverse("stats_chat:answer_xlsx", kwargs={"pk": question.pk}))
    names = load_workbook(io.BytesIO(reply.content)).sheetnames
    assert names[0] == "Vastus" and len(names) == 3 and len(set(names)) == 3
    for name in names:
        assert len(name) <= 31 and not set(name) & set("[]:*?/\\")


# -- links and the wait (owner, 18.12.2026: «the links are not active») ------------------

ORIGIN = "https://juristid.example.invalid"
TEEMA = f"{ORIGIN}/teemad/01a1a2d6-2370-778a-aee8-149bc728a2da/"
DOCS = f"{ORIGIN}/teemad/01a1a2d6-2370-778a-aee8-149bc728a2da/dokumendid/?roll=arvamus"
LETTER = f"{ORIGIN}/haldus/arvamuste-arhiiv/01a1ecce-52ff-7e39-853c-b8a28c85db4f/"


def test_an_address_of_this_application_becomes_a_named_local_link(settings):
    settings.JURISTID_PUBLIC_ORIGIN = ORIGIN
    assert present.link(TEEMA) == ("/teemad/01a1a2d6-2370-778a-aee8-149bc728a2da/", "teema")
    assert present.link(DOCS) == (
        "/teemad/01a1a2d6-2370-778a-aee8-149bc728a2da/dokumendid/?roll=arvamus",
        "dokumendid",
    )
    assert present.link(LETTER)[1] == "arhiivikiri"
    # Another site's address stays text; so does a path a browser reads as another host.
    assert present.link("https://www.riigiteataja.ee/akt/1") is None
    assert present.link(f"{ORIGIN}//evil.example/x") is None
    assert present.link(f"{ORIGIN}/\\evil.example/x") is None
    assert present.answer_html(f"Vaata {ORIGIN}//evil.example/x ja https://evil.example/") == [
        f"Vaata {ORIGIN}//evil.example/x ja https://evil.example/"
    ]
    assert present.link("javascript:alert(1)") is None
    assert present.link("Teema 2026_169") is None


def test_the_answer_reads_with_links_in_place_of_addresses(settings):
    settings.JURISTID_PUBLIC_ORIGIN = ORIGIN
    text = (
        f"Koda saatis ühispöördumise ({TEEMA}). Vaata ka {LETTER}.\n\n"
        "Teine lõik <b>ei ole</b> märgistus."
    )
    first, second = present.answer_html(text)
    assert first == (
        'Koda saatis ühispöördumise (<a href="/teemad/01a1a2d6-2370-778a-aee8-149bc728a2da/">'
        "ava teema</a>). Vaata ka "
        '<a href="/haldus/arvamuste-arhiiv/01a1ecce-52ff-7e39-853c-b8a28c85db4f/">'
        "ava arhiivikiri</a>."
    )
    assert second == "Teine lõik &lt;b&gt;ei ole&lt;/b&gt; märgistus."


def test_an_address_cannot_smuggle_markup_into_the_answer(settings):
    settings.JURISTID_PUBLIC_ORIGIN = ORIGIN
    (paragraph,) = present.answer_html(f'{ORIGIN}/teemad/"onmouseover=alert(1)')
    # The address ends at the quote; the rest is text, escaped.
    assert paragraph == '<a href="/teemad/">ava link</a>&quot;onmouseover=alert(1)'


@pytest.mark.django_db
def test_a_link_column_shows_named_links_and_the_page_has_the_waiting_card(client, on):
    on.JURISTID_PUBLIC_ORIGIN = ORIGIN
    user = factories.UserFactory()
    _allow(user)
    client.force_login(user)
    table = {
        **TABLE,
        "keys": ["ref", "link"],
        "headers": ["Viide", "Link"],
        "rows": [["2026_169", TEEMA], ["2026_241", DOCS], ["2026_1", None]],
        "chart": None,
    }
    question = _answered(user, card={"answer": f"Vaata ({TEEMA}).", "tables": [table]})
    html = client.get(
        reverse("stats_chat:ask") + f"?vestlus={question.conversation}"
    ).content.decode()
    assert '<td><a href="/teemad/01a1a2d6-2370-778a-aee8-149bc728a2da/">Ava teema</a></td>' in html
    assert ">Ava dokumendid</a></td>" in html
    assert "<td>Määramata</td>" in html
    assert ORIGIN not in html
    assert 'Vaata (<a href="/teemad/01a1a2d6-2370-778a-aee8-149bc728a2da/">ava teema</a>).' in html
    assert "data-kusi-waiting hidden" in html and "Koostan vastust" in html
    assert "data-kusi-form" in html and "js/stats-chat" in html
