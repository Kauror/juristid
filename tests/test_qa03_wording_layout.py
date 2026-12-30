"""QA-03 B7 + B8: layout and Estonian wording, each against its finding.

- F-02: «1 teema», «1 vaste» — the singular when the count is one.
- F-03: a closed row's «Puudub — teema on suletud» and «Määra» are quiet.
- F-04: a Teema from OneNote says «Imporditud …», not «Teema loodud»; one from the
  register has no such row (owner, 28.12.2026).
- F-05 / R23-01: a well-formed day that does not exist says why.
- F-08: the closed banner names the work status the badge shows.
- R6-02: a refused edit lists only values a reader can tell apart.
- R12-02: the evidence card after a new version says it shows that version.
- R15-05: the sent-opinion CSV writes the owner's full name.
- R6-04: the restarted follow-up block takes the zone's gutter.
- F-14, F-16: the CSS that keeps the file line clipped and label+value paired.

Every record is synthetic.
"""

from __future__ import annotations

import csv
import io
import pathlib
from datetime import date

import pytest
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.services import record_change_event
from app.core.dates import impossible_date_message
from app.core.widgets import EstonianDateField
from app.matters.enums import MatterOrigin
from app.matters.matter_create_services import create_matter
from app.matters.matter_edit_forms import matter_edit_conflict_changes
from app.matters.models import Matter
from app.matters.timeline import matter_timeline
from app.taxonomy.models import PolicyArea
from tests import factories
from tests.test_arvamused_under_teemad import sent_submission

pytestmark = pytest.mark.django_db

ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    ("typed", "said"),
    [
        ("31.11.2026", "Sellist kuupäeva ei ole: novembris on 30 päeva."),
        ("29.2.2027", "2027. aasta ei ole liigaasta: veebruaris on 28 päeva."),
        ("12.13.2026", "Kuud 13 ei ole: kuu on 1–12."),
        ("2026-04-31", "Sellist kuupäeva ei ole: aprillis on 30 päeva."),
        ("29.2.2028", None),
        ("7/9/2026", None),
        ("", None),
    ],
)
def test_an_impossible_day_says_why(typed, said):
    assert impossible_date_message(typed) == said


def test_the_date_box_refuses_an_impossible_day_with_its_reason():
    field = EstonianDateField(required=False)

    with pytest.raises(Exception) as refused:
        field.clean("31.11.2026")

    assert "novembris on 30 päeva" in str(refused.value)
    with pytest.raises(Exception) as malformed:
        field.clean("31-11")
    assert "Kirjuta kuupäev kujul 7.9.2026." in str(malformed.value)


def test_one_teema_is_singular(client, specialist):
    factories.MatterFactory(owner=specialist, title="Ainulaadne kirjeldus")
    client.force_login(specialist)

    html = client.get(reverse("matters:matter_list"), {"q": "Ainulaadne"}).content.decode()

    assert "<strong>1</strong> teema otsingule" in html
    assert "<strong>1</strong> teemat" not in html


def test_a_closed_row_is_quiet(client, department_head):
    matter = factories.MatterFactory(title="Suletud ajalugu", owner=None)
    Matter.objects.filter(pk=matter.pk).update(
        is_open=False, record_mode="ARCHIVE", closed_at=timezone.now()
    )
    client.force_login(department_head)

    html = client.get(reverse("matters:matter_list"), {"olek": "suletud"}).content.decode()

    assert "table__missing table__missing--settled" in html


def _creation_rows(origin, user) -> list[str]:
    matter = create_matter(
        title="Mereteenistuse seadus",
        origin=origin,
        assign_reference=False,
        provenance={"source": "TEST_FIXTURE"},
    )
    items, _ = matter_timeline(matter=matter, user=user)
    return [i.milestone.what for i in items if i.milestone]


def test_the_register_import_is_not_a_row(department_head):
    """Owner, 28.12.2026: «we do not need to show the import from registry»."""
    assert _creation_rows(MatterOrigin.LEGACY_IMPORT, department_head) == []


