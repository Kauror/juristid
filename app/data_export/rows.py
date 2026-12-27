"""Rows as JSON: the plain table row, and the same row with names beside its ids."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.apps import apps

from app.data_export.catalogue import DELETED_TEEMA_ROWS, LARGE_ROWS, exported_fields

CHUNK = 500

#: The small tables a row's key is worth spelling out for, and the column that names it.
_NAMED = {
    "accounts.User": "display_name",
    "organisations.Organisation": "name",
    "taxonomy.PolicyArea": "name_et",
    "taxonomy.LegalInstrumentType": "label_et",
    "taxonomy.Tag": "name_et",
    "workflow.StageVocabulary": "label_et",
}


def plain(value: Any) -> Any:
    """What `json` cannot write itself. Dates keep their full precision and their zone."""
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, UUID | Decimal):
        return str(value)
    if isinstance(value, timedelta):
        return value.total_seconds()
    # Not `str(value)`: a type nobody thought about would leave as its `repr`.
    raise TypeError(f"{type(value).__name__} has no place in the export")


def to_json(value: Any, *, indent: int | None = None) -> str:
    return json.dumps(value, ensure_ascii=False, default=plain, indent=indent)


def table_rows(model: Any) -> Iterator[dict[str, Any]]:
    """Every row of one table, removed ones included, read in pieces.

    A permanently deleted Teema's rows come without their text (`DELETED_TEEMA_ROWS`).
    """
    names = [field.attname for field in exported_fields(model)]
    size = 1 if model._meta.label in LARGE_ROWS else CHUNK
    # The base manager: no reader's rules, because this is not a reader's read.
    found = model._base_manager.order_by("pk").values(*names).iterator(chunk_size=size)
    if model._meta.label not in DELETED_TEEMA_ROWS:
        yield from found
        return
    to_teema, instead = DELETED_TEEMA_ROWS[model._meta.label]
    deleted = set(
        model._base_manager.filter(**{f"{to_teema}deleted_at__isnull": False}).values_list(
            "pk", flat=True
        )
    )
    for row in found:
        yield {**row, **instead} if row["id"] in deleted else row


class Names:
    """What the ids in a row stand for."""

    def __init__(self, references: dict[Any, str]) -> None:
        self._by_model: dict[str, dict[Any, str]] = {"matters.Matter": references}
        for label, column in _NAMED.items():
            model = apps.get_model(label)
            self._by_model[label] = dict(model._base_manager.values_list("pk", column))

    def of(self, label: str, pk: Any) -> str:
        return self._by_model.get(label, {}).get(pk, "")

    def spelled_out(self, model: Any, row: dict[str, Any]) -> dict[str, Any]:
        """`row` with «…_nimi» after every code and every key that has a name."""
        result: dict[str, Any] = {}
        for field in exported_fields(model):
            value = row[field.attname]
            result[field.attname] = value
            if value is None or value == "":
                continue
            if field.is_relation:
                name = self.of(field.related_model._meta.label, value)
                if name:
                    result[f"{field.name}_nimi"] = name
            elif field.choices:
                result[f"{field.name}_nimi"] = str(dict(field.flatchoices).get(value, value))
        return result


def described(models: Iterable[Any]) -> dict[str, Any]:
    """The tables and columns in words, so the rows can be read without this code."""
    tables: dict[str, Any] = {}
    for model in models:
        columns: dict[str, Any] = {}
        for field in exported_fields(model):
            column: dict[str, Any] = {
                "nimetus": str(field.verbose_name),
                "tyyp": field.get_internal_type(),
                "voib_puududa": field.null,
            }
            if field.primary_key:
                column["votmeveerg"] = True
            if field.is_relation:
                column["viitab"] = field.related_model._meta.label
            if field.choices:
                column["vaartused"] = {str(key): str(label) for key, label in field.flatchoices}
            columns[field.attname] = column
        tables[model._meta.label] = {
            "nimetus": str(model._meta.verbose_name_plural),
            "valjad": columns,
        }
    return tables
