"""SEC-FOLLOWUPS C(1), r106: neither MCP role can read `accounts_user.password`.

The MCP processes read people through the view `accounts_user_mcp` (migration
accounts 0008, app/accounts/mcp_view.py): every column of `accounts_user`, the
password replaced by Django's unusable marker. The roles `mcp_db_role` and
`mcp_writer_db_role` make hold SELECT on the view and nothing on the table.

Proven here against roles made by the very statements the commands run, under
`SET ROLE` inside the test's transaction (rolled back with it):

* the table is refused to both roles, the password column too; the view is
  readable and its password is only `!`;
* with `User` pointed at the view (what `AccountsConfig.ready` does in `mcp`
  and `mcp-writer`), token verification, `reader_for`, `writer_for`, a
  `select_related("owner")` join and `visible_to` run as the reader role;
* the view's columns are the model's, so a later `User` migration that forgets
  the view fails here;
* `web` and the workers keep the table.

The full MCP read and write suites run as the roles too: the writer's in
tests/test_mcp_writer_role_runs_*.py (their role reads people only through the
view), the reader's in the r106 release evidence.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from typing import Any

import pytest
from django.contrib.auth.hashers import is_password_usable
from django.db import DatabaseError, connection
from django.test import override_settings

from app.accounts import mcp_view
from app.accounts.models import User
from app.matters.models import Matter
from app.mcp_access.verification import reader_for, verify_access_token, writer_for
from app.mcp_server import db_role as read_role
from app.mcp_writes import db_role as write_role
from tests import factories
from tests import mcp_access_support as support

pytestmark = pytest.mark.django_db


def _reader_statements(name: str, cursor: Any) -> list[str]:
    return read_role.role_sql(
        role=name,
        owner=connection.settings_dict["USER"],
        database=connection.settings_dict["NAME"],
        withheld=read_role.withheld_existing(cursor),
    )


def _writer_statements(name: str, cursor: Any) -> list[str]:
    return write_role.role_sql(
        role=name,
        owner=connection.settings_dict["USER"],
        database=connection.settings_dict["NAME"],
        allowlist=write_role.existing_allowlist(cursor),
        withheld=write_role.withheld_existing(cursor),
        readable=write_role.existing_readable(cursor),
    )


@pytest.fixture(params=["reader", "writer"])
def mcp_role(request: Any) -> str:
    """A role made inside the test's transaction by the command's statements."""
    name = f"juristid_mcp_v{request.param[0]}{secrets.token_hex(4)}"
    make = _reader_statements if request.param == "reader" else _writer_statements
    with connection.cursor() as cursor:
        for statement in make(name, cursor):
            cursor.execute(statement)
    return name


@pytest.fixture
def reader_role() -> str:
    name = f"juristid_mcp_vr{secrets.token_hex(4)}"
    with connection.cursor() as cursor:
        for statement in _reader_statements(name, cursor):
            cursor.execute(statement)
    return name


class _As:
    """`SET ROLE` for a block, with `User` reading the view as the MCP processes do."""

    def __init__(self, role: str) -> None:
        self.role = role

    def __enter__(self) -> None:
        mcp_view.point_user_model_at(mcp_view.MCP_USER_VIEW)
        with connection.cursor() as cursor:
            cursor.execute(f'SET ROLE "{self.role}"')

    def __exit__(self, *exc: object) -> None:
        try:
            with connection.cursor() as cursor:
                cursor.execute("RESET ROLE")
        finally:
            mcp_view.point_user_model_at(mcp_view.USER_TABLE)


def _refused(cursor: Any, statement: str) -> None:
    cursor.execute("SAVEPOINT refused")
    # Django's cursor re-raises psycopg's InsufficientPrivilege as its own error.
    with pytest.raises(DatabaseError, match="permission denied"):
        cursor.execute(statement)
    cursor.execute("ROLLBACK TO SAVEPOINT refused")


def test_neither_role_reads_the_password_hash_and_the_view_holds_only_the_marker(mcp_role):
    person = factories.UserFactory()
    person.set_password("a-long-enough-local-password")
    person.save(update_fields=["password"])
    with connection.cursor() as cursor:
        cursor.execute(f'SET ROLE "{mcp_role}"')
        try:
            for statement in (
                "SELECT password FROM accounts_user",
                "SELECT * FROM accounts_user LIMIT 1",
                "SELECT id FROM accounts_user LIMIT 1",
            ):
                _refused(cursor, statement)
            cursor.execute("SELECT password FROM accounts_user_mcp WHERE id = %s", [person.pk])
            assert cursor.fetchone() == ("!",)
            cursor.execute("SELECT count(*) FROM accounts_user_mcp WHERE password <> '!'")
            assert cursor.fetchone() == (0,)
        finally:
            cursor.execute("RESET ROLE")


def test_the_roles_privilege_checks_accept_the_roles_the_commands_make(mcp_role):
    with connection.cursor() as cursor:
        cursor.execute(f'SET ROLE "{mcp_role}"')
        try:
            if "_vr" in mcp_role:
                # SET ROLE does not apply the role's settings (a login does):
                # the read-only default is set here as the role's login sets it.
                cursor.execute("SET default_transaction_read_only = on")
                assert read_role.privilege_problems(cursor) == []
            else:
                assert write_role.privilege_problems_writer(cursor) == []
        finally:
            cursor.execute("RESET ROLE")


@pytest.mark.parametrize(
    ("grant", "named"),
    [
        ('GRANT SELECT ON accounts_user TO "{role}"', "accounts_user"),
        ('GRANT SELECT (password) ON accounts_user TO "{role}"', "accounts_user"),
        ('REVOKE SELECT ON accounts_user_mcp FROM "{role}"', "cannot SELECT accounts_user_mcp"),
    ],
)
def test_e047_and_e050_see_the_table_regranted_or_the_view_revoked(mcp_role, grant, named):
    with connection.cursor() as cursor:
        cursor.execute(grant.format(role=mcp_role))
        cursor.execute(f'SET ROLE "{mcp_role}"')
        try:
            if "_vr" in mcp_role:
                cursor.execute("SET default_transaction_read_only = on")
                problems = read_role.privilege_problems(cursor)
            else:
                problems = write_role.privilege_problems_writer(cursor)
        finally:
            cursor.execute("RESET ROLE")
    assert any(named in problem for problem in problems), problems


@pytest.fixture
def connected(settings, monkeypatch):
    support.enable(settings)
    moment = support.freeze_totp(monkeypatch)
    user = factories.UserFactory()
    _grant, secret = support.enrolled(user, moment)
    issued = support.tokens_for(user, secret, moment)
    return user, issued


def test_token_verification_and_the_readers_identity_run_through_the_view(reader_role, connected):
    user, issued = connected
    matter = factories.MatterFactory(owner=user)
    with _As(reader_role):
        access = verify_access_token(issued.access_token)
        assert access is not None and access.user_id == user.pk
        person = reader_for(access)
        assert person is not None and person.pk == user.pk
        assert person.display_name == user.display_name
        assert person.security_epoch == user.security_epoch
        # The hash never reaches the process: only the unusable marker.
        assert person.password == mcp_view.UNUSABLE_MARKER
        assert not is_password_usable(person.password)
        assert not person.check_password("a-long-enough-local-password")
        # The ORM's joins to people go through the view as well.
        loaded = Matter.objects.select_related("owner").get(pk=matter.pk)
        assert loaded.owner.pk == user.pk and loaded.owner.password == mcp_view.UNUSABLE_MARKER
        assert Matter.objects.visible_to(person).filter(pk=matter.pk).exists() in (True, False)
        assert User.objects.filter(display_name=user.display_name).exists()


def test_writer_identity_runs_through_the_view_as_the_writer_role(connected):
    _user, issued = connected
    name = f"juristid_mcp_vw{secrets.token_hex(4)}"
    with connection.cursor() as cursor:
        for statement in _writer_statements(name, cursor):
            cursor.execute(statement)
    with _As(name):
        access = verify_access_token(issued.access_token)
        assert access is not None
        # A read-only token has no write grant: `writer_for` answers None —
        # through the view, without a privilege error.
        assert writer_for(access) is None


def test_the_views_columns_are_the_models_columns():
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT attname FROM pg_attribute "
            "WHERE attrelid = 'public.accounts_user_mcp'::regclass "
            "AND attnum > 0 AND NOT attisdropped"
        )
        view = {row[0] for row in cursor.fetchall()}
        cursor.execute(
            "SELECT attname FROM pg_attribute WHERE attrelid = 'public.accounts_user'::regclass "
            "AND attnum > 0 AND NOT attisdropped"
        )
        table = {row[0] for row in cursor.fetchall()}
    model = {field.column for field in User._meta.concrete_fields}
    assert view == table == model


def test_the_view_shows_every_person_and_nothing_but_the_marker_as_password():
    factories.UserFactory.create_batch(3)
    with connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM accounts_user")
        (people,) = cursor.fetchone()
        cursor.execute(
            "SELECT count(*), count(*) FILTER (WHERE password = '!') FROM accounts_user_mcp"
        )
        assert cursor.fetchone() == (people, people)


def test_both_roles_list_the_view_and_withhold_the_table():
    assert "accounts_user_mcp" in read_role.REQUIRED_READABLE
    assert "accounts_user" in read_role.WITHHELD_TABLES
    assert "accounts_user" not in read_role.REQUIRED_READABLE
    assert "accounts_user_mcp" in write_role.READABLE
    assert "accounts_user" not in write_role.READABLE


@pytest.mark.parametrize(
    ("process_role", "table"),
    [
        ("mcp", "accounts_user_mcp"),
        ("mcp_writer", "accounts_user_mcp"),
        ("web", "accounts_user"),
        ("worker", "accounts_user"),
        ("", "accounts_user"),
    ],
)
def test_only_the_mcp_processes_read_the_view(process_role, table):
    try:
        with override_settings(JURISTID_PROCESS_ROLE=process_role):
            mcp_view.use_the_view_in_mcp_processes()
            assert User._meta.db_table == table
            assert mcp_view.reads_the_view() is (table == mcp_view.MCP_USER_VIEW)
    finally:
        mcp_view.point_user_model_at(mcp_view.USER_TABLE)


def test_the_model_only_ever_points_at_the_table_or_its_view():
    with pytest.raises(ValueError):
        mcp_view.point_user_model_at("accounts_totpdevice")
    assert User._meta.db_table == mcp_view.USER_TABLE


@pytest.fixture(autouse=True)
def _table_after_every_test() -> Iterator[None]:
    yield
    mcp_view.point_user_model_at(mcp_view.USER_TABLE)
