"""One narrow change the guards on proposals and approvals now let through.

When a Teema has been deleted for good, what an AI client proposed about it keeps that
Teema's text. The two guards refuse every change, so nothing could empty it. They now
let through one update, and check it themselves whatever role writes:

* only the text columns change, and each of them becomes the empty object;
* every other column stays exactly as it was;
* the Teema the row is about has been permanently deleted (`matters_matter.deleted_at`);
* for a proposal, its status is already final.

Everything else is refused as before, and a DELETE always is. No row and no column
changes here. The reverse puts the earlier guards back.
"""

import importlib

from django.db import migrations

_earlier = importlib.import_module("app.mcp_writes.migrations.0002_trusted_approval_and_budgets")

#: The Teema a proposal is about: its target, or the one its «create» made.
TEEMA_DELETED = """
CREATE FUNCTION mcp_writes_teema_deleted(target uuid, result jsonb) RETURNS boolean AS $body$
    SELECT EXISTS (
        SELECT 1 FROM matters_matter
        WHERE id::text = COALESCE(target::text, result->>'matter_id')
          AND deleted_at IS NOT NULL
    );
$body$ LANGUAGE sql STABLE;
"""

_PROPOSAL_TEXT = "ARRAY['arguments','canonical_arguments','state','preview','result']"
_APPROVAL_TEXT = "ARRAY['canonical_arguments','state','preview']"

EMPTYING_A_PROPOSAL = f"""
    IF NEW.arguments = '{{}}'::jsonb
       AND NEW.canonical_arguments = '{{}}'::jsonb
       AND NEW.state = '{{}}'::jsonb
       AND NEW.preview = '{{}}'::jsonb
       AND NEW.result = '{{}}'::jsonb
       AND OLD.status IN ('EXECUTED', 'DECLINED', 'EXPIRED', 'FAILED', 'STALE')
       AND to_jsonb(NEW) - {_PROPOSAL_TEXT} = to_jsonb(OLD) - {_PROPOSAL_TEXT} THEN
        IF mcp_writes_teema_deleted(OLD.target_matter_id, OLD.result) THEN
            RETURN NEW;
        END IF;
    END IF;
"""

_BEFORE = "    IF NEW.id IS DISTINCT FROM OLD.id\n"
_FUNCTION = _earlier.UPDATE_GUARD.split("CREATE TRIGGER", 1)[0]
PROPOSAL_GUARD = _FUNCTION.replace(_BEFORE, EMPTYING_A_PROPOSAL + _BEFORE, 1)

APPROVAL_GUARD = f"""
CREATE FUNCTION mcp_writes_approval_guard() RETURNS trigger AS $body$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.canonical_arguments = '{{}}'::jsonb
           AND NEW.state = '{{}}'::jsonb
           AND NEW.preview = '{{}}'::jsonb
           AND to_jsonb(NEW) - {_APPROVAL_TEXT} = to_jsonb(OLD) - {_APPROVAL_TEXT} THEN
            IF EXISTS (
                SELECT 1 FROM mcp_writes_mcpwriteproposal p
                WHERE p.id = OLD.proposal_id
                  AND mcp_writes_teema_deleted(p.target_matter_id, p.result)
            ) THEN
                RETURN NEW;
            END IF;
        END IF;
    END IF;
    RAISE EXCEPTION USING
        ERRCODE = 'restrict_violation',
        MESSAGE = 'Append-only table ' || TG_TABLE_NAME || ' does not permit ' || TG_OP || '.',
        HINT = 'Record a new row instead of changing or removing an existing one.';
END;
$body$ LANGUAGE plpgsql;
"""


def approval_trigger(function: str) -> str:
    return (
        "DROP TRIGGER IF EXISTS mcp_writes_mcpwriteapproval_append_only "
        "ON mcp_writes_mcpwriteapproval;"
        "CREATE TRIGGER mcp_writes_mcpwriteapproval_append_only "
        "BEFORE UPDATE OR DELETE ON mcp_writes_mcpwriteapproval "
        f"FOR EACH ROW EXECUTE FUNCTION {function}();"
    )


class Migration(migrations.Migration):
    dependencies = [
        ("mcp_writes", "0003_mcptoolcall"),
        ("matters", "0032_matter_deletion_tombstone"),
    ]

    operations = [
        migrations.RunSQL(
            TEEMA_DELETED, "DROP FUNCTION IF EXISTS mcp_writes_teema_deleted(uuid, jsonb);"
        ),
        migrations.RunSQL(PROPOSAL_GUARD, _FUNCTION),
        migrations.RunSQL(APPROVAL_GUARD, "DROP FUNCTION IF EXISTS mcp_writes_approval_guard();"),
        migrations.RunSQL(
            approval_trigger("mcp_writes_approval_guard"),
            approval_trigger("core_reject_mutation"),
        ),
    ]
