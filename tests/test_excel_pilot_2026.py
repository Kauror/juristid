"""Three checks that outlived the 2026 Excel operational pilot (docs/adr/0148).

The pilot import (`excel_pilot_2026`) was removed on 23.12.2026 with the rest of
the Excel register import and cutover code (tag `excel-register-import-last`).
What stays here is not about the pilot: the department's status labels, the
send-evidence rule and that nothing in `app.legacy_import` schedules follow-ups.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from app.legacy_import.register_semantics import is_terminal_status
from app.submissions.enums import SentAtPrecision, SubmissionStatus
from app.submissions.models import Submission
from app.workflow.enums import Disposition
from app.workflow.models import resolve_legacy_status
from tests import factories
from tests.refusals import refused


@pytest.fixture
def world(db):
    mari = factories.UserFactory(upn="mari@example.invalid", display_name="Mari Näidis")
    jaan = factories.UserFactory(upn="jaan@example.invalid", display_name="Jaan Näidis")
    for name in (
        "Rahandusministeerium",
        "Kliimaministeerium",
        "Riigikogu majanduskomisjon",
        "Riigikogu põhiseaduskomisjon",
    ):
        factories.OrganisationFactory(name=name)
    return {"mari": mari, "jaan": jaan}


@pytest.mark.django_db
def test_the_departments_current_status_labels_resolve():
    expected = {
        "jõustumise ootel": "awaiting_entry",
        "Eesti seisukoht koostamisel": "estonian_eu_position",
        "ELi õiguse ülevõtmise ootel": "awaiting_transposition",
        "rohkem ei tegele": "monitoring_stopped",
    }
    for label, key in expected.items():
        mapping = resolve_legacy_status(label)
        assert mapping is not None and mapping.stage is not None, label
        assert mapping.stage.key == key
    assert is_terminal_status("rohkem ei tegele")
    assert is_terminal_status("Rohkem ei tegele ")
    historical = resolve_legacy_status("rohkem pole tegevusi plaanis")
    assert historical.stage is None and historical.disposition == Disposition.MONITORING_STOPPED


def test_the_send_evidence_rule_is_unchanged(world):
    matter = factories.MatterFactory()
    with pytest.raises(IntegrityError), transaction.atomic():
        Submission.objects.create(
            matter=matter, title="Tõendita", status=SubmissionStatus.SENT, sent_at=timezone.now()
        )
    from app.documents.services import add_evidence_version, create_document
    from app.submissions.services import register_sent_opinion

    document = create_document(matter=matter, title="Fail")
    version = add_evidence_version(
        document=document,
        content=b"%PDF-1.4 x",
        original_filename="x.pdf",
        mime_type="application/pdf",
    )
    with refused("Saatmise registreerimiseks on vaja vähemalt üht adressaati."):
        register_sent_opinion(
            document=document,
            version=version,
            title="Fail",
            recipients=[],
            sent_at=timezone.now(),
            sent_at_precision=SentAtPrecision.DATE,
        )


def test_the_generic_importers_still_schedule_no_follow_up():
    """Nothing in `app.legacy_import` reaches the follow-up scheduler."""
    root = Path(__file__).resolve().parents[1] / "app" / "legacy_import"
    callers = sorted(
        path.name
        for path in root.rglob("*.py")
        if "schedule_first_check" in path.read_text(encoding="utf-8")
        or "schedule_follow_up_of" in path.read_text(encoding="utf-8")
    )
    assert callers == []
