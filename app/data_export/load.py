"""An export back into an empty Juristid, from the folder alone (docs/adr/0268 §9).

It is the proof that nothing needed is missing, and the worked example for
loading the same folder into anything else (`VORMING.txt` in the export).

Rows go in exactly as they were written: no service, no signal, no «changed
now». The guards that refuse such writes in daily use are switched off inside
the one transaction and are back on when it ends, and every key between rows is
checked before that. Then each table is read again and compared with its file,
line by line, and every stored file is hashed.
"""

from __future__ import annotations

import csv
import hashlib
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.apps import apps
from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.files import File
from django.core.files.storage import storages
from django.core.management.color import no_style
from django.db import connection, models, transaction
from django.db.models import sql

from app.data_export import catalogue, rows
from app.data_export.files import CHUNK, open_stored
from app.data_export.parts import CHECKSUMS, checksums, read_lines
from app.data_export.schema import FORMAT_VERSION, applied_migrations

BATCH = 200

#: Which column of which table says where in the store a file belongs.
_KEYS = {
    "documents.DocumentVersion": ("storage_key", settings.EVIDENCE_STORAGE_ALIAS),
    "legacy_import.OpinionArchiveBinary": ("storage_key", settings.EVIDENCE_STORAGE_ALIAS),
    "documents.LooseFile": ("storage_key", settings.EVIDENCE_STORAGE_ALIAS),
    "legacy_import.LegacySourcePage": (
        "source_xml_storage_key",
        settings.LEGACY_SOURCE_STORAGE_ALIAS,
    ),
    "legacy_import.OneNotePageRevision": (
        "source_xml_storage_key",
        settings.LEGACY_SOURCE_STORAGE_ALIAS,
    ),
}


#: Nothing a migration puts there: one row in any of them is somebody's register,
#: or a loading that stopped half way.
_MUST_BE_EMPTY = (
    "accounts.User",
    "matters.Matter",
    "documents.Document",
    "documents.LooseFile",
    "legacy_import.PostipoissLetter",
    "legacy_import.LegacySourcePage",
    "legacy_import.OpinionArchiveBinary",
    "legacy_import.OneNotePageRevision",
)


class CannotLoad(Exception):
    pass


@dataclass
class Loaded:
    tables: int = 0
    rows: int = 0
    files: int = 0
    problems: list[str] = field(default_factory=list)
    #: Files the export lists that this Juristid does not have afterwards, and why.
    absent: list[str] = field(default_factory=list)


def check_unpacked(root: Path) -> None:
    """Every part is there and nothing in it has changed since the export."""
    listed = root / CHECKSUMS
    if not listed.is_file():
        raise CannotLoad(f"{listed} is missing: this is not a whole export")
    expected = read_lines(listed.read_text(encoding="utf-8"))
    found = checksums(root, skip=(CHECKSUMS,))
    missing = sorted(set(expected) - set(found))
    if missing:
        raise CannotLoad(f"{len(missing)} files are missing, the first is {missing[0]}")
    changed = sorted(path for path, digest in expected.items() if found[path] != digest)
    if changed:
        raise CannotLoad(f"{len(changed)} files have changed, the first is {changed[0]}")


