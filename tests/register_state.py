"""Rows of `CurrentRegisterState`, made in tests from a synthetic register row.

The load that made them is gone (docs/adr/0021, amended 2026-12-27). The pages, the
statistics and the ChatGPT answers still read the table, so their tests need rows. A row
is read here from the raw cells of a source reference with the same functions the
application still reads the register's words with.

Every title, name and institution is invented (master specification 5.3, 23.5).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.utils import timezone

from app.legacy_import.current_state import CurrentRegisterState, RegisterCurrency
from app.legacy_import.dates import parse_date
from app.legacy_import.models import MatterSourceReference
from app.legacy_import.register_semantics import (
    addressee_cardinality,
    opinion_sent_state,
    parse_member_count,
)
from app.legacy_import.source_cells import contracts_by_sheet, source_cell
from app.matters.enums import RecordMode
from app.matters.matter_create_services import create_imported_matter
from app.matters.models import Matter
from app.workflow.enums import Disposition
from tests.synthetic_portfolio import (
    CURRENT_YEAR,
    People,
    Register,
    add_source_reference,
    build_people,
    build_register,
)

DRAFTING = "Sünteetiline pakendieelnõu, arvamus koostamisel"
SENT = "Sünteetiline energiaeelnõu, arvamus saadetud"
#: Sent, and the register said so in words rather than as a date.
SENT_IN_WORDS = "Sünteetiline kaubanduseelnõu, VÄLJA kuupäevata"
WORDS = "saadetud e-postiga"
FINISHED = "Sünteetiline jõustunud akt"
CLOSED_HERE = "Sünteetiline tegelikult suletud teema"


def write_register_state(
    reference: MatterSourceReference,
    *,
    currency: str = RegisterCurrency.CURRENT,
    continues_under: str = "",
) -> CurrentRegisterState:
    """The one state row of a Matter, read from ``reference``'s cells."""
    contracts = contracts_by_sheet()

    def cell(name: str) -> str:
        return (source_cell(reference, contracts, name) or "").strip()

    sent_raw = cell("opinion_sent_date")
    sent = parse_date(sent_raw, raw=sent_raw).value
    CurrentRegisterState.objects.filter(matter=reference.matter).delete()
    return CurrentRegisterState.objects.create(
        matter=reference.matter,
        source_reference=reference,
        source_snapshot_sha256=reference.source_snapshot_sha256,
        source_sheet=reference.source_sheet,
        source_row_number=reference.source_row_number,
        currency=currency,
        status_label=cell("legacy_status"),
        opinion_sent_recorded=bool(sent_raw),
        opinion_sent_date=sent,
        opinion_sent_state=opinion_sent_state(sent_raw, parsed_date=sent),
        next_action_text=cell("next_action_text"),
        owner_raw=cell("owner_name"),
        addressee_raw=cell("addressee_organisation"),
        addressee_cardinality=addressee_cardinality(cell("addressee_organisation")),
        legal_instrument_raw=cell("legal_instrument"),
        member_feedback_responded=parse_member_count(cell("member_feedback_responded")),
        member_feedback_requested=parse_member_count(cell("member_feedback_requested")),
        continues_under_reference=continues_under,
        observed_at=timezone.now(),
    )


def register_teema(
    register: Register,
    title: str,
    *,
    number: int,
    record_mode: str = RecordMode.FULL,
    currency: str = RegisterCurrency.CURRENT,
    continues_under: str = "",
    **cells: str,
) -> Matter:
    """One imported Matter, its register row and its state row."""
    matter = create_imported_matter(
        title=title,
        reference_year=CURRENT_YEAR,
        reference_number=number,
        record_mode=record_mode,
    )
    cells.setdefault("status_cell", "kooskõlastusringil")
    reference = add_source_reference(register, matter, **cells)
    write_register_state(reference, currency=currency, continues_under=continues_under)
    return matter


@dataclass
class RegisterWorld:
    people: People
    register: Register
    matters: dict[str, Matter] = field(default_factory=dict)

    def __getitem__(self, title: str) -> Matter:
        return self.matters[title]


def register_world() -> RegisterWorld:
    """Current work being drafted and sent, finished work, and one closed by a person."""
    people = build_people()
    register = build_register(people)
    world = RegisterWorld(people, register)
    world.matters[DRAFTING] = register_teema(register, DRAFTING, number=1)
    world.matters[SENT] = register_teema(
        register, SENT, number=2, status_cell="Riigikogus", opinion_sent_cell="14.05.2026"
    )
    world.matters[SENT_IN_WORDS] = register_teema(
        register, SENT_IN_WORDS, number=3, opinion_sent_cell=WORDS
    )

    finished = register_teema(
        register,
        FINISHED,
        number=4,
        record_mode=RecordMode.ARCHIVE,
        currency=RegisterCurrency.RETIRED,
        status_cell="jõustunud",
    )
    finished.is_open = False
    finished.save(update_fields=["is_open", "updated_at"])
    world.matters[FINISHED] = finished

    closed = register_teema(register, CLOSED_HERE, number=5)
    closed.is_open = False
    closed.disposition = Disposition.MONITORING_STOPPED
    closed.closed_at = timezone.now()
    closed.save(update_fields=["is_open", "disposition", "closed_at", "updated_at"])
    world.matters[CLOSED_HERE] = closed
    return world
