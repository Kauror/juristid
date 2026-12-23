"""What `Kõik muudatused` says about links, the timeline, removed rows and deadlines.

Owner, 22.12.2026 (UI test P4-003, P4-012, P3-013, P2-023).
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent
from app.matters.change_lines import word_for_reader
from app.matters.entry_services import add_entry
from app.matters.models import Matter
from app.matters.procedural_development_services import set_timeline_steps
from app.matters.removal import remove_matter_record
from app.related_materials.services import link_related_matters, unlink_related_matters
from tests import factories

pytestmark = pytest.mark.django_db


def _page(client, matter, user) -> str:
    client.force_login(user)
    response = client.get(reverse("matters:matter_changes", kwargs={"pk": matter.pk}))
    assert response.status_code == 200
    return response.content.decode()


def test_linking_and_unlinking_are_named(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    other = factories.MatterFactory(owner=specialist, title="Teine eelnõu")
    link_related_matters(matter=matter, other=other, actor=specialist)
    unlink_related_matters(matter=matter, other=other, actor=specialist)

    page = _page(client, matter, specialist)

    assert "Seotud teema lisatud" in page
    assert "Seotud teema eemaldatud" in page
    assert page.count("Teine eelnõu") == 2


def test_a_link_to_a_teema_the_reader_may_not_open_is_not_named(specialist, monkeypatch):
    matter = factories.MatterFactory(owner=specialist)
    other = factories.MatterFactory(owner=specialist, title="Teine eelnõu")
    link_related_matters(matter=matter, other=other, actor=specialist)
    row = ChangeEvent.objects.get(matter=matter, event_type=ChangeEventType.MATTER_RELATION_ADDED)
    monkeypatch.setattr(
        type(Matter.objects.all()), "visible_to", lambda queryset, user: queryset.none()
    )

    word_for_reader([row], specialist)

    assert (row.label, row.summary) == ("Seotud teema lisatud", "")


def test_a_timeline_edit_is_named_in_the_pages_words(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    set_timeline_steps(
        matter=matter,
        steps=[("valitsus", True, None, "")],
        added=[(None, "Oma samm", timezone.localdate(), "EXACT", "algus", False)],
        actor=specialist,
    )

    page = _page(client, matter, specialist)

    assert "Menetluse kulgu muudetud" in page
    assert "Valitsuses, Oma samm (lisatud)" in page


def test_a_removed_and_an_edited_entry_say_which(client, specialist):
    from app.matters.entry_services import edit_entry

    matter = factories.MatterFactory(owner=specialist)
    entry = add_entry(matter=matter, body="<p>Kohtumine ministeeriumis</p>", author=specialist)
    edit_entry(entry=entry, body="<p>Kohtumine Riigikogus</p>", actor=specialist)
    remove_matter_record(
        matter_id=matter.pk, kind_key="sissekanne", record_id=entry.pk, actor=specialist
    )

    events = {
        row.event_type: row.summary
        for row in ChangeEvent.objects.filter(matter=matter)
        if row.event_type in (ChangeEventType.ENTRY_EDITED, ChangeEventType.ENTRY_REMOVED)
    }

    assert events == {
        ChangeEventType.ENTRY_EDITED: "Kohtumine Riigikogus",
        ChangeEventType.ENTRY_REMOVED: "Kohtumine Riigikogus",
    }


def test_a_moved_deadline_reads_as_changed(client, specialist):
    matter = factories.MatterFactory(owner=specialist)
    day = timezone.localdate() + timedelta(days=10)
    ChangeEvent.objects.create(
        matter=matter,
        actor=specialist,
        event_type=ChangeEventType.RESPONSE_DEADLINE_ENDED,
        summary="x",
        payload={
            "deadline": day.isoformat(),
            "next_deadline": (day + timedelta(days=3)).isoformat(),
            "outcome": "MOVED",
        },
    )

    page = _page(client, matter, specialist)

    assert "Arvamuse tähtaeg muudetud" in page
    assert "Arvamuse tähtaeg lõppes" not in page
