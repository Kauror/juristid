"""QA-02 / QA01-N1: Statistika counts each lawyer as a person, never as a first name.

ADR 0223 (with the 2026-11-30 amendment) is unchanged: Statistika credits a sent
opinion to the Teema's *current* owner. What QA-02 changes is who "the owner" is
in the arithmetic — the user's stable id (`MatterFacts.owner_key`), not the
first word of the display name. These tests assert exact opinion records
(`OpinionFact.record_id`), not labels or totals.

Every record here is synthetic.
"""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.reporting import opinion_stats, opinions
from app.reporting.opinions import NO_OWNER_KEY
from tests import factories
from tests.follow_ups import day, send_koja_arvamus

pytestmark = pytest.mark.django_db


@pytest.fixture
def head(db):
    return factories.DepartmentHeadFactory(display_name="Sünteetiline Juhataja")


@pytest.fixture
def recipients(db):
    return [factories.OrganisationFactory(name="Sünteetiline ministeerium")]


def _send(owner, recipients, sent_on, title):
    matter = factories.MatterFactory(owner=owner, title=title)
    record = send_koja_arvamus(matter, owner, recipients, sent_on)
    return matter, f"submission:{record.pk}"


def _summary(head, start, end):
    matters = opinions.matter_facts(head)
    facts = opinions.opinion_facts(head, matters)
    period = opinion_stats.custom_period(start, end)
    found = opinion_stats.summary(
        facts, list(matters.values()), opinions.matter_deadlines(head, matters), period
    )
    return found, matters, facts


def _row(found, key):
    return next(row for row in found.owners if row.key == key)


def _drill(client, head, start, end, jurist):
    client.force_login(head)
    response = client.get(
        reverse("reporting:opinion_rows"),
        {"periood": "vali", "alates": start.isoformat(), "kuni": end.isoformat(), "jurist": jurist},
    )
    assert response.status_code == 200
    return response, sorted(fact.record_id for fact in response.context["rows"])


def test_two_people_with_one_first_name_are_two_rows_with_their_own_records(
    client, head, recipients
):
    first = factories.UserFactory(display_name="Sandra Esimene", upn="sandra.esimene@ex.invalid")
    second = factories.UserFactory(display_name="Sandra Teine", upn="sandra.teine@ex.invalid")
    _, a1 = _send(first, recipients, day(-1), "Esimese teema 1")
    _, a2 = _send(first, recipients, day(-2), "Esimese teema 2")
    _, b1 = _send(second, recipients, day(-1), "Teise teema")

    found, _, _ = _summary(head, day(-5), day(0))

    rows = {row.key: (row.owner, row.count) for row in found.owners}
    assert rows[f"u:{first.pk}"] == ("Sandra Esimene", 2)
    assert rows[f"u:{second.pk}"] == ("Sandra Teine", 1)
    assert found.sent == 3  # the department-wide total is unchanged
    _, mine = _drill(client, head, day(-5), day(0), f"u:{first.pk}")
    _, hers = _drill(client, head, day(-5), day(0), f"u:{second.pk}")
    assert mine == sorted([a1, a2])
    assert hers == [b1]


def test_two_people_with_one_full_name_stay_two_people(client, head, recipients):
    one = factories.UserFactory(display_name="Mari Tamm", upn="mari.tamm@ex.invalid")
    two = factories.UserFactory(display_name="Mari Tamm", upn="mari.tamm2@ex.invalid")
    _, a = _send(one, recipients, day(-1), "Üks")
    _, b = _send(two, recipients, day(-1), "Kaks")

    found, _, _ = _summary(head, day(-5), day(0))

    labels = {row.key: row.owner for row in found.owners}
    assert labels[f"u:{one.pk}"] == "Mari Tamm (mari.tamm)"
    assert labels[f"u:{two.pk}"] == "Mari Tamm (mari.tamm2)"
    assert _drill(client, head, day(-5), day(0), f"u:{one.pk}")[1] == [a]
    assert _drill(client, head, day(-5), day(0), f"u:{two.pk}")[1] == [b]


