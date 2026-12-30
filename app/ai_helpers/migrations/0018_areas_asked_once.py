"""Every Valdkond suggestion that waits moves into one list (docs/adr/0283 §14).

What `classification.propose` does for a new answer of the AI helper, done once for the ones
already waiting; and the sender the title review names is put beside the Menetlusliik.
Teemad are not touched. Going back changes nothing: the earlier version reads these rows."""

from django.db import migrations


def gather(apps, schema_editor):
    Proposal = apps.get_model("ai_helpers", "ValdkondProposal")
    Change = apps.get_model("ai_helpers", "SuggestionChange")
    Question = apps.get_model("reporting", "ClassificationSuggestion")
    Areas = apps.get_model("matters", "Matter").policy_areas.through
    for proposal in Proposal.objects.filter(status="PENDING").select_related("matter"):
        row = Question.objects.filter(matter_id=proposal.matter_id).first()
        waits = row is not None and row.status == "PENDING"
        if waits and row.sender_id and proposal.track and not proposal.matter.track:
            proposal.sender_id = row.sender_id
            proposal.save(update_fields=["sender"])
        keys = list(proposal.policy_area_keys)
        if not keys or Areas.objects.filter(matter_id=proposal.matter_id).exists():
            continue
        if row is None:
            Question.objects.create(
                matter_id=proposal.matter_id,
                policy_area_keys=keys,
                ai_reason=proposal.reason,
                confidence=proposal.confidence,
                source="ai-abiline",
            )
            continue
        same = set(row.policy_area_keys) == set(keys)
        if waits:
            if not row.policy_area_keys:
                row.policy_area_keys = keys
            elif not same:
                row.other_area_keys = keys
        elif same or row.decided_by_id is None:
            continue
        else:
            Change.objects.create(
                kind="SENDER",
                item=row.pk,
                matter_id=proposal.matter_id,
                action="UNDO",
                actor_id=row.decided_by_id,
                before={
                    "status": row.status,
                    "areas": row.policy_area_keys,
                    "sender": str(row.sender_id or ""),
                    "decided_at": row.decided_at.isoformat() if row.decided_at else "",
                },
                after={"areas": keys, "by": "ai-abiline"},
            )
            row.policy_area_keys = keys
            row.confidence = proposal.confidence
            row.status = "PENDING"
            row.decided_by_id = None
            row.decided_at = None
        row.ai_reason = proposal.reason
        row.save()


class Migration(migrations.Migration):
    dependencies = [
        ("ai_helpers", "0017_sender_beside_the_track"),
        ("reporting", "0011_ai_areas_beside_the_title_ones"),
        ("matters", "0059_record_mode_origin_and_track_are_checked"),
    ]

    operations = [migrations.RunPython(gather, migrations.RunPython.noop)]
