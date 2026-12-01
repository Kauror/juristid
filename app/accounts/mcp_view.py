"""The MCP processes read people through a view without the password hash (SEC-FOLLOWUPS C(1)).

`accounts_user.password` holds Django's PBKDF2 hash of a personal password.
The two MCP processes (`mcp`, `mcp-writer`, docs/adr/0185 and 0189) never
check a password, yet every ORM load of a `User` selects every concrete
column — token verification, an owner's name, `visible_to` — so a column
grant without `password` breaks them, and a `.defer("password")` on every path
would break at the first one forgotten (`select_related` ignores managers).

Instead, migration accounts 0008 creates the view `accounts_user_mcp`: every
column of `accounts_user`, with `password` replaced by `'!'`, Django's
unusable-password marker. The MCP roles hold SELECT on the view and none on
the table (juristid.E047 / E050 refuse to start otherwise), and in those two
processes the `User` model reads the view: the ORM builds every `User` select
and join from `_meta.db_table` at query time, so no query changes. There
`check_password` can only answer False — nothing in them checks one — and
nothing there writes `accounts_user` (the reader is SELECT-only; the writer's
`accounts_` tables are never writable).

`web` and the workers keep the table: this module changes nothing for them.
"""

from __future__ import annotations

from django.conf import settings

#: The view migration accounts 0008 creates; the MCP roles read people here.
MCP_USER_VIEW = "accounts_user_mcp"

#: What the view shows as everyone's password: Django's unusable-password prefix.
UNUSABLE_MARKER = "!"

#: The table `web` and the workers read and write.
USER_TABLE = "accounts_user"

#: The process roles (config/settings.py `JURISTID_PROCESS_ROLE`) that read the view.
VIEW_PROCESS_ROLES = frozenset({"mcp", "mcp_writer"})


def point_user_model_at(table: str) -> None:
    """Make the `User` model read ``table``.

    In a process this runs once, from `AccountsConfig.ready`, before any query.
    Django caches each field's column expression (`cached_col`) with the table
    name of its first use, so a switch after queries have run (the tests do
    that, around a role) must forget those too.
    """
    from app.accounts.models import User

    if table not in (MCP_USER_VIEW, USER_TABLE):
        raise ValueError(f"{table!r} is neither the user table nor its MCP view")
    User._meta.db_table = table
    for field in User._meta.get_fields(include_hidden=True):
        field.__dict__.pop("cached_col", None)


def reads_the_view() -> bool:
    """Whether this process's `User` model is the password-less view."""
    from app.accounts.models import User

    return User._meta.db_table == MCP_USER_VIEW


def use_the_view_in_mcp_processes() -> None:
    """Point `User` at the view when this process is `mcp` or `mcp-writer`."""
    role = (getattr(settings, "JURISTID_PROCESS_ROLE", "") or "").strip().lower()
    if role in VIEW_PROCESS_ROLES:
        point_user_model_at(MCP_USER_VIEW)
