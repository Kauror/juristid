"""The narrowed read's search rows, in a form the database answers quickly.

`projected_visibility_q` and `projected_derivation_q` state the rule by joining
every child table a row can come from. That is right for any scope, and slow for
a one-word search: each of thousands of matches is joined to all of them, once
for the page and once for the count. A read inside
`app.core.authorization.without_restricted` always asks the same question with no
person in it, so it is asked the other way round here: a small uncorrelated
subquery per record type says which records are out, and every other row is in.
The documents that came with a restricted record are read just before it, by name.

The rows are the same, which `tests/test_search_read_scope.py` holds for every
kind in the index. Everything is read live on every search, never from what the
index stores; an override that is not one of the unrestricted values counts as
restricted; and a row of a kind `SOURCE_OVERRIDE_FIELDS` does not name, or
without the record its kind names, matches nothing. Nobody else's search comes
through here.
"""

from __future__ import annotations

from typing import Any

from django.db.models import Q

from app.core.authorization import UNRESTRICTED_OVERRIDE_VALUES
from app.core.derived_visibility import documents_restricted_by_origin
from app.core.enums import Visibility
from app.search.models import SOURCE_OVERRIDE_FIELDS, SearchDocument


def _not_left_out(field: str, column: str, held_documents: list[Any]) -> Q:
    """The row names a record in ``field``, and that record's own override lets it in."""
    model: Any = SearchDocument._meta.get_field(field).related_model
    out = model._base_manager.exclude(**{f"{column}__in": UNRESTRICTED_OVERRIDE_VALUES})
    condition = Q(**{f"{field}__isnull": False}) & ~Q(**{f"{field}__in": out.values("pk")})
    # A reply to a restricted round, and a file that came with a restricted record
    # (docs/adr/0162, docs/adr/0282).
    if field == "external_position":
        replies = model._base_manager.filter(engagement__isnull=False).exclude(
            engagement__visibility_override__in=UNRESTRICTED_OVERRIDE_VALUES
        )
        condition &= ~Q(external_position__in=replies.values("pk"))
    elif field == "document":
        condition &= ~Q(document__in=held_documents)
    return condition


def normal_rows_q() -> Q:
    """The index rows a read that leaves restricted records out may see."""
    from app.documents.models import Document
    from app.matters.models import Matter

    # Read first and named, not joined in: a recursive part keeps the database from
    # splitting a search over a common word between workers. As a rule it is empty.
    held_documents = list(
        Document._base_manager.filter(pk__in=documents_restricted_by_origin()).values_list(
            "pk", flat=True
        )
    )
    own = Q(source_kind__in=[kind for kind, path in SOURCE_OVERRIDE_FIELDS.items() if not path])
    for kind, path in SOURCE_OVERRIDE_FIELDS.items():
        if path:
            field, column = path.split("__")
            own |= Q(source_kind=kind) & _not_left_out(field, column, held_documents)
    out = Matter._base_manager.exclude(visibility=Visibility.NORMAL)
    return own & ~Q(matter__in=out.values("pk"))
