"""R7-01: a Teema with corrected entries can be deleted permanently (r107).

The owner reversed the restriction in docs/adr/0096 §4.4 that refused deletion
when an `Entry` had an immutable `EntryRevision` history. What now remains after
the deletion, precisely:

* the `Matter` tombstone (title «Kustutatud teema», summaries blank) and its
  `ChangeEvent` audit trail — as before;
* every `EntryRevision` of the deleted Teema, untouched (append-only);
* the `Entry` rows those revisions hang off, **scrubbed and removed** — body
  «Kustutatud kirje», no link, no organisation, no author, `removed_at` set — so
  they are outside every `visible_to` read.

Everything else of the Teema is deleted exactly as before. Synthetic data only.
"""

from __future__ import annotations

import pytest
from django.utils import timezone

from app.audit.enums import ChangeEventType
from app.audit.models import ChangeEvent, SecurityAuditEvent
from app.documents.models import Document
from app.matters.deletion import (
    BLOCKED_BY_LEGAL_HOLD,
    ENTRY_ANCHOR_BODY,
    delete_matter,
    deletion_may_be_offered,
    plan_matter_deletion,
)
from app.matters.entry_services import add_entry, edit_entry
from app.matters.models import Entry, EntryRevision, Matter
from app.search.models import SearchDocument
from tests import factories
from tests.refusals import refused

pytestmark = pytest.mark.django_db


@pytest.fixture
def teema(specialist):
    matter = factories.MatterFactory(owner=specialist, title="R107 sünteetiline teema")
    corrected = add_entry(matter=matter, body="Esimene märge", author=specialist)
    for n in range(3):
        edit_entry(entry=corrected, body=f"Parandus {n}", actor=specialist)
    untouched = add_entry(matter=matter, body="Puutumata märge", author=specialist)
    removed = add_entry(matter=matter, body="Eemaldatav märge", author=specialist)
    Entry.objects.filter(pk=removed.pk).update(removed_at=timezone.now())
    return matter, corrected, untouched, removed


def test_repeatedly_corrected_entries_do_not_block_and_the_offer_is_made(teema):
    matter, *_ = teema
    plan = plan_matter_deletion(matter)
    assert not plan.is_blocked
    assert plan.anchored_entries == 1
    assert deletion_may_be_offered(matter) is True


def test_the_revisions_stay_and_the_anchor_cannot_pass_for_a_live_record(teema, specialist):
    matter, corrected, untouched, removed = teema
    before = list(
        EntryRevision.objects.filter(entry=corrected)
        .order_by("revision_number")
        .values_list("revision_number", "body")
    )
    assert len(before) == 3

    delete_matter(matter=matter, actor=specialist)

    # Immutable history preserved, byte for byte.
    after = list(
        EntryRevision.objects.filter(entry=corrected)
        .order_by("revision_number")
        .values_list("revision_number", "body")
    )
    assert after == before

    # The anchor is scrubbed and removed; the uncorrected entries are really gone.
    anchor = Entry._base_manager.get(pk=corrected.pk)
    assert anchor.body == ENTRY_ANCHOR_BODY
    assert anchor.url == "" and anchor.organisation_id is None and anchor.author_id is None
    assert anchor.removed_at is not None
    assert not Entry._base_manager.filter(pk__in=[untouched.pk, removed.pk]).exists()

    # Nothing reads it as a live record.
    assert not Entry.objects.visible_to(None).filter(matter_id=matter.pk).exists()
    assert not Entry.objects.live().filter(matter_id=matter.pk).exists()
    assert not Matter.objects.filter(pk=matter.pk).exists()
    assert not SearchDocument.objects.filter(matter_id=matter.pk).exists()

    # The audit trail is intact and records the anchor honestly.
    assert ChangeEvent.objects.filter(matter_id=matter.pk).exists()
    event = ChangeEvent.objects.get(matter_id=matter.pk, event_type=ChangeEventType.MATTER_DELETED)
    assert event.payload["counts"]["entries_kept_as_anchor"] == 1
    assert SecurityAuditEvent.objects.filter(detail__counts__entries_kept_as_anchor=1).exists()


def test_a_second_delete_is_still_a_no_op(teema, specialist):
    matter, *_ = teema
    delete_matter(matter=matter, actor=specialist)
    delete_matter(matter=matter, actor=specialist)
    assert (
        ChangeEvent.objects.filter(
            matter_id=matter.pk, event_type=ChangeEventType.MATTER_DELETED
        ).count()
        == 1
    )


def test_a_legal_hold_still_refuses_even_with_corrected_entries(teema, specialist):
    matter, *_ = teema
    document = factories.DocumentFactory(matter=matter)
    Document.objects.filter(pk=document.pk).update(legal_hold=True)

    plan = plan_matter_deletion(matter)
    assert BLOCKED_BY_LEGAL_HOLD in {blocker.code for blocker in plan.blockers}
    with refused("säilitamiskohustus"):
        delete_matter(matter=matter, actor=specialist)
    assert Matter.objects.filter(pk=matter.pk).exists()
    assert Entry.objects.live().filter(matter_id=matter.pk).count() == 2


def test_unrelated_teemad_and_their_corrected_entries_are_untouched(teema, specialist):
    matter, *_ = teema
    other = factories.MatterFactory(owner=specialist)
    other_entry = add_entry(matter=other, body="Teise teema märge", author=specialist)
    edit_entry(entry=other_entry, body="Teise teema parandus", actor=specialist)

    delete_matter(matter=matter, actor=specialist)

    kept = Entry.objects.live().get(pk=other_entry.pk)
    assert kept.body == "Teise teema parandus"
    assert EntryRevision.objects.filter(entry=other_entry).count() == 1
    assert Matter.objects.filter(pk=other.pk).exists()
