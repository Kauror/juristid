"""The columns that decide counts and locks hold only values the application knows.

The rule is written in the model from the same list as the field's choices, and copied
into a migration. A choice added without its migration would be offered on a page and
refused by the database, so the rules the database really has are compared here.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from django.apps import apps
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from app.core import deployment
from app.documents.models import DocumentVersion
from app.documents.scan_models import FileScan, FileScanState
from tests import factories

pytestmark = pytest.mark.django_db

#: (model, column, the rule's name).
RULES = [
    ("submissions.Submission", "status", "submissions_status_vocabulary"),
    ("submissions.Submission", "kind", "submissions_kind_vocabulary"),
    ("matters.Matter", "record_mode", "matters_record_mode_vocabulary"),
    ("matters.Matter", "origin", "matters_origin_vocabulary"),
    ("matters.Matter", "track", "matters_track_vocabulary"),
    ("documents.DocumentVersion", "extraction_state", "documents_extraction_state_vocabulary"),
    ("documents.FileScan", "state", "documents_filescan_state_vocabulary"),
]

MIGRATIONS = {
    "submissions": ("0013_deleted_opinion_label", "0014_status_and_kind_are_checked"),
    "matters": (
        "0058_procedural_link_address_released_on_removal",
        "0059_record_mode_origin_and_track_are_checked",
    ),
    "documents": ("0018_file_scan", "0019_extraction_and_scan_state_are_checked"),
}

HOW_TO_ADD = (
    "A choice was added or removed without the database's rule. Run "
    "`manage.py makemigrations {app}`: it replaces the rule {name} from the model's list. A new "
    "value needs nothing more. Before a value is removed, no row may still hold it, and the "
    "release that ran before must have stopped writing it. The release gate lists the migration "
    "as one to decide on."
)


def _row(label: str) -> Any:
    if label == "documents.FileScan":
        return FileScan.objects.create(sha256="a" * 64, state=FileScanState.CLEAN)
    submission = factories.SubmissionFactory()
    if label == "submissions.Submission":
        return submission
    if label == "matters.Matter":
        return submission.matter
    return DocumentVersion.objects.create(
        document=factories.DocumentFactory(),
        version_number=1,
        storage_key="proov/1",
        original_filename="proov.pdf",
        mime_type="application/pdf",
        size_bytes=1,
        sha256="0" * 64,
        acquired_at=timezone.now(),
    )


def _in_the_database(name: str) -> set[str]:
    """The values the installed rule names, read from PostgreSQL's own text of it."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_get_constraintdef(oid), convalidated FROM pg_constraint WHERE conname = %s",
            [name],
        )
        found = cursor.fetchone()
    assert found is not None, f"the database has no rule {name}"
    definition, validated = found
    assert validated, f"{name} is not checked for the rows that were there before it"
    return set(re.findall(r"'([^']*)'", definition))


@pytest.mark.parametrize(("label", "column", "name"), RULES)
def test_a_value_outside_the_list_is_refused(label: str, column: str, name: str) -> None:
    row = _row(label)
    rows = type(row)._base_manager.filter(pk=row.pk)
    with pytest.raises(IntegrityError, match=name), transaction.atomic():
        rows.update(**{column: "SNET"})


@pytest.mark.parametrize(("label", "column", "name"), RULES)
def test_the_rule_names_exactly_the_fields_choices(label: str, column: str, name: str) -> None:
    field = apps.get_model(label)._meta.get_field(column)
    offered = {value for value, _ in field.choices} | ({""} if field.blank else set())
    assert _in_the_database(name) == offered, HOW_TO_ADD.format(app=label.split(".")[0], name=name)


def test_the_rules_only_add_checks_and_the_release_gate_asks_about_them() -> None:
    loader = MigrationExecutor(connection).loader
    for app, (_, added) in MIGRATIONS.items():
        found = deployment.consequential_operations(loader.get_migration(app, added))
        assert set(found) == {"AddConstraint"}


def test_the_rules_can_be_taken_back_and_added_again() -> None:
    row = _row("submissions.Submission")
    rows = type(row).objects.filter(pk=row.pk)
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    executor = MigrationExecutor(connection)
    leaves = [key for key in executor.loader.graph.leaf_nodes() if key[0] in MIGRATIONS]
    executor.migrate([(app, before) for app, (before, _) in MIGRATIONS.items()])
    assert rows.update(kind="SNET") == 1
    # A row that breaks the rule stops the migration, and nothing of it stays.
    with pytest.raises(IntegrityError, match="submissions_kind_vocabulary"), transaction.atomic():
        MigrationExecutor(connection).migrate(leaves)
    rows.update(kind=row.kind)
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    MigrationExecutor(connection).migrate(leaves)
    with pytest.raises(IntegrityError, match="submissions_kind_vocabulary"), transaction.atomic():
        rows.update(kind="SNET")
