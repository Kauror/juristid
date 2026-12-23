"""A copied database that says it is a copy (docs/adr/0271 §7, `app/core/instance_mark.py`)."""

from __future__ import annotations

import io

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, OperationalError, connection, transaction
from django.utils import timezone

from app.core import checks, instance_mark
from app.core.models import InstanceMark

pytestmark = pytest.mark.django_db


def _ids() -> list[str]:
    return [m.id for m in checks.check_instance_mark(databases=["default"])]


def _mark() -> None:
    InstanceMark.objects.create(role="test", marked_at=timezone.now())


@pytest.mark.parametrize("role", ["", "live", "tset"])
def test_a_marked_copy_stops_every_process_that_is_not_a_test_instance(settings, role):
    settings.JURISTID_INSTANCE_ROLE = role
    assert _ids() == []
    _mark()
    assert _ids() == ["juristid.E064"]


def test_a_test_instance_runs_on_its_marked_copy_and_is_told_of_a_missing_mark(settings):
    settings.JURISTID_INSTANCE_ROLE = "test"
    assert _ids() == ["juristid.W065"]
    _mark()
    assert _ids() == []


@pytest.mark.parametrize(("real", "found"), [(True, ["juristid.E066"]), (False, [])])
def test_real_data_waits_for_a_database_that_does_not_answer(settings, monkeypatch, real, found):
    def down() -> bool:
        raise OperationalError("connection refused")

    monkeypatch.setattr(instance_mark, "is_marked_test", down)
    settings.REAL_DATA_ALLOWED = real
    assert _ids() == found


def test_it_is_silent_when_no_database_is_named():
    _mark()
    assert checks.check_instance_mark(databases=None) == []


@pytest.mark.parametrize(
    "command",
    [
        ("lovable_sync", "status"),
        ("data_sync_requests", "run-next", "--kind", "lovable"),
        ("data_sync_requests", "run-next", "--kind", "onenote"),
        ("generate_commencement_reminders",),
        ("generate_commencement_reminders", "--loop"),
    ],
)
def test_the_commands_that_start_without_the_database_checks_refuse_it_too(settings, command):
    """The sync's one-off container and the reminder worker never run `web`'s start checks."""
    settings.JURISTID_INSTANCE_ROLE = ""
    _mark()
    with pytest.raises(CommandError, match="marked as a test copy"):
        call_command(*command, stdout=io.StringIO())


def test_the_command_marks_only_a_test_instance_and_only_once(settings):
    out = io.StringIO()
    settings.JURISTID_INSTANCE_ROLE = "live"
    with pytest.raises(CommandError):
        call_command("instance_mark", "--set-test", stdout=out)
    assert not InstanceMark.objects.exists()
    settings.JURISTID_INSTANCE_ROLE = "test"
    for _ in range(2):
        call_command("instance_mark", "--set-test", stdout=out)
    call_command("instance_mark", stdout=out)
    assert out.getvalue().splitlines() == ["marked as a test copy", "already a test copy", "test"]
    assert InstanceMark.objects.count() == 1


@pytest.mark.parametrize("row", [{"id": 2, "role": "test"}, {"id": 1, "role": "live"}])
def test_the_database_holds_nothing_but_the_one_mark(row):
    with pytest.raises(IntegrityError), transaction.atomic():
        InstanceMark.objects.create(marked_at=timezone.now(), **row)


def test_a_schema_without_the_table_says_nothing():
    """The previous release's schema, met by a new image that is only looking."""
    with connection.cursor() as cursor:
        cursor.execute("ALTER TABLE core_instancemark RENAME TO core_instancemark_gone")
    assert instance_mark.is_marked_test() is False
