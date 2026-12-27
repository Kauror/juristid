"""`app.search.read_scope` lets through the same index rows as the joined rule it stands in for.

Index rows of every kind in every state a row can be in, read both ways. The rows are written
straight into the index: what decides is the live record, never what the index stored, and a
record in a state the services would refuse must be covered too.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from django.db import connection, models
from django.utils import timezone

from app.core.authorization import without_restricted
from app.core.enums import Visibility
from app.documents.derivatives import EmailAttachmentLink
from app.documents.models import DocumentLink
from app.matters.enums import EngagementKind, ExternalPositionProvenance
from app.matters.models import (
    Matter,
    MatterEngagement,
    MatterExternalPosition,
    MatterProceduralDevelopment,
)
from app.search import services
from app.search.models import SOURCE_OVERRIDE_FIELDS, SearchDocument, SearchSourceKind
from tests import factories
from tests.report_builder_support import overview

pytestmark = pytest.mark.django_db

NORMAL, RESTRICTED, UNKNOWN = Visibility.NORMAL.value, Visibility.RESTRICTED.value, "TULEVIK"


def _engagement(matter: Any) -> Any:
    return MatterEngagement.objects.create(
        matter=matter,
        kind=EngagementKind.values[0],
        title="Voor",
        created_by=matter.owner,
    )


def _position(matter: Any) -> Any:
    return MatterExternalPosition.objects.create(
        matter=matter,
        provenance=ExternalPositionProvenance.RECEIVED,
        source_label="Liige",
        summary="Vastus",
        stated_on=date(2026, 1, 5),
        created_by=matter.owner,
    )


def _development(matter: Any) -> Any:
    return MatterProceduralDevelopment.objects.create(
        matter=matter, title="Teade", created_by=matter.owner
    )


def _overview(matter: Any) -> Any:
    link = f"https://www.koda.ee/et/{matter.website_overviews.count()}"
    return overview(matter, day=date(2026, 1, 5), url=link)


#: The index's field for a record, and how to make one.
RECORDS: dict[str, Callable[[Any], Any]] = {
    "entry": lambda matter: factories.EntryFactory(matter=matter),
    "submission": lambda matter: factories.SubmissionFactory(matter=matter),
    "document": lambda matter: factories.DocumentFactory(matter=matter),
    "engagement": _engagement,
    "development": _development,
    "external_position": _position,
    "website_overview": _overview,
    "important_date": lambda matter: factories.ImportantDateFactory(matter=matter),
    "work_victory": lambda matter: factories.WorkVictoryFactory(matter=matter),
}
#: Kinds whose Matter is the whole answer.
MATTER_ALONE = {SearchSourceKind.MATTER.value, SearchSourceKind.LEGACY_SOURCE_PAGE.value}


def _allow_any_value(*tables: type[models.Model]) -> None:
    """Drop the vocabulary CHECKs for this test's transaction (see `test_authorization`)."""
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        for model in tables:
            for constraint in model._meta.constraints:
                if isinstance(constraint, models.CheckConstraint) and "visibility" in str(
                    constraint.condition
                ):
                    cursor.execute(
                        f'ALTER TABLE "{model._meta.db_table}" DROP CONSTRAINT "{constraint.name}"'
                    )


class _Rows:
    """Index rows by the name of the state each is in."""

    def __init__(self) -> None:
        self.names: dict[Any, str] = {}

    def add(self, name: str, kind: str, matter: Any, **record: Any) -> None:
        row = SearchDocument.objects.create(
            source_kind=kind, matter=matter, indexed_at=timezone.now(), title=name, **record
        )
        self.names[row.pk] = name

    def visible(self, user: Any) -> set[str]:
        with without_restricted():
            found = services.visible_documents(user).values_list("pk", flat=True)
            return {self.names[pk] for pk in found if pk in self.names}


