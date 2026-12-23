"""Merge AI-proposed «Tuntud ka kui» names into Teemad.

    python manage.py import_teema_aliases aliases.csv            # dry run
    python manage.py import_teema_aliases aliases.csv --apply

The CSV is UTF-8 (a byte-order mark is accepted), ``;``-separated, with the
header ``matter_id;alias`` and one name per row. ``matter_id`` is the Teema's
id, or its reference (``2023_101``, ``J-2026-001``).

**Adds, never removes.** A name the Teema already carries — in any case or
spacing — is skipped, and so is one past the cap of
`app.matters.aliases.MAX_ALIASES` or longer than the column. Every change goes
through `set_matter_aliases`, the service `Muuda teemat` uses, so it is
audited (`MATTER_ALIASES_CHANGED`, no person as actor, the file named in the
provenance). Built for a file of hundreds of rows: the Teemad are found in two
queries, written in one transaction, and their search rows rebuilt in one pass
at the end. Running the same file twice changes nothing the second time.
"""

from __future__ import annotations

import csv
import hashlib
import io
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.db.models import Q

from app.matters.aliases import ALIAS_MAX_LENGTH, MAX_ALIASES, clean_alias
from app.matters.matter_edit_services import set_matter_aliases
from app.matters.models import Matter
from app.search.indexing import indexable_matters, refresh_matters, suspend_indexing

#: What the audit payload names as the source of a change no colleague made.
PROVENANCE_SOURCE = "AI_ALIAS_IMPORT"
HEADER = ("matter_id", "alias")


def _read_rows(path: Path) -> list[tuple[int, str, str]]:
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except OSError as error:
        raise CommandError(f"Cannot read {path}: {error}") from error
    except UnicodeDecodeError as error:
        raise CommandError(f"{path} is not UTF-8: {error}") from error
    reader = csv.reader(io.StringIO(text), delimiter=";")
    rows: list[tuple[int, str, str]] = []
    header_seen = False
    for line, record in enumerate(reader, start=1):
        if not record or not any(cell.strip() for cell in record):
            continue
        if not header_seen:
            header_seen = True
            if tuple(cell.strip().lower() for cell in record[:2]) != HEADER:
                raise CommandError(f"Line {line}: the header must be «matter_id;alias».")
            continue
        if len(record) != 2:
            raise CommandError(f"Line {line}: expected two columns, matter_id;alias.")
        rows.append((line, record[0].strip(), record[1]))
    if not header_seen:
        raise CommandError(f"{path} is empty.")
    return rows


def _reference_key(value: str) -> tuple[str, int, int] | None:
    """The reference a key names, as `Matter.reference_q` reads it, or ``None``."""
    candidate = " ".join(str(value or "").split())
    native = Matter.parse_native_reference(candidate)
    if native is not None:
        return ("J", native[0], native[1])
    parsed = Matter.parse_reference(candidate.replace("-", "_").replace(" ", "_"))
    if parsed is None:
        return None
    return ("L", parsed[0], parsed[1])


def _resolve(keys: set[str]) -> dict[str, Matter]:
    """Every key the file names → its live Teema, in two queries at most.

    Ids in one ``IN``, references in one OR of their conditions; a key that is
    neither, or names nothing, is simply absent from the answer.
    """
    ids: dict[uuid.UUID, str] = {}
    references: dict[str, tuple[str, int, int]] = {}
    for key in keys:
        try:
            ids[uuid.UUID(key)] = key
            continue
        except ValueError:
            pass
        reference = _reference_key(key)
        if reference is not None:
            references[key] = reference
    found: dict[str, Matter] = {}
    if ids:
        for matter in Matter.objects.filter(pk__in=list(ids)):
            found[ids[matter.pk]] = matter
    if references:
        condition = Q()
        for kind, year, number in set(references.values()):
            if kind == "J":
                condition |= Q(native_reference_year=year, native_reference_number=number)
            else:
                condition |= Q(reference_year=year, reference_number=number)
        by_reference: dict[tuple[str, int, int], Matter] = {}
        for matter in Matter.objects.filter(condition):
            if matter.native_reference_year is not None:
                by_reference[
                    ("J", matter.native_reference_year, matter.native_reference_number or 0)
                ] = matter
            if matter.reference_year is not None:
                by_reference[("L", matter.reference_year, matter.reference_number or 0)] = matter
        for key, reference in references.items():
            if reference in by_reference:
                found[key] = by_reference[reference]
    return found