def test_the_comparison_period_is_counted_per_person_too(head, recipients):
    first = factories.UserFactory(display_name="Sandra Esimene")
    second = factories.UserFactory(display_name="Sandra Teine")
    _send(first, recipients, day(-1), "Nüüd 1")
    _send(second, recipients, day(-12), "Enne 1")
    _send(second, recipients, day(-13), "Enne 2")

    found, _, _ = _summary(head, day(-9), day(0))  # previous period: day(-19)..day(-10)

    assert (_row(found, f"u:{first.pk}").count, _row(found, f"u:{first.pk}").previous) == (1, 0)
    assert all(row.key != f"u:{second.pk}" for row in found.owners)  # 0 now: no row
    assert found.sent_before == 2


def test_a_hand_over_between_the_two_moves_the_record_to_the_new_owner(client, head, recipients):
    first = factories.UserFactory(display_name="Sandra Esimene")
    second = factories.UserFactory(display_name="Sandra Teine")
    matter, moved = _send(first, recipients, day(-1), "Üle antud")
    _, stays = _send(second, recipients, day(-1), "Jääb")

    matter.owner = second
    matter.save(update_fields=["owner"])

    found, _, _ = _summary(head, day(-5), day(0))
    assert [row.key for row in found.owners] == [f"u:{second.pk}"]
    assert _drill(client, head, day(-5), day(0), f"u:{second.pk}")[1] == sorted([moved, stays])
    assert _drill(client, head, day(-5), day(0), f"u:{first.pk}")[0].context["rows"] == []


def test_a_renamed_person_is_the_same_statistical_person(client, head, recipients):
    person = factories.UserFactory(display_name="Sandra Vanaperekond")
    _, before = _send(person, recipients, day(-1), "Enne nimemuutust")

    person.display_name = "Sandra Uusperekond"
    person.save(update_fields=["display_name"])
    _, after = _send(person, recipients, day(-1), "Pärast nimemuutust")

    found, _, _ = _summary(head, day(-5), day(0))
    assert [(row.key, row.owner, row.count) for row in found.owners] == [
        (f"u:{person.pk}", "Sandra", 2)
    ]
    assert _drill(client, head, day(-5), day(0), f"u:{person.pk}")[1] == sorted([before, after])


def test_a_switched_off_owner_is_still_counted_as_that_person(client, head, recipients):
    active = factories.UserFactory(display_name="Sandra Esimene")
    gone = factories.UserFactory(display_name="Sandra Lahkunu")
    _, kept = _send(gone, recipients, day(-1), "Lahkunu teema")
    _send(active, recipients, day(-1), "Aktiivse teema")
    gone.is_active = False
    gone.save(update_fields=["is_active"])

    found, _, _ = _summary(head, day(-5), day(0))
    assert (_row(found, f"u:{gone.pk}").owner, _row(found, f"u:{gone.pk}").count) == (
        "Sandra Lahkunu",
        1,
    )
    assert _drill(client, head, day(-5), day(0), f"u:{gone.pk}")[1] == [kept]


def test_unassigned_and_unresolved_former_owners_keep_their_own_rows(client, head, recipients):
    sandra = factories.UserFactory(display_name="Sandra Esimene")
    _, own = _send(sandra, recipients, day(-1), "Sandra teema")
    nobody, unowned = _send(sandra, recipients, day(-1), "Vastutajata")
    nobody.owner = None
    nobody.save(update_fields=["owner"])
    former, old = _send(sandra, recipients, day(-1), "Endise teema")
    former.owner = None
    former.former_owner_name = "Sandra Lovable"
    former.save(update_fields=["owner", "former_owner_name"])

    found, _, _ = _summary(head, day(-5), day(0))

    rows = {row.key: (row.owner, row.count) for row in found.owners}
    assert rows == {
        f"u:{sandra.pk}": ("Sandra Esimene", 1),
        "n:sandra lovable": ("Sandra Lovable", 1),
        NO_OWNER_KEY: ("Määramata", 1),
    }
    # The former owner's name is never taken for the account with that first name.
    assert _drill(client, head, day(-5), day(0), "n:sandra lovable")[1] == [old]
    assert _drill(client, head, day(-5), day(0), NO_OWNER_KEY)[1] == [unowned]
    assert _drill(client, head, day(-5), day(0), f"u:{sandra.pk}")[1] == [own]


