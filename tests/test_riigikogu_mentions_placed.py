"""A mention of koda stands with its own bill, or where unfollowed ones are read (ADR 0228)."""

from __future__ import annotations

import datetime as dt
import uuid as uuid_module
from typing import Any

import pytest

from app.riigikogu import protocols, selectors
from app.riigikogu.enums import MentionCategory
from app.riigikogu.models import Bill, CommitteeAgendaItem, StenogramMention
from tests.test_riigikogu_programme import (
    BILL,
    OTHER_BILL,
    api,  # noqa: F401  (the fixture)
    teema_on_bill,
)
from tests.test_riigikogu_protocol_access import _public

pytestmark = pytest.mark.django_db

DAY = dt.date(2026, 11, 20)
PROTOCOL = str(uuid_module.UUID(int=0xABD000))
FIRST, SECOND = (str(uuid_module.UUID(int=0xABE000 + n)) for n in range(2))
KODA = "Eesti Kaubandus-Tööstuskoda"


def _bill(uuid: str, mark: int, title: str) -> Bill:
    return Bill.objects.create(uuid=uuid, mark=mark, type_code="SE", membership=15, title=title)


def _item(uuid: str, bill: Bill) -> None:
    CommitteeAgendaItem.objects.create(
        uuid=uuid,
        committee="Majanduskomisjon",
        title=bill.title,
        sitting_at=dt.datetime(2026, 11, 20, 10, tzinfo=dt.UTC),
        bill=bill,
        bill_mark=f"{bill.mark} SE",
        first_seen_at=dt.datetime(2026, 11, 19, tzinfo=dt.UTC),
        last_seen_at=dt.datetime(2026, 11, 19, tzinfo=dt.UTC),
    )


def _read(api: Any, body: str) -> StenogramMention:  # noqa: F811
    _item(FIRST, _bill(BILL, 1082, "Äriseadustiku muutmise seadus"))
    _item(SECOND, _bill(OTHER_BILL, 990, "Pakendiseaduse muutmise seadus"))
    api.json["/api/events"] = [
        {
            "committeeSittings": [
                {
                    "committee": {"name": "Majanduskomisjon"},
                    "sittings": [
                        {
                            "agendaItems": [{"uuid": FIRST}, {"uuid": SECOND}],
                            "protocolDocuments": [{"uuid": PROTOCOL}],
                        }
                    ],
                }
            ]
        }
    ]
    _public(api, PROTOCOL, body=f"<html><body>{body}</body></html>".encode())
    protocols.read_recent(today=dt.date(2026, 11, 25))
    return StenogramMention.objects.get()


AGENDA = (
    "<p>Päevakord:</p><p>1. Äriseadustiku muutmise seadus (1082 SE)</p>"
    "<p>2. Pakendiseaduse muutmise seadus (990 SE)</p>"
)


@pytest.mark.parametrize(("place", "mark"), [(1, 1082), (2, 990)])
def test_a_mention_goes_to_the_bill_it_was_said_under(api, place, mark):  # noqa: F811
    said = {place: f"<p>Kutsutud: {KODA} esindaja</p>"}
    mention = _read(
        api,
        f"{AGENDA}<p>1. Äriseadustiku muutmise seadus (1082 SE)</p>{said.get(1, '')}"
        f"<p>2. Pakendiseaduse muutmise seadus (990 SE)</p>{said.get(2, '')}",
    )
    assert mention.bill.mark == mark
    assert mention.agenda_title == mention.bill.title


def test_a_mention_before_the_items_names_only_the_sitting(api):  # noqa: F811
    mention = _read(api, f"<p>Osalesid: {KODA} esindaja</p>{AGENDA}")
    assert mention.bill is not None  # still on a Teema's page, not lost
    assert (mention.agenda_title, mention.agenda_uuid) == ("", None)
    assert mention.sitting_title == "Majanduskomisjon istung"


def _speech(bill: Bill, key: str) -> StenogramMention:
    return StenogramMention.objects.create(
        key=key,
        sitting_on=DAY,
        quote=f"Kaubanduskoda toetab ({key})",
        category=MentionCategory.LEGISLATIVE,
        agenda_title=f"{bill.title} ({bill.mark} SE)",
        bill=bill,
    )


def test_a_speech_on_a_stored_bill_nobody_follows_is_shown(specialist):
    followed = _speech(_bill(BILL, 1082, "Äriseadustiku muutmise seadus"), "a")
    unfollowed = _speech(_bill(OTHER_BILL, 990, "Pakendiseaduse muutmise seadus"), "b")
    teema_on_bill(specialist)

    shown = selectors.plenary_mentions()

    assert followed not in shown
    assert shown == [unfollowed]
    assert shown[0].bill_mark == "990 SE"
