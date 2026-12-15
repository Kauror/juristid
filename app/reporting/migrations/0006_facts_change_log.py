"""The change log the opinion-facts cache keys on (speed review 2026-12-15).

`app.reporting.facts_cache` keeps `matter_facts(user)` and `opinion_facts(user)`
between requests. It may only do so while nothing those functions read has
changed. Every writing transaction on one of `TABLES` leaves exactly one row
here, from a statement-level trigger, in that transaction: the row becomes
visible to other sessions exactly when the data it announces does, and a
rolled-back transaction leaves nothing.

Between prunes the visible rows only grow, so their count is a version: it moves
with every commit, a late commit of an earlier transaction included. A prune
(rows older than a day, by whichever writer first takes the generation row's
lock, never waiting for it) bumps `generation` in the same transaction, so a
pruned count never repeats an earlier version.

The function is SECURITY DEFINER, owned by the migrating owner role, so every
role that may write these tables (the application, the MCP write gateway, the
sync) leaves its row without being granted this table.

`tests/test_reporting_facts_cache.py` captures every table the two functions
query and fails if one of them is missing from `TABLES` here.
"""

from django.db import migrations

#: Every table `matter_facts` and `opinion_facts` read (2026-12-15).
TABLES = (
    "accounts_breakglassgrant",
    "accounts_user",
    "legacy_import_importedopinioncredit",
    "legacy_import_lovableopinionoutcome",
    "matters_matter",
    "matters_matter_legal_instruments",
    "matters_matter_policy_areas",
    "matters_matterresponsedeadline",
    "matters_mattersourceorganisation",
    "organisations_organisation",
    "submissions_submission",
    "taxonomy_legalinstrumenttype",
    "taxonomy_policyarea",
)

CREATE = """
CREATE TABLE reporting_factschange (
    id bigserial PRIMARY KEY,
    xact bigint NOT NULL UNIQUE,
    at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX reporting_factschange_at ON reporting_factschange (at);
CREATE TABLE reporting_factsgeneration (
    id smallint PRIMARY KEY CHECK (id = 1),
    generation bigint NOT NULL
);
INSERT INTO reporting_factsgeneration (id, generation) VALUES (1, 0);

CREATE OR REPLACE FUNCTION reporting_facts_changed() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $body$
BEGIN
    INSERT INTO public.reporting_factschange (xact)
    VALUES (pg_current_xact_id()::text::bigint)
    ON CONFLICT (xact) DO NOTHING;
    IF FOUND THEN
        -- Once per transaction: prune what is older than a day, if no other
        -- writer is pruning right now. Never waits.
        PERFORM 1 FROM public.reporting_factsgeneration WHERE id = 1 FOR UPDATE SKIP LOCKED;
        IF FOUND AND EXISTS (
            SELECT 1 FROM public.reporting_factschange WHERE at < now() - interval '1 day'
        ) THEN
            DELETE FROM public.reporting_factschange WHERE at < now() - interval '1 day';
            UPDATE public.reporting_factsgeneration SET generation = generation + 1 WHERE id = 1;
        END IF;
    END IF;
    RETURN NULL;
END;
$body$;
REVOKE ALL ON FUNCTION reporting_facts_changed() FROM PUBLIC;
"""

DROP = """
DROP FUNCTION IF EXISTS reporting_facts_changed() CASCADE;
DROP TABLE IF EXISTS reporting_factsgeneration;
DROP TABLE IF EXISTS reporting_factschange;
"""


def create_trigger(table: str) -> str:
    return (
        f"CREATE TRIGGER {table}_facts_changed "
        f"AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON {table} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION reporting_facts_changed();"
    )


def drop_trigger(table: str) -> str:
    return f"DROP TRIGGER IF EXISTS {table}_facts_changed ON {table};"


class Migration(migrations.Migration):
    dependencies = [
        ("reporting", "0005_classification_suggestion"),
        ("accounts", "0008_user_view_for_mcp"),
        ("legacy_import", "0038_imported_opinion_credit"),
        ("matters", "0056_engagement_survey_stat_and_label"),
        ("organisations", "0002_recompute_organisation_keys"),
        ("submissions", "0012_registered_in_error_status"),
        ("taxonomy", "0008_lawyer_reviewed_legal_instruments"),
    ]

    operations = [
        migrations.RunSQL(sql=CREATE, reverse_sql=DROP),
        *(
            migrations.RunSQL(sql=create_trigger(table), reverse_sql=drop_trigger(table))
            for table in TABLES
        ),
    ]