def test_an_older_first_name_link_is_followed_only_when_it_names_one_person(
    client, head, recipients
):
    first = factories.UserFactory(display_name="Sandra Esimene")
    second = factories.UserFactory(display_name="Sandra Teine")
    martin = factories.UserFactory(display_name="Martin Ainus")
    _send(first, recipients, day(-1), "S1")
    _send(second, recipients, day(-1), "S2")
    _, m = _send(martin, recipients, day(-1), "M")

    ambiguous, rows = _drill(client, head, day(-5), day(0), "Sandra")
    assert ambiguous.context["jurist"] == ""
    assert len(rows) == 3  # nobody guessed: the department's list, said so
    assert "vastab mitmele inimesele (Sandra Esimene, Sandra Teine)" in (ambiguous.content.decode())
    followed, rows = _drill(client, head, day(-5), day(0), "Martin")
    assert followed.context["jurist"] == f"u:{martin.pk}"
    assert rows == [m]


def test_the_dashboard_rows_link_to_their_persons_own_records(client, head, recipients):
    first = factories.UserFactory(display_name="Sandra Esimene")
    second = factories.UserFactory(display_name="Sandra Teine")
    _send(first, recipients, day(-1), "S1")
    _send(second, recipients, day(-1), "S2")
    client.force_login(head)

    response = client.get(
        reverse("reporting:dashboard"),
        {"periood": "vali", "alates": day(-5).isoformat(), "kuni": day(0).isoformat()},
    )

    links = {item["row"].key: item["url"] for item in response.context["owner_rows"]}
    assert f"jurist=u%3A{first.pk}" in links[f"u:{first.pk}"]
    assert f"jurist=u%3A{second.pk}" in links[f"u:{second.pk}"]
    body = response.content.decode()
    assert "Sandra Esimene" in body and "Sandra Teine" in body


def test_the_sent_opinions_csv_names_each_person_apart(client, head, recipients):
    first = factories.UserFactory(display_name="Sandra Esimene")
    second = factories.UserFactory(display_name="Sandra Teine")
    a, _ = _send(first, recipients, day(-1), "CSV esimene")
    b, _ = _send(second, recipients, day(-1), "CSV teine")
    client.force_login(head)

    response = client.get(reverse("reporting:export", args=["saadetud-arvamused"]))
    text = b"".join(response.streaming_content).decode("utf-8-sig")
    lines = [line.split(";") for line in text.strip().splitlines()]
    header, body = lines[0], lines[1:]
    owner = header.index("vastutaja")
    title = header.index("teema")
    by_title = {line[title]: line[owner] for line in body}
    assert by_title["CSV esimene"] == "Sandra Esimene"
    assert by_title["CSV teine"] == "Sandra Teine"
    assert {a.title, b.title} <= set(by_title)


def test_the_monthly_chart_keeps_the_two_people_apart(head, recipients):
    first = factories.UserFactory(display_name="Sandra Esimene")
    second = factories.UserFactory(display_name="Sandra Teine")
    today = day(0)
    _send(first, recipients, today, "K1")
    _send(first, recipients, today, "K2")
    _send(second, recipients, today, "K3")
    matters = opinions.matter_facts(head)
    facts = opinions.opinion_facts(head, matters)
    period = opinion_stats.custom_period(today.replace(day=1), today)

    bars, owners = opinion_stats.monthly(facts, period)

    assert owners == ["Sandra Esimene", "Sandra Teine"]
    assert {(s.key, s.count) for s in bars[-1].segments} == {
        (f"u:{first.pk}", 2),
        (f"u:{second.pk}", 1),
    }