def _lines(root: Path, model: Any) -> Iterator[str]:
    with (root / "andmed" / f"{model._meta.label}.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            yield line.rstrip("\n")


def _value(column: Any, value: Any) -> Any:
    if value is None or isinstance(column, models.JSONField):
        return value
    if column.is_relation:
        return _value(column.target_field, value)
    if isinstance(column, models.DurationField):
        return column.to_python(str(value))
    return column.to_python(value)


def _complete(model: Any, row: dict[str, Any]) -> dict[str, Any]:
    """Columns that never left, and an account that comes back as a name only.

    Switched off, whatever it was: where people share one password and pick who
    they are, an active account could be picked without a password of its own.
    """
    if model._meta.label == "accounts.User":
        row["upn"] = f"{row['id']}@eksport.invalid"
        row["password"] = make_password(None)
        row["is_active"] = False
        row["updated_at"] = row["created_at"]
    return row


def _insert(model: Any, columns: list[Any], batch: list[dict[str, Any]]) -> None:
    instances = []
    for row in batch:
        instance = model()
        for column in columns:
            if column.attname in row:
                setattr(instance, column.attname, _value(column, row[column.attname]))
        instances.append(instance)
    query = sql.InsertQuery(model)
    # Raw: `auto_now` would otherwise write the day of the loading over the row's own.
    query.insert_values(columns, instances, raw=True)
    query.get_compiler(connection=connection).execute_sql()


class Load:
    def __init__(self, root: Path, *, say: Callable[[str], Any] = lambda line: None) -> None:
        self.root = root
        self.say = say
        self.result = Loaded()
        self.models = catalogue.exported_models()

    def run(self) -> Loaded:
        self.say("Checking the folder")
        check_unpacked(self.root)
        self._same_shape()
        with transaction.atomic():
            # Here and not before: nothing is deleted that this very moment did not show empty.
            self._empty()
            tables = [model._meta.db_table for model in self.models]
            with connection.cursor() as cursor:
                guarded = self._guards(cursor, tables)
                for table in guarded:
                    cursor.execute(f"ALTER TABLE {_quoted(table)} DISABLE TRIGGER USER")
                # What the migrations put there: the export has its own.
                for table in tables:
                    cursor.execute(f"DELETE FROM {_quoted(table)}")  # noqa: S608
            for model in self.models:
                self._table(model)
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
                for statement in connection.ops.sequence_reset_sql(no_style(), list(self.models)):
                    cursor.execute(statement)
                for table in guarded:
                    cursor.execute(f"ALTER TABLE {_quoted(table)} ENABLE TRIGGER USER")
        self._files()
        self._compare()
        return self.result

    def _same_shape(self) -> None:
        told = json.loads((self.root / "andmed" / "versioon.json").read_text(encoding="utf-8"))
        if told["vorming"] != FORMAT_VERSION:
            raise CannotLoad(f"format {told['vorming']}, and this reads {FORMAT_VERSION}")
        if told["migratsioonid"] != applied_migrations():
            raise CannotLoad(
                f"the tables have changed since the export. Load it with revision "
                f"{told['juristid']}, then migrate."
            )

    def _empty(self) -> None:
        tables = [apps.get_model(label)._meta.db_table for label in _MUST_BE_EMPTY]
        with connection.cursor() as cursor:
            # Nobody writes between this look and the deleting.
            names = ", ".join(map(_quoted, tables))
            cursor.execute(f"LOCK TABLE {names} IN SHARE ROW EXCLUSIVE MODE")
        for label in _MUST_BE_EMPTY:
            if apps.get_model(label)._base_manager.exists():
                raise CannotLoad(f"the database is not empty: {label} has rows")

    @staticmethod
    def _guards(cursor: Any, tables: list[str]) -> list[str]:
        cursor.execute(
            "SELECT DISTINCT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "WHERE NOT t.tgisinternal AND c.relname = ANY(%s) ORDER BY 1",
            [tables],
        )
        return [name for (name,) in cursor.fetchall()]

    def _table(self, model: Any) -> None:
        columns = [column for column in model._meta.concrete_fields if not column.generated]
        size = 1 if model._meta.label in catalogue.LARGE_ROWS else BATCH
        batch: list[dict[str, Any]] = []
        for line in _lines(self.root, model):
            batch.append(_complete(model, json.loads(line)))
            self.result.rows += 1
            if len(batch) == size:
                _insert(model, columns, batch)
                batch = []
        if batch:
            _insert(model, columns, batch)
        self.result.tables += 1

    def _files(self) -> None:
        self.say("Storing the files")
        only_in_folder: dict[str, dict[str, str]] = {}
        absent: dict[tuple[str, str], str] = {}
        with (self.root / "failid.csv").open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle, delimiter=";"):
                if row["markus"]:
                    absent[row["kirje"], row["kirje_id"]] = f"{row['nimi']}: {row['markus']}"
                    continue
                if row["kirje"] not in _KEYS:
                    only_in_folder[row["kirje_id"]] = row
                    continue
                name, alias = _KEYS[row["kirje"]]
                record = apps.get_model(row["kirje"])._base_manager.filter(pk=row["kirje_id"])
                key = record.values_list(name, flat=True).get()
                storage = storages[alias]
                if not storage.exists(key):
                    with (self.root / row["tee"]).open("rb") as source:
                        kept = storage.save(key, File(source))
                    if kept != key:
                        self.result.problems.append(f"{key}: stored as {kept}")
                stored = open_stored(storage, key)
                if stored is None or (row["sha256"] and _digest(stored) != row["sha256"]):
                    self.result.problems.append(f"{key}: not the exported content")
                self.result.files += 1
        # A OneNote page's file has no place of its own in the store: it is here when
        # a document holds the same content, and otherwise only in the folder.
        documents = apps.get_model("documents.DocumentVersion")._base_manager
        stored_contents = set(documents.values_list("sha256", flat=True))
        for pk, row in only_in_folder.items():
            if row["sha256"] not in stored_contents:
                absent[row["kirje"], pk] = f"{row['nimi']}: only in the export, {row['tee']}"
        self.result.absent = sorted(absent.values())

    def _compare(self) -> None:
        """The loaded tables, exported again in memory, against the export's own lines."""
        self.say("Comparing every row")
        for model in self.models:
            here = (rows.to_json(row) for row in rows.table_rows(model))
            different = 0
            for line in _lines(self.root, model):
                if model._meta.label == "accounts.User":
                    line = rows.to_json({**json.loads(line), "is_active": False})
                different += next(here, None) != line
            different += sum(1 for _ in here)
            if different:
                self.result.problems.append(f"{model._meta.label}: {different} rows differ")


def _quoted(name: str) -> str:
    return connection.ops.quote_name(name)


def _digest(handle: Any) -> str:
    digest = hashlib.sha256()
    with handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()