def test_a_teema_from_onenote_says_imported(department_head):
    assert _creation_rows(MatterOrigin.LEGACY_ONENOTE, department_head) == [
        "Imporditud OneNote'ist"
    ]


def test_a_creation_event_with_no_origin_keeps_its_row(department_head):
    """An absent `origin` is not the register's."""
    matter = factories.MatterFactory(owner=department_head)
    record_change_event(
        event_type=ChangeEventType.MATTER_CREATED, matter=matter, actor=department_head
    )

    items, _ = matter_timeline(matter=matter, user=department_head)

    assert "Teema loodud" in [i.milestone.what for i in items if i.milestone]


def test_a_native_teema_still_says_created(department_head):
    matter = create_matter(title="Oma teema", actor=department_head)

    items, _ = matter_timeline(matter=matter, user=department_head)

    assert "Teema loodud" in [i.milestone.what for i in items if i.milestone]


def test_the_closed_banner_leaves_the_work_status_to_the_badge(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    Matter.objects.filter(pk=matter.pk).update(
        is_open=False, record_mode="ARCHIVE", closed_at=timezone.now()
    )
    matter.refresh_from_db()
    client.force_login(specialist)

    html = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()

    at = html.index("Teema on suletud.")
    assert "Töö olek:" not in html[at : at + 1200]


def test_a_conflict_lists_only_real_differences(specialist):
    area = PolicyArea.objects.first() or factories.PolicyAreaFactory()
    matter = factories.MatterFactory(owner=specialist, title="Sama pealkiri", brief_summary="")
    matter.policy_areas.set([area])

    changes = matter_edit_conflict_changes(
        current=matter,
        submitted={
            "title": "Uus pealkiri",
            "owner": specialist,
            "brief_summary": "\r\n",
            "policy_areas": PolicyArea.objects.filter(pk=area.pk),
        },
    )

    assert [change["label"] for change in changes] == ["Pealkiri"]


def test_the_evidence_card_names_a_later_version(client, specialist, capture_evidence):
    from app.documents.services import add_evidence_version

    matter = factories.MatterFactory(owner=specialist)
    first = capture_evidence(matter, b"%PDF-1.4 one", "seletuskiri.pdf", "application/pdf")
    add_evidence_version(
        document=first.document,
        content=b"%PDF-1.4 two",
        original_filename="seletuskiri-v2.pdf",
        mime_type="application/pdf",
    )
    client.force_login(specialist)

    html = client.get(
        reverse("documents:document_panel", kwargs={"pk": first.document_id})
    ).content.decode()

    assert "Versioon 2 / 2" in html
    assert "<dt>Versioon</dt><dd>2 / 2</dd>" in html


def test_the_sent_opinion_export_writes_the_full_name(client, department_head, capture_evidence):
    owner = factories.UserFactory(display_name="Marko Näidismees")
    matter = factories.MatterFactory(owner=owner)
    evidence = capture_evidence(matter, b"%PDF-1.4 s", "a.pdf", "application/pdf")
    sent_submission(matter, evidence=evidence, title="Arvamus")
    client.force_login(department_head)

    response = client.get(
        reverse("reporting:export", kwargs={"slug": "saadetud-arvamused"}),
        {"periood": str(date.today().year)},
    )
    content = b"".join(response.streaming_content).decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(content), delimiter=";"))

    assert rows[1][3] == "Marko Näidismees"


def test_layout_rules_are_in_the_stylesheet():
    css = (ROOT / "static/css/app.css").read_text(encoding="utf-8")
    template = (ROOT / "templates/matters/partials/follow_up_restart.html").read_text(
        encoding="utf-8"
    )

    # F-16: label+value track pairs; F-14: the sent row clips its hidden labels
    # (the file line became the row's file button on 2026-12-16).
    assert "minmax(9rem, 0.6fr) minmax(12rem, 1fr)" in css
    assert ".submission {\n  position: relative;" in css
    # R6-04: the restarted follow-up block has the zone's gutter.
    assert "curact__planned--zone" in template and "curact__planned--zone" in css
