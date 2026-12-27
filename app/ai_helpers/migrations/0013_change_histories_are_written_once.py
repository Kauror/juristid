"""The two change histories of the AI helpers are written once in the database too.

* `ai_helpers_helperswitchchange` (who changed a switch): UPDATE and DELETE are refused.
  No code deletes a switch or a change of one.
* `ai_helpers_proposalchange` (what a person did to a proposal): UPDATE is refused.
  DELETE stays allowed: a Teema's permanent deletion and a proposal listed again remove
  the proposal, and its changes go with it through CASCADE.

No row and no column changes. The reverse drops the triggers.
"""

from django.db import migrations

TRIGGERS = (
    ("ai_helpers_helperswitchchange", "append_only", "UPDATE OR DELETE"),
    ("ai_helpers_proposalchange", "no_update", "UPDATE"),
)


def create(table: str, rule: str, events: str) -> str:
    return (
        f"CREATE TRIGGER {table}_{rule} BEFORE {events} ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION core_reject_mutation();"
    )


def drop(table: str, rule: str) -> str:
    return f"DROP TRIGGER IF EXISTS {table}_{rule} ON {table};"


class Migration(migrations.Migration):
    dependencies = [
        ("ai_helpers", "0012_past_positions"),
        ("core", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(sql=create(table, rule, events), reverse_sql=drop(table, rule))
        for table, rule, events in TRIGGERS
    ]