@pytest.fixture
def rows() -> _Rows:
    written = _Rows()
    matters = {value: factories.MatterFactory() for value in (NORMAL, RESTRICTED, UNKNOWN)}
    made: list[tuple[Any, str]] = []

    def record(field: str, matter: Any, override: str) -> Any:
        made.append((RECORDS[field](matter), override))
        return made[-1][0]

    for kind in SearchSourceKind.values:
        path = SOURCE_OVERRIDE_FIELDS[kind]
        for value, matter in matters.items():
            if path is None:
                written.add(f"{kind} matter={value}", kind, matter)
                continue
            field = path.split("__")[0]
            for override in ("", NORMAL, RESTRICTED, UNKNOWN):
                child = record(field, matter, override)
                written.add(f"{kind} matter={value} own={override}", kind, matter, **{field: child})
        if path is not None:
            written.add(f"{kind} without its record", kind, matters[NORMAL])
    # A reply takes its round's restriction, and so does the file captured for it (ADR 0162).
    matter = matters[NORMAL]
    for override in ("", NORMAL, RESTRICTED, UNKNOWN):
        round_ = record("engagement", matter, override)
        reply = record("external_position", matter, "")
        MatterExternalPosition.objects.filter(pk=reply.pk).update(engagement=round_)
        file = record("document", matter, "")
        DocumentLink.objects.create(document=file, external_position=reply)
        kind = SearchSourceKind.EXTERNAL_POSITION.value
        written.add(f"{kind} round={override}", kind, matter, external_position=reply)
        for kind in (
            SearchSourceKind.DOCUMENT.value,
            SearchSourceKind.DOCUMENT_FRAGMENT.value,
        ):
            written.add(f"{kind} round={override}", kind, matter, document=file)
    # One file for two replies: the restricted round decides, whatever the other one is.
    shared = record("document", matter, "")
    for override in (NORMAL, RESTRICTED):
        reply = record("external_position", matter, "")
        round_ = record("engagement", matter, override)
        MatterExternalPosition.objects.filter(pk=reply.pk).update(engagement=round_)
        DocumentLink.objects.create(document=shared, external_position=reply)
    for kind in (SearchSourceKind.DOCUMENT.value, SearchSourceKind.DOCUMENT_FRAGMENT.value):
        written.add(f"{kind} rounds={NORMAL}+{RESTRICTED}", kind, matter, document=shared)
    # An attachment takes the restriction of the message it came in (ADR 0282).
    for override in ("", NORMAL, RESTRICTED, UNKNOWN):
        message, attachment = record("document", matter, override), record("document", matter, "")
        EmailAttachmentLink.objects.create(
            parent_version=factories.DocumentVersionFactory(document=message),
            attachment_version=factories.DocumentVersionFactory(document=attachment),
            ordinal=1,
            declared_filename="lisa.pdf",
        )
        for kind in (SearchSourceKind.DOCUMENT.value, SearchSourceKind.DOCUMENT_FRAGMENT.value):
            written.add(f"{kind} message={override}", kind, matter, document=attachment)
    written.add("a kind nobody has ruled on", UNKNOWN, matter)

    _allow_any_value(Matter, *{type(child) for child, _ in made})
    for value, held in matters.items():
        Matter.objects.filter(pk=held.pk).update(visibility=value)
    for child, override in made:
        type(child)._base_manager.filter(pk=child.pk).update(visibility_override=override)
    return written


def _expected(names: Any) -> set[str]:
    return {
        name
        for name in names
        if RESTRICTED not in name
        and UNKNOWN not in name
        and "without its record" not in name
        and "nobody has ruled on" not in name
    }


def test_both_forms_let_through_the_same_rows_of_every_kind(rows, reader, monkeypatch):
    quick = rows.visible(reader)
    # The joined rule, given the same scope.
    monkeypatch.setattr(services, "restricted_is_left_out", lambda: False)
    joined = rows.visible(reader)

    assert quick == joined
    assert quick == _expected(rows.names.values())
    # Every kind has rows on both sides, so neither form passes by showing or hiding all.
    hidden = set(rows.names.values()) - quick
    for kind in SearchSourceKind.values:
        assert any(name.split()[0] == kind for name in quick), kind
        assert any(name.split()[0] == kind for name in hidden), kind


def test_every_kind_in_the_index_has_a_rule():
    """A new kind needs a rule, and a record here to test it with."""
    assert set(SOURCE_OVERRIDE_FIELDS) == set(SearchSourceKind.values)
    assert {kind for kind, path in SOURCE_OVERRIDE_FIELDS.items() if path is None} == MATTER_ALONE
    fields = {path.split("__")[0] for path in SOURCE_OVERRIDE_FIELDS.values() if path}
    assert fields == set(RECORDS)


def test_every_row_in_the_index_has_a_matter():
    """What lets the narrowed form ask only which Matters are out."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT is_nullable FROM information_schema.columns"
            " WHERE table_name = %s AND column_name = 'matter_id'",
            [SearchDocument._meta.db_table],
        )
        assert cursor.fetchall() == [("NO",)]


def test_a_reader_of_nothing_still_finds_nothing(rows, administrator):
    assert rows.visible(administrator) == set()


def test_the_applications_own_search_does_not_come_through_here(reader, monkeypatch):
    """Its query is the one it was, with no visibility rule in it at all."""

    def refused() -> Any:
        raise AssertionError("the narrowed form was used outside a narrowed read")

    monkeypatch.setattr(services, "normal_rows_q", refused)
    sql = str(services.visible_documents(reader).query)
    assert "visibility" not in sql.split(" WHERE ", 1)[1]
    with without_restricted(), pytest.raises(AssertionError, match="narrowed form"):
        services.visible_documents(reader)