class Command(BaseCommand):
    help = (
        "Dry-run (default) or --apply a matter_id;alias CSV of «Tuntud ka kui» names: "
        "adds only, skips duplicates, respects the cap, audits and reindexes."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("csv", help="UTF-8 CSV, ';'-separated, header matter_id;alias.")
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Write nothing (the default).")
        mode.add_argument("--apply", action="store_true", help="Write the additions.")

    def handle(self, *args: Any, **options: Any) -> None:
        path = Path(options["csv"])
        apply = bool(options["apply"])
        rows = _read_rows(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        counts: Counter[str] = Counter()

        # Grouped per Teema, in file order, so each Teema is written once.
        matters = _resolve({key for _line, key, _raw in rows})
        proposed: dict[Any, list[str]] = {}
        for line, key, raw in rows:
            matter = matters.get(key)
            if matter is None:
                counts["unknown teema"] += 1
                self.stdout.write(f"  line {line}: no Teema «{key}» — skipped")
                continue
            name = clean_alias(raw)
            if not name:
                counts["empty"] += 1
                continue
            if len(name) > ALIAS_MAX_LENGTH:
                counts["too long"] += 1
                self.stdout.write(f"  line {line}: longer than {ALIAS_MAX_LENGTH} — skipped")
                continue
            proposed.setdefault(matter.pk, []).append(name)

        provenance = {
            "provenance_source": PROVENANCE_SOURCE,
            "source_file": path.name,
            "source_sha256": digest,
        }
        touched: list[Any] = []
        # One transaction; per-row reindexing suspended and done once, for the
        # Teemad actually changed, at the end (`suspend_indexing`'s contract).
        with transaction.atomic(), suspend_indexing():
            rows_now = Matter.objects.filter(pk__in=list(proposed)).order_by("pk")
            if apply:
                # The committed rows, held, so a colleague's save between
                # reading the file and writing is merged into, not undone.
                rows_now = rows_now.select_for_update(no_key=True)
            current_rows = {matter.pk: matter for matter in rows_now}
            for pk, names in proposed.items():
                matter = current_rows[pk]
                current = list(matter.aliases or [])
                known = {alias.casefold() for alias in current}
                added: list[str] = []
                for name in names:
                    if name.casefold() in known:
                        counts["already there"] += 1
                        continue
                    if len(current) + len(added) >= MAX_ALIASES:
                        counts["over the cap"] += 1
                        continue
                    known.add(name.casefold())
                    added.append(name)
                if not added:
                    continue
                counts["added"] += len(added)
                counts["teemad changed"] += 1
                self.stdout.write(
                    f"  {matter.display_reference or matter.pk}  {matter.title[:60]}"
                    f"  + {', '.join(added)}"
                )
                if apply:
                    set_matter_aliases(
                        matter=matter,
                        aliases=[*current, *added],
                        actor=None,
                        provenance=provenance,
                    )
                    touched.append(pk)
            if touched:
                refresh_matters(indexable_matters().filter(pk__in=touched))

        mode = "APPLIED" if apply else "DRY RUN (nothing written)"
        self.stdout.write(self.style.MIGRATE_HEADING(f"Teema aliases — {mode}"))
        self.stdout.write(f"  file          {path.name}")
        self.stdout.write(f"  sha256        {digest}")
        self.stdout.write(f"  rows          {len(rows)}")
        for label in (
            "teemad changed",
            "added",
            "already there",
            "over the cap",
            "too long",
            "empty",
            "unknown teema",
        ):
            self.stdout.write(f"  {label:<14}{counts[label]}")
        if not apply and counts["added"]:
            self.stdout.write("To write these additions: --apply")
