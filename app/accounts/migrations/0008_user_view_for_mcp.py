"""The password-less view the MCP processes read people through (SEC-FOLLOWUPS C(1), r106).

`accounts_user_mcp` is every column of `accounts_user` with `password`
replaced by `'!'` (Django's unusable-password marker); see
app/accounts/mcp_view.py. The MCP roles get SELECT on it and lose SELECT on
the table through `mcp_db_role --apply` / `mcp_writer_db_role --apply`, run
after this migration.

Additive: nothing existing reads the view, so the release still serving is
unaffected, and a code-only rollback may leave it in place. Reversing drops it.

A later migration that adds, drops, renames or retypes a `User` column must
recreate this view in the same migration (PostgreSQL refuses to retype or drop
a column a view uses); tests/test_mcp_user_view.py fails while the view's
columns differ from the model's.
"""

from django.db import migrations

#: Every concrete column of `User` at this migration, `password` masked.
COLUMNS = (
    "'!'::varchar(128) AS password",
    "last_login",
    "is_superuser",
    "id",
    "created_at",
    "updated_at",
    "entra_object_id",
    "upn",
    "email",
    "display_name",
    "role",
    "is_active",
    "is_staff",
    "is_synthetic",
    "date_joined",
    "provisioning_state",
    "capability_overrides",
    "security_epoch",
    "local_password_set_at",
    "last_authenticated_at",
    "created_by_id",
    "approved_at",
    "approved_by_id",
    "email_exception_reason",
    "email_exception_approved_at",
    "email_exception_approved_by_id",
)

CREATE = (
    "CREATE VIEW public.accounts_user_mcp AS SELECT "
    + ", ".join(COLUMNS)
    + " FROM public.accounts_user"
)
DROP = "DROP VIEW IF EXISTS public.accounts_user_mcp"


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0007_personal_preferences"),
    ]

    operations = [
        migrations.RunSQL(sql=CREATE, reverse_sql=DROP),
    ]
