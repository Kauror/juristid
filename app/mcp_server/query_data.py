"""`query_data`: structured, read-only counts and groupings over a fixed catalogue (docs/adr/0248).

Not SQL. A caller names an *entity* from a catalogue written here, in code, and then fields of that
entity: filters (field, operator, value), up to two group-by fields (a date field may be cut to a
year, month or day) and a few metrics. Nothing else reaches the database: an unknown entity, field,
operator or value is refused before any query is built.

Four rules keep it from being a second way into the data:

* **Rows are scoped first.** Each entity starts from the queryset the app itself reads that record
  through (`Matter.objects.visible_to(user)`, `Submission.objects.visible_to(user)` ... or the
  audience rule of the page the records belong to), *before* any filter, grouping or count, so a
  count can never include a record `get_matter` would refuse the caller.
* **Aggregates only.** The tool returns numbers by group; it returns no record text, no titles,
  no notes. A row-level question goes to `list_matters`, `search_everything` or `get_matter`.
* **Bounded.** At most 8 filters, 2 group-by fields, 4 metrics and 100 groups, and the
  `mcp` role's own statement timeout; a query that is too expensive is refused with a hint.
* **Logged.** Every call writes one line to the ``app.mcp_server.queries`` logger: who, which
  entity, the filters, the grouping, how many groups, how long. (The transport already logs the
  tool call itself, `app.mcp_server.calls`.)

A count here is a count of *records as stored*. Statistika applies its own population rules
(`app.reporting`), so an official figure comes from `get_opinion_statistics` or `get_metric`; every
answer says so.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from django.db import OperationalError
from django.db.models import (
    Avg,
    BooleanField,
    Case,
    Count,
    DateField,
    Exists,
    Expression,
    F,
    FilteredRelation,
    Max,
    Min,
    OuterRef,
    Q,
    QuerySet,
    Sum,
    Value,
    When,
)
from django.db.models.functions import Coalesce, TruncDate, TruncMonth, TruncYear

from app.core.statement_timeout import bounded_statement_timeout

query_log = logging.getLogger("app.mcp_server.queries")

MAX_FILTERS = 8
MAX_GROUP_BY = 2
MAX_METRICS = 4
MAX_GROUPS = 100
DEFAULT_GROUPS = 50
#: What a saved table on a board reads (`every_group`): one more than it draws, to know of a cut.
SAVED_GROUPS = 201
MAX_TEXT_VALUE = 200
MAX_IN_VALUES = 50
#: A query is cut off after this long (`bounded_statement_timeout`), tighter than the role's 60 s.
STATEMENT_TIMEOUT_MS = 8000

#: The operators each field kind accepts.
OPERATORS: dict[str, tuple[str, ...]] = {
    "text": ("eq", "ne", "in", "contains", "is_null"),
    "enum": ("eq", "ne", "in", "is_null"),
    "int": ("eq", "ne", "in", "gt", "gte", "lt", "lte", "is_null"),
    "date": ("eq", "gt", "gte", "lt", "lte", "is_null"),
    "bool": ("eq",),
}
GRANULARITIES = ("day", "month", "year")
METRICS = ("count", "count_distinct", "min", "max", "sum", "avg")

CAVEAT = (
    "A count of records as stored, scoped to what the caller may open. Statistika applies its own "
    "population rules: for official figures use get_opinion_statistics or get_metric."
)
#: How a filter on a multi-valued field reads (A-14); the entities that have one repeat it.
MULTI_FILTER_NOTE = (
    "A filter on a multi-valued field tests the whole record: eq, in and contains match a record "
    "with at least one such value; ne keeps only records with no such value; is_null true means "
    "no values at all. Grouping by that field still shows all of a matching record's values."
)


class QueryError(Exception):
    """A refused query. The text is safe to show the caller: it names the catalogue, not data."""


@dataclass(frozen=True)
class Field:
    name: str
    kind: str  # text | enum | int | date | bool
    path: str  # the ORM path (or alias) the value is read from
    label: str
    expr: Callable[[], Expression] | None = None  # an expression, where the path is not enough
    choices: Callable[[], Mapping[str, str]] | None = None  # enum values -> Estonian labels
    groupable: bool = True
    multi: bool = False  # a many-to-many: a record may fall in several groups
    numeric: bool = False  # may be summed or averaged (a quantity, not a code or a year)
    #: Named, conditioned joins the path starts from; only made where the field is used.
    joins: Callable[[], dict[str, FilteredRelation]] | None = None

    def operators(self) -> tuple[str, ...]:
        return OPERATORS[self.kind]


@dataclass(frozen=True)
class Entity:
    name: str
    label: str
    description: str
    fields: tuple[Field, ...]
    base: Callable[[Any, bool], QuerySet[Any]]
    gate: Callable[[Any], None] | None = None
    note: str = ""
    by_name: dict[str, Field] = field(init=False, repr=False, default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "by_name", {f.name: f for f in self.fields})


def _choices(enum: Any) -> Callable[[], Mapping[str, str]]:
    return lambda: {str(value): str(label) for value, label in enum.choices}


def _day_of(path: str) -> Callable[[], Expression]:
    return lambda: TruncDate(path)


def _matter_year(prefix: str = "") -> Callable[[], Expression]:
    """The year in the reference a Teema is shown by, however it was numbered.

    An imported Teema carries `reference_year`, one numbered here `native_reference_year`
    (J-2026-…); the register's own year filter reads both, so a count by year does too.
    """
    return lambda: Coalesce(f"{prefix}reference_year", f"{prefix}native_reference_year")


def _addressee_rows() -> dict[str, FilteredRelation]:
    """Only whom an opinion was sent to: an organisation copied in is not an addressee.

    The rule of `SubmissionRecipientQuerySet.addressees`, as a join.
    """
    from app.submissions.enums import RecipientRole

    return {
        "addressee_rows": FilteredRelation(
            "recipient_rows", condition=Q(recipient_rows__role=RecipientRole.ADDRESSEE)
        )
    }


# -- entities -------------------------------------------------------------------------------------


def _matters(user: Any, include_test: bool) -> QuerySet[Any]:
    from app.matters.enums import MatterDataClass
    from app.matters.models import Matter

    # Every record mode, current work and the register archive alike, as Statistika counts
    # them: the FULL-only base left out 90 of 2026's 297 Teemad (audit A-1, 19.12).
    # The OneNote archive Teemad are found by search and address, never counted (ADR 0285).
    queryset = Matter.objects.visible_to(user).without_onenote_archive()
    if not include_test:
        queryset = queryset.filter(data_class=MatterDataClass.REAL)
    return queryset


def _counted(rows: QuerySet[Any]) -> QuerySet[Any]:
    """Without the records of the OneNote archive Teemad (ADR 0285)."""
    from app.matters.models import Matter

    return rows.exclude(matter__in=Matter.objects.onenote_archive())


def _opinions(user: Any, include_test: bool) -> QuerySet[Any]:
    from app.matters.enums import MatterDataClass
    from app.submissions.models import Submission

    queryset = _counted(Submission.objects.visible_to(user).historically_sent())
    if not include_test:
        queryset = queryset.filter(matter__data_class=MatterDataClass.REAL)
    return queryset


def _important_dates(user: Any, include_test: bool) -> QuerySet[Any]:
    from app.intelligence.models import MatterImportantDate
    from app.matters.enums import MatterDataClass

    queryset = _counted(MatterImportantDate.objects.visible_to(user))
    if not include_test:
        queryset = queryset.filter(matter__data_class=MatterDataClass.REAL)
    return queryset


def _engagements(user: Any, include_test: bool) -> QuerySet[Any]:
    from app.matters.enums import MatterDataClass
    from app.matters.models import MatterEngagement

    queryset = _counted(MatterEngagement.objects.visible_to(user))
    if not include_test:
        queryset = queryset.filter(matter__data_class=MatterDataClass.REAL)
    return queryset


def _candidates(user: Any, include_test: bool) -> QuerySet[Any]:
    from app.mcp_server import access

    return access.candidates()


def _findings(user: Any, include_test: bool) -> QuerySet[Any]:
    from app.matters.enums import MatterDataClass
    from app.register_watch import watch

    queryset = watch.pending_for(user)
    if not include_test:
        queryset = queryset.filter(matter__data_class=MatterDataClass.REAL)
    return queryset


def _candidate_gate(user: Any) -> None:
    from app.mcp_server import access

    if not access.may_read_candidates(user):
        raise LookupError  # the reader answers as an unknown record


def _catalogue() -> dict[str, Entity]:
    from app.intelligence.enums import FactStatus, ImportantDateKind
    from app.matters.enums import EngagementKind, MatterOrigin, RecordMode
    from app.register_watch.models import CandidateStatus, FindingStatus, Relevance, Strength
    from app.submissions.enums import NOT_AN_OPINION_KINDS, SubmissionKind, SubmissionStatus
    from app.workflow.enums import Disposition, Track

    owner = Field("owner", "text", "owner__display_name", "Vastutaja")
    entities = [
        Entity(
            "matters",
            "Teemad",
            "Matters (teemad) of the register: current and closed work and the register archive "
            "(record_mode), as Statistika counts them; real data only by default.",
            (
                Field(
                    "year",
                    "int",
                    "reference_year",
                    "Teema aasta (viite aasta)",
                    expr=_matter_year(),
                ),
                Field(
                    "title", "text", "title", "Pealkiri (only to filter by a word)", groupable=False
                ),
                Field("stage", "text", "stage__label_et", "Hetkeseis"),
                owner,
                Field("is_open", "bool", "is_open", "Avatud"),
                Field(
                    "record_mode",
                    "enum",
                    "record_mode",
                    "Kirje liik (täielik või arhiiv)",
                    choices=_choices(RecordMode),
                ),
                Field(
                    "disposition",
                    "enum",
                    "disposition",
                    "Lõpetamise põhjus",
                    choices=_choices(Disposition),
                ),
                Field("track", "enum", "track", "Menetlusliik", choices=_choices(Track)),
                Field("origin", "enum", "origin", "Päritolu", choices=_choices(MatterOrigin)),
                Field("received", "date", "received_date", "Saabunud"),
                Field("closed", "date", "closed_at", "Suletud", expr=_day_of("closed_at")),
                Field("reporting_year", "int", "reporting_year", "Aruandeaasta"),
                Field(
                    "addressee",
                    "text",
                    "addressee_organisation__name",
                    "Adressaat (organisatsioon)",
                ),
                Field(
                    "sender",
                    "text",
                    "source_organisations__name",
                    "Saatja (organisatsioon)",
                    multi=True,
                ),
                Field("policy_area", "text", "policy_areas__name_et", "Valdkond", multi=True),
                Field("tag", "text", "tags__name_et", "Silt", multi=True),
            ),
            _matters,
            note="Group by a multi-valued field (sender, policy_area, tag) and a matter counts "
            "once in each of its groups: the groups can add up to more than the matching records. "
            + MULTI_FILTER_NOTE,
        ),
        Entity(
            "opinions",
            "Saadetud arvamused",
            "Sent submissions (opinions and official replies), whatever their state now: a "
            "withdrawn or superseded opinion was still sent.",
            (
                Field("kind", "enum", "kind", "Liik", choices=_choices(SubmissionKind)),
                Field("status", "enum", "status", "Olek", choices=_choices(SubmissionStatus)),
                Field("sent", "date", "sent_at", "Saadetud", expr=_day_of("sent_at")),
                Field(
                    "is_opinion",
                    "bool",
                    "is_opinion",
                    "On arvamus (mitte ametlik «märkusteta» vastus)",
                    expr=lambda: Case(
                        When(kind__in=sorted(NOT_AN_OPINION_KINDS), then=Value(False)),
                        default=Value(True),
                        output_field=BooleanField(),
                    ),
                ),
                Field("lawyer", "text", "matter__owner__display_name", "Teema vastutaja"),
                Field(
                    "matter_year",
                    "int",
                    "matter__reference_year",
                    "Teema aasta",
                    expr=_matter_year("matter__"),
                ),
                Field(
                    "recipient",
                    "text",
                    "addressee_rows__organisation__name",
                    "Adressaat (organisatsioon)",
                    multi=True,
                    joins=_addressee_rows,
                ),
                Field(
                    "policy_area", "text", "matter__policy_areas__name_et", "Valdkond", multi=True
                ),
            ),
            _opinions,
            note="Raw records. For the official figures of Statistika use get_opinion_statistics. "
            + MULTI_FILTER_NOTE,
        ),
        Entity(
            "important_dates",
            "Olulised tähtajad ja kuupäevad",
            "Important dates and deadlines recorded on matters (Oluline tähtaeg).",
            (
                Field("kind", "enum", "kind", "Liik", choices=_choices(ImportantDateKind)),
                Field("status", "enum", "status", "Olek", choices=_choices(FactStatus)),
                Field("date", "date", "date_value", "Kuupäev"),
                Field("lawyer", "text", "matter__owner__display_name", "Teema vastutaja"),
                Field(
                    "matter_year",
                    "int",
                    "matter__reference_year",
                    "Teema aasta",
                    expr=_matter_year("matter__"),
                ),
            ),
            _important_dates,
            note="Every recorded date is counted, a cancelled or replaced one too: filter on "
            "status for the ones in force.",
        ),
        Entity(
            "engagements",
            "Kaasamised",
            "Consultations and feedback rounds (Kaasamine) on matters.",
            (
                Field("kind", "enum", "kind", "Liik", choices=_choices(EngagementKind)),
                Field("occurred", "date", "occurred_on", "Kuupäev"),
                Field("responses", "int", "response_count", "Vastuseid", numeric=True),
                Field("lawyer", "text", "matter__owner__display_name", "Teema vastutaja"),
                Field(
                    "matter_year",
                    "int",
                    "matter__reference_year",
                    "Teema aasta",
                    expr=_matter_year("matter__"),
                ),
            ),
            _engagements,
        ),
        Entity(
            "draft_candidates",
            "Uued eelnõud (Monitooring)",
            "Draft candidates found in the registers. Only for a caller the Monitooring page is "
            "open to (the head, or everybody once the head opened it).",
            (
                Field("status", "enum", "status", "Olek", choices=_choices(CandidateStatus)),
                Field(
                    "strength",
                    "enum",
                    "strength",
                    "Mudeli hinnang (arvamus, mitte fakt)",
                    choices=_choices(Strength),
                ),
                Field(
                    "listed", "date", "listed_at", "Nimekirja jõudnud", expr=_day_of("listed_at")
                ),
            ),
            _candidates,
            gate=_candidate_gate,
        ),
        Entity(
            "register_findings",
            "Registriteleiud (ootel)",
            "Pending register documents on open matters the caller may open: not facts about the "
            "matter, not yet added by a lawyer.",
            (
                Field(
                    "relevance",
                    "enum",
                    "relevance",
                    "Mudeli hinnang (arvamus, mitte fakt)",
                    choices=_choices(Relevance),
                ),
                Field("status", "enum", "status", "Olek", choices=_choices(FindingStatus)),
                Field("date", "date", "occurred_on", "Dokumendi kuupäev"),
                Field("lawyer", "text", "matter__owner__display_name", "Teema vastutaja"),
            ),
            _findings,
            note="Findings the model judged unrelated to their matter are counted too: filter on "
            "relevance to leave them out, as get_matter does.",
        ),
    ]
    return {entity.name: entity for entity in entities}


_CATALOGUE: dict[str, Entity] | None = None


def catalogue() -> dict[str, Entity]:
    global _CATALOGUE
    if _CATALOGUE is None:
        _CATALOGUE = _catalogue()
    return _CATALOGUE


def describe() -> dict[str, Any]:
    """The whole catalogue, as the tool answers a call that names no entity."""
    return {
        "operators": {kind: list(ops) for kind, ops in OPERATORS.items()},
        "metrics": list(METRICS),
        "date_granularity": list(GRANULARITIES),
        "limits": {
            "filters": MAX_FILTERS,
            "group_by": MAX_GROUP_BY,
            "metrics": MAX_METRICS,
            "groups": MAX_GROUPS,
        },
        "caveat": CAVEAT,
        "entities": [
            {
                "entity": entity.name,
                "label": entity.label,
                "description": entity.description,
                "note": entity.note or None,
                "fields": [
                    {
                        "field": f.name,
                        "kind": f.kind,
                        "label": f.label,
                        "operators": list(f.operators()),
                        "groupable": f.groupable,
                        "multi_valued": f.multi,
                        "numeric": f.numeric,
                        "values": dict(f.choices()) if f.choices is not None else None,
                    }
                    for f in entity.fields
                ],
            }
            for entity in catalogue().values()
        ],
    }


# -- parsing --------------------------------------------------------------------------------------


def _field(entity: Entity, name: Any) -> Field:
    if not isinstance(name, str) or name not in entity.by_name:
        raise QueryError(
            f"Unknown field for {entity.name}. Fields: " + ", ".join(sorted(entity.by_name)) + "."
        )
    return entity.by_name[name]


def _typed(f: Field, value: Any) -> Any:
    if f.kind == "bool":
        if not isinstance(value, bool):
            raise QueryError(f"{f.name} takes true or false.")
        return value
    if f.kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise QueryError(f"{f.name} takes a whole number.")
        return value
    if f.kind == "date":
        if not isinstance(value, str):
            raise QueryError(f"{f.name} takes a date, YYYY-MM-DD.")
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise QueryError(f"{f.name} takes a date, YYYY-MM-DD.") from exc
    if not isinstance(value, str) or not value.strip():
        raise QueryError(f"{f.name} takes a non-empty text.")
    text = value.strip()
    if len(text) > MAX_TEXT_VALUE:
        raise QueryError(f"{f.name}: the text is too long.")
    if f.kind == "enum" and f.choices is not None and text not in f.choices():
        raise QueryError(f"{f.name} must be one of: " + ", ".join(sorted(f.choices())) + ".")
    return text


@dataclass(frozen=True)
class _Filter:
    field: Field
    op: str
    value: Any


def _parse_filters(entity: Entity, raw: Any) -> list[_Filter]:
    if raw is None:
        return []
    if not isinstance(raw, Sequence) or isinstance(raw, str) or len(raw) > MAX_FILTERS:
        raise QueryError(f"filters is a list of at most {MAX_FILTERS} filters.")
    parsed: list[_Filter] = []
    for item in raw:
        if not isinstance(item, Mapping) or not {"field", "op"} <= set(item) <= {
            "field",
            "op",
            "value",
        }:
            raise QueryError("A filter is {field, op, value}.")
        f = _field(entity, item["field"])
        op = item["op"]
        if op not in f.operators():
            raise QueryError(f"{f.name} ({f.kind}) accepts: " + ", ".join(f.operators()) + ".")
        value = item.get("value")
        if op == "is_null":
            if not isinstance(value, bool):
                raise QueryError("is_null takes true or false.")
        elif op == "in":
            if (
                not isinstance(value, Sequence)
                or isinstance(value, str)
                or not 1 <= len(value) <= MAX_IN_VALUES
            ):
                raise QueryError(f"in takes a list of 1 to {MAX_IN_VALUES} values.")
            value = [_typed(f, each) for each in value]
        else:
            value = _typed(f, value)
            if op == "contains" and len(value) < 2:
                raise QueryError("contains takes at least two characters.")
        parsed.append(_Filter(f, op, value))
    return parsed


@dataclass(frozen=True)
class _Group:
    field: Field
    granularity: str | None

    @property
    def key(self) -> str:
        return self.field.name + (f":{self.granularity}" if self.granularity else "")


def _parse_group_by(entity: Entity, raw: Any) -> list[_Group]:
    if raw is None:
        return []
    if not isinstance(raw, Sequence) or isinstance(raw, str) or len(raw) > MAX_GROUP_BY:
        raise QueryError(f"group_by is a list of at most {MAX_GROUP_BY} fields.")
    groups: list[_Group] = []
    for item in raw:
        name, _, cut = str(item).partition(":")
        f = _field(entity, name)
        if not f.groupable:
            raise QueryError(f"{f.name} cannot be grouped by.")
        if cut and (f.kind != "date" or cut not in GRANULARITIES):
            raise QueryError("Only a date field takes :day, :month or :year.")
        group = _Group(f, cut or None)
        if any(group.key == other.key for other in groups):
            raise QueryError("group_by names a field twice.")
        groups.append(group)
    return groups


@dataclass(frozen=True)
class _Metric:
    fn: str
    field: Field | None

    @property
    def alias(self) -> str:
        return self.fn if self.field is None else f"{self.fn}_{self.field.name}"


def _parse_metrics(entity: Entity, raw: Any) -> list[_Metric]:
    if raw is None:
        return [_Metric("count", None)]
    if not isinstance(raw, Sequence) or isinstance(raw, str) or not 1 <= len(raw) <= MAX_METRICS:
        raise QueryError(f"metrics is a list of 1 to {MAX_METRICS} metrics.")
    metrics: list[_Metric] = []
    for item in raw:
        if not isinstance(item, Mapping) or not {"fn"} <= set(item) <= {"fn", "field"}:
            raise QueryError("A metric is {fn, field}.")
        fn = item["fn"]
        if fn not in METRICS:
            raise QueryError("fn must be one of: " + ", ".join(METRICS) + ".")
        if fn == "count":
            if item.get("field") is not None:
                raise QueryError("count counts records and takes no field.")
            metric = _Metric("count", None)
        else:
            f = _field(entity, item.get("field"))
            if fn in ("sum", "avg") and not f.numeric:
                raise QueryError(f"{fn} works on quantities only, and {f.name} is not one.")
            if fn in ("min", "max") and f.kind not in ("int", "date"):
                raise QueryError(f"{fn} works on number and date fields.")
            if f.kind == "bool":
                raise QueryError(f"{fn} does not work on a true/false field.")
            metric = _Metric(fn, f)
        if any(metric.alias == other.alias for other in metrics):
            raise QueryError("metrics names a metric twice.")
        metrics.append(metric)
    return metrics


# -- building -------------------------------------------------------------------------------------


def _alias(f: Field) -> str:
    return f"q_{f.name}"


def _expression(f: Field) -> Any:
    return f.expr() if f.expr is not None else F(f.path)


def _condition(alias: str, flt: _Filter) -> Q:
    op, value = flt.op, flt.value
    if op == "is_null":
        missing = Q(**{f"{alias}__isnull": True})
        if flt.field.kind in ("text", "enum"):
            # An unset choice or text is stored as "" as often as NULL: both are «none».
            missing |= Q(**{f"{alias}__exact": ""})
        return missing if value else ~missing
    if op == "contains":
        return Q(**{f"{alias}__icontains": value})
    lookup = {"eq": "exact", "in": "in", "gt": "gt", "gte": "gte", "lt": "lt", "lte": "lte"}
    if op == "ne":
        return ~Q(**{f"{alias}__exact": value}) | Q(**{f"{alias}__isnull": True})
    return Q(**{f"{alias}__{lookup[op]}": value})


def _record_condition(model: Any, flt: _Filter) -> Q:
    """A filter on a multi-valued field, tested on the record as a whole (A-14).

    Annotating the relation and filtering the joined rows tests one value at a time: a matter
    tagged X and Y survives «tag ne X» through its Y row, and «tag eq X» with «tag eq Y» can
    never both hold on one row. Here each filter asks its own question of the record instead:

    * ``eq`` / ``in`` / ``contains``: at least one of its values matches;
    * ``ne``: none of its values equals the value (a record with no values passes, as a
      single-valued ``ne`` passes an empty field);
    * ``is_null``: true, it has no values; false, it has at least one.

    The subquery only narrows the outer queryset, which is already scoped to what the caller may
    open, so it reaches no record the caller could not count anyway.
    """
    path, op, value = flt.field.path, flt.op, flt.value
    related = model._base_manager.filter(pk=OuterRef("pk"))
    if flt.field.joins is not None:
        related = related.annotate(**flt.field.joins())
    if op == "is_null":
        has_any = Exists(related.filter(**{f"{path}__isnull": False}))
        return ~Q(has_any) if value else Q(has_any)
    lookup = {"eq": "exact", "ne": "exact", "in": "in", "contains": "icontains"}[op]
    matches = Exists(related.filter(**{f"{path}__{lookup}": value}))
    return ~Q(matches) if op == "ne" else Q(matches)


def _group_expression(group: _Group) -> Any:
    base = F(_alias(group.field))
    if group.granularity == "year":
        return TruncYear(base, output_field=DateField())
    if group.granularity == "month":
        return TruncMonth(base, output_field=DateField())
    return base


def _aggregate(metric: _Metric) -> Any:
    if metric.field is None:
        return Count("pk", distinct=True)
    column = F(_alias(metric.field))
    return {
        "count_distinct": lambda: Count(column, distinct=True),
        "min": lambda: Min(column),
        "max": lambda: Max(column),
        "sum": lambda: Sum(column),
        "avg": lambda: Avg(column),
    }[metric.fn]()


def _jsonable(value: Any) -> Any:
    return value.isoformat() if isinstance(value, date) else value


def run(user: Any, spec: Mapping[str, Any]) -> dict[str, Any]:
    """Validate ``spec`` against the catalogue, run it as ``user``, answer in aggregates."""
    started = time.monotonic()
    name = spec.get("entity")
    if name is None:
        return describe()
    cat = catalogue()
    if not isinstance(name, str) or name not in cat:
        raise QueryError("Unknown entity. Entities: " + ", ".join(sorted(cat)) + ".")
    entity = cat[name]
    if entity.gate is not None:
        entity.gate(user)  # LookupError: the page is not open to this caller
    filters = _parse_filters(entity, spec.get("filters"))
    groups = _parse_group_by(entity, spec.get("group_by"))
    metrics = _parse_metrics(entity, spec.get("metrics"))
    limit = spec.get("limit", DEFAULT_GROUPS)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_GROUPS:
        raise QueryError(f"limit is a whole number from 1 to {MAX_GROUPS}.")
    if spec.get("every_group") is True:
        limit = SAVED_GROUPS
    include_test = spec.get("include_test_data", False)
    if not isinstance(include_test, bool):
        raise QueryError("include_test_data takes true or false.")

    used = {flt.field for flt in filters} | {g.field for g in groups}
    used |= {m.field for m in metrics if m.field is not None}
    if any(
        m.field is not None and m.field.numeric for m in metrics if m.fn in ("sum", "avg")
    ) and any(f.multi for f in used):
        raise QueryError("sum and avg cannot be combined with a multi-valued field.")

    order = _parse_order(spec.get("order_by"), groups, metrics)

    # A multi-valued field is joined only where its values are grouped or measured; a filter on
    # one is a question about the whole record (`_record_condition`), not about a joined row.
    joined = {g.field for g in groups} | {m.field for m in metrics if m.field is not None}
    joined |= {flt.field for flt in filters if not flt.field.multi}
    queryset = entity.base(user, include_test)
    for f in joined:
        if f.joins is not None:
            queryset = queryset.annotate(**f.joins())
    queryset = queryset.annotate(**{_alias(f): _expression(f) for f in joined})
    for flt in filters:
        if flt.field.multi:
            queryset = queryset.filter(_record_condition(queryset.model, flt))
        else:
            queryset = queryset.filter(_condition(_alias(flt.field), flt))

    started_db = time.monotonic()
    try:
        with bounded_statement_timeout(STATEMENT_TIMEOUT_MS):
            matching = queryset.values("pk").distinct().count()
            if groups:
                keys = {f"g{index}": _group_expression(g) for index, g in enumerate(groups)}
                grouped = (
                    queryset.annotate(**keys)
                    .values(*keys)
                    .annotate(**{m.alias: _aggregate(m) for m in metrics})
                )
                grouped = grouped.order_by(*order.sql(keys))
                rows = list(grouped[: limit + 1])
                truncated = len(rows) > limit
                rows = rows[:limit]
            else:
                total = queryset.aggregate(**{m.alias: _aggregate(m) for m in metrics})
                rows = [total]
                truncated = False
    except OperationalError as exc:
        if "statement timeout" in str(exc) or "canceling statement" in str(exc):
            raise QueryError(
                "The query took too long. Narrow it with a filter (a date range or a year) "
                "or group by fewer fields."
            ) from exc
        raise

    labels = {g.key: (g.field.choices() if g.field.choices else None) for g in groups}
    out_rows: list[dict[str, Any]] = []
    for row in rows:
        shaped: dict[str, Any] = {}
        for index, g in enumerate(groups):
            value = row[f"g{index}"]
            shaped[g.key] = _jsonable(value)
            if labels[g.key] is not None and value is not None:
                shaped[f"{g.key}_label"] = labels[g.key].get(str(value))  # type: ignore[union-attr]
        for m in metrics:
            shaped[m.alias] = _jsonable(row[m.alias])
        out_rows.append(shaped)

    answer = {
        "entity": entity.name,
        "filters": [
            {"field": f.field.name, "op": f.op, "value": _jsonable(f.value)} for f in filters
        ],
        "group_by": [g.key for g in groups],
        "metrics": [m.alias for m in metrics],
        "matching_records": matching,
        "row_count": len(out_rows),
        "truncated": truncated,
        "truncated_note": (
            f"Only the first {limit} groups are shown, by the order asked for; narrow with a "
            "filter or raise limit (at most " + str(MAX_GROUPS) + ")."
            if truncated
            else None
        ),
        "note": entity.note or None,
        "caveat": CAVEAT,
        "include_test_data": include_test,
        "rows": out_rows,
    }
    query_log.info(
        "mcp_query_data %s",
        json.dumps(
            {
                "user_id": str(getattr(user, "pk", "")),
                "entity": entity.name,
                "filters": answer["filters"],
                "group_by": answer["group_by"],
                "metrics": answer["metrics"],
                "limit": limit,
                "include_test_data": include_test,
                "matching_records": matching,
                "rows": len(out_rows),
                "db_ms": round((time.monotonic() - started_db) * 1000),
                "total_ms": round((time.monotonic() - started) * 1000),
            },
            sort_keys=True,
            default=str,
        ),
    )
    return answer


def _parse_order(raw: Any, groups: list[_Group], metrics: list[_Metric]) -> _OrderSpec:
    return _OrderSpec(raw, groups, metrics)


class _OrderSpec:
    """`order_by`: a list of ``{key, direction}``; default is the first metric, descending."""

    def __init__(self, raw: Any, groups: list[_Group], metrics: list[_Metric]) -> None:
        self.groups = [g.key for g in groups]
        self.metrics = [m.alias for m in metrics]
        if raw is None:
            self.items = [(self.metrics[0], True)] if self.groups else []
            return
        if (
            not isinstance(raw, Sequence)
            or isinstance(raw, str)
            or len(raw) > MAX_GROUP_BY + MAX_METRICS
        ):
            raise QueryError("order_by is a list of {key, direction}.")
        items: list[tuple[str, bool]] = []
        for item in raw:
            if not isinstance(item, Mapping) or not {"key"} <= set(item) <= {"key", "direction"}:
                raise QueryError("An order is {key, direction}.")
            key = item["key"]
            if key not in self.groups and key not in self.metrics:
                raise QueryError(
                    "order_by key must be a group_by field or a metric: "
                    + ", ".join([*self.groups, *self.metrics])
                    + "."
                )
            direction = item.get("direction", "desc")
            if direction not in ("asc", "desc"):
                raise QueryError("direction is asc or desc.")
            items.append((key, direction == "desc"))
        self.items = items

    def sql(self, keys: Mapping[str, Any]) -> list[Any]:
        names = dict(zip(self.groups, keys, strict=True))
        ordered: list[Any] = []
        for key, descending in self.items:
            column = names.get(key, key)
            ordered.append(
                F(column).desc(nulls_last=True) if descending else F(column).asc(nulls_last=True)
            )
        # A deterministic tie-break: the groups themselves.
        ordered.extend(F(column).asc(nulls_last=True) for column in keys)
        return ordered
