"""The narrowed read's search rows, in a form the database answers quickly.

`projected_visibility_q` and `projected_derivation_q` state the rule by joining
every child table a row can come from. That is right for any scope, and slow for
a one-word search: each of thousands of matches is joined to all of them, once
for the page and once for the count. A read inside
`app.core.authorization.without_restricted` always asks the same question with no
person in it, so it is asked the other way round here: a small uncorrelated
subquery per record type says which records are out, and every other row is in.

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
from app.core.derived_visibility import replies_to_restricted_rounds
from app.core.enums import Visibility
from app.search.models import SOURCE_OVERRIDE_FIELDS, SearchDocument


def _not_left_out(field: str, column: str) -> Q:
    """The row names a record in ``field``, and that record's own override lets it in."""
    model: Any = SearchDocument._meta.get_field(field).related_model
    out = model._base_manager.exclude(**{f"{column}__in": UNRESTRICTED_OVERRIDE_VALUES})
    condition = Q(**{f"{field}__isnull": False}) & ~Q(**{f"{field}__in": out.values("pk")})
    # A reply to a restricted round, and the file captured for it (docs/adr/0162).
    if field == "external_position":
        replies = model._base_manager.filter(engagement__isnull=False).exclude(
            engagement__visibility_override__in=UNRESTRICTED_OVERRIDE_VALUES
        )
        condition &= ~Q(external_position__in=replies.values("pk"))
    elif field == "document":
        files = replies_to_restricted_rounds().filter(document__isnull=False)
        condition &= ~Q(document__in=files.values("document"))
    return condition


def normal_rows_q() -> Q:
    """The index rows a read that leaves restricted records out may see."""
    from app.matters.models import Matter

    own = Q(source_kind__in=[kind for kind, path in SOURCE_OVERRIDE_FIELDS.items() if not path])
    for kind, path in SOURCE_OVERRIDE_FIELDS.items():
        if path:
            field, column = path.split("__")
            own |= Q(source_kind=kind) & _not_left_out(field, column)
    out = Matter._base_manager.exclude(visibility=Visibility.NORMAL)
    return own & ~Q(matter__in=out.values("pk"))
