"""Turning the context back into something a person can see and remove.

The filter bar and the address bar are built from the same object, so they
cannot disagree. That is the whole reason the chips are generated here from
``ReportingContext.query_params`` rather than written into a template: a chip
that says one thing while the URL says another is worse than no chip, because
the reader believes the chip.

Which filters appear depends on the tab. Showing every dimension everywhere
would put an OneNote section picker above a submissions chart, and a filter that
cannot apply to what is on screen teaches people to distrust the ones that can
(brief 13).
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlencode

from app.accounts.naming import name_among
from app.accounts.selectors import named_owner_in, owner_filter_choices
from app.matters.enums import MatterOrigin, RecordMode
from app.reporting import context as ctx
from app.reporting.context import ReportingContext
from app.reporting.selectors.base import reporting_population
from app.reporting.selectors.historical import visible_pages
from app.taxonomy.models import PolicyArea, Tag
from app.taxonomy.vocabulary import selectable_policy_areas
from app.workflow.enums import Track
from app.workflow.models import StageVocabulary


@dataclass(frozen=True)
class Chip:
    """One active filter, and the query string that removes it."""

    label: str
    value: str
    remove_query: str


@dataclass(frozen=True)
class PeriodOption:
    key: str
    label: str
    query: str
    active: bool


#: Which contextual dimensions each tab offers, beyond the shared bar. The
#: shared bar is period, record mode, origin, owner and policy area everywhere.
TAB_FILTERS: dict[str, tuple[str, ...]] = {
    "ulevaade": (),
    "teemad": (ctx.PARAM_STAGE, ctx.PARAM_TRACK, ctx.PARAM_TAG),
    "tegevus": (ctx.PARAM_STAGE,),
    "ajalooline": (ctx.PARAM_SECTION,),
    "andmekvaliteet": (),
}

#: What a chip prints for an owner this reader's data does not name.
UNKNOWN_PERSON = "tundmatu"

_LABELS: dict[str, str] = {
    ctx.PARAM_RECORD_MODE: "Kirje liik",
    ctx.PARAM_ORIGIN: "Päritolu",
    ctx.PARAM_OWNER: "Vastutaja",
    ctx.PARAM_POLICY_AREA: "Valdkond",
    ctx.PARAM_STAGE: "Hetkeseis",
    ctx.PARAM_TRACK: "Menetlusliik",
    ctx.PARAM_TAG: "Silt",
    ctx.PARAM_SECTION: "OneNote'i sektsioon",
    ctx.PARAM_FILE_TYPE: "Failitüüp",
}


def available_years(context: ReportingContext) -> list[PeriodOption]:
    """Every year a reader may actually select, newest first.

    Built from the *authorized* population, so a year that exists only inside
    records this viewer cannot see is not offered — an empty year in a list is
    itself a disclosure.

    Restricted to `REGISTER_YEAR_ORIGINS` for the reason that constant exists: a
    OneNote-only Matter's `reporting_year` comes from when somebody last edited
    the page, and offering 2021 because a page about a 2018 draft was touched
    then would invite a reader to filter on a year nobody filed anything under.
    Those Matters stay in *Teadmata aasta* here exactly as they do in the charts
    (app/matters/enums.py, Stage-2E.1 brief 10).

    Deliberately not the quick choices. Somebody who wants 2014 should be able
    to pick 2014, not click a chart bar to discover the URL.
    """
    from app.matters.enums import REGISTER_YEAR_ORIGINS
    from app.reporting.selectors.base import visible_matters

    years = (
        visible_matters(context)
        .filter(reporting_year__isnull=False, origin__in=REGISTER_YEAR_ORIGINS)
        .values_list("reporting_year", flat=True)
        .distinct()
        .order_by("-reporting_year")
    )
    return [
        PeriodOption(
            key=str(year),
            label=str(year),
            query=urlencode(context.query_params(**{ctx.PARAM_PERIOD: str(year)})),
            active=context.period.key == str(year),
        )
        for year in years
    ]


def _display_value(context: ReportingContext, param: str, raw: str) -> str:
    """A chip shows a name, not a key. A UUID in a chip is not a filter label."""
    if param == ctx.PARAM_RECORD_MODE:
        return dict(RecordMode.choices).get(raw, raw)
    if param == ctx.PARAM_ORIGIN:
        return dict(MatterOrigin.choices).get(raw, raw)
    if param == ctx.PARAM_TRACK:
        return dict(Track.choices).get(raw, raw)
    if param == ctx.PARAM_OWNER:
        # The reporting population this context is allowed to report on, which
        # is the same boundary the owner dropdown is built from a few lines
        # below. `User.objects.filter(pk=raw)` was a directory lookup wearing a
        # filter label (AUTH-003).
        population = reporting_population(context)
        owner = named_owner_in(population, raw) if raw else None
        # The name the dropdown below shows for the same person: a first name,
        # lengthened only where two offered colleagues share it.
        return name_among(owner, owner_filter_choices(population)) if owner else UNKNOWN_PERSON
    if param == ctx.PARAM_POLICY_AREA:
        area = PolicyArea.objects.filter(key=raw).first()
        return area.name_et if area else raw
    if param == ctx.PARAM_STAGE:
        stage = StageVocabulary.objects.filter(key=raw).first()
        return stage.label_et if stage else raw
    if param == ctx.PARAM_TAG:
        tag = Tag.objects.filter(key=raw).first()
        return tag.name_et if tag else raw
    return raw


def owner_name(context: ReportingContext) -> str:
    """The person the owner filter names, as the chip used to say it; "" with none.

    A colleague who has left is not in the picker, but is still named (AUTH-003).
    """
    raw = context.query_params().get(ctx.PARAM_OWNER, "")
    return _display_value(context, ctx.PARAM_OWNER, raw) if raw else ""


def chips(context: ReportingContext) -> list[Chip]:
    """Every active filter except the period and the person, which have the bar's controls."""
    params = context.query_params()
    rows: list[Chip] = []
    for param, raw in params.items():
        # The period and the person have their own controls in the bar.
        if param in (ctx.PARAM_PERIOD, ctx.PARAM_OWNER) or not raw:
            continue
        rows.append(
            Chip(
                label=_LABELS.get(param, param),
                value=_display_value(context, param, raw),
                remove_query=urlencode(context.query_params(**{param: ""})),
            )
        )
    return rows


def all_known(context: ReportingContext) -> bool:
    """Whether every filter names something: a person here, a Valdkond, stage or tag there is.

    A page shows an unknown value as a filter that matches nothing, beside the chip that
    says so. A tile kept on «Minu statistika töölaud» asks first (docs/adr/0281): a zero
    under a filter that no longer exists would read as a count.
    """
    return not context.owner_unreadable and all(
        (
            not context.record_mode or context.record_mode in RecordMode.values,
            not context.origin or context.origin in MatterOrigin.values,
            not context.track or context.track in Track.values,
            not context.owner_id or owner_name(context) != UNKNOWN_PERSON,
            not context.policy_area_key
            or PolicyArea.objects.filter(key=context.policy_area_key).exists(),
            not context.stage_key or StageVocabulary.objects.filter(key=context.stage_key).exists(),
            not context.tag_key or Tag.objects.filter(key=context.tag_key).exists(),
        )
    )


def options(context: ReportingContext, tab: str) -> dict[str, object]:
    """The choices each select offers, limited to what this tab can use.

    The section list is built from the corpus rather than from a constant, and
    only from pages the viewer may reach: a filter offering a section that
    exists only inside restricted material would name it to somebody who may
    not see it.
    """
    contextual = TAB_FILTERS.get(tab, ())
    payload: dict[str, object] = {
        "record_modes": RecordMode.choices,
        "origins": MatterOrigin.choices,
        # A filter, not a chooser. The current department workers, plus every
        # owner genuinely represented in the population this report is built
        # from — which is how a departed colleague whose year this is stays
        # reachable, and how they stay reachable from the select rather than
        # only from a URL somebody would have to already know. Derived from
        # `reporting_population`, so the option list is bounded by what this
        # viewer may read and by nothing else: an owner who appears only on
        # restricted or development records is not named here. Read before the
        # context's own owner filter, or choosing a name would collapse the list
        # to that name (app/accounts/selectors.py, docs/adr/0036).
        "owners": owner_filter_choices(reporting_population(context)),
        # The governed vocabulary, read from the one function that answers
        # "which Valdkonnad may somebody choose today" — including its reviewed
        # order. Assembled here independently, this filter drifted from Uus
        # teema by an ordering and would have drifted from it by a *label* the
        # first time one was withdrawn (app/taxonomy/vocabulary.py,
        # Uus teema redesign §7.1).
        "policy_areas": selectable_policy_areas(),
        "show_stage": ctx.PARAM_STAGE in contextual,
        "show_track": ctx.PARAM_TRACK in contextual,
        "show_tag": ctx.PARAM_TAG in contextual,
        "show_section": ctx.PARAM_SECTION in contextual,
    }

    if ctx.PARAM_STAGE in contextual:
        payload["stages"] = StageVocabulary.objects.filter(is_active=True).order_by("sort_order")
    if ctx.PARAM_TRACK in contextual:
        payload["tracks"] = Track.choices
    if ctx.PARAM_TAG in contextual:
        payload["tags"] = Tag.objects.filter(is_active=True).order_by("name_et")
    if ctx.PARAM_SECTION in contextual:
        payload["sections"] = source_sections(context)

    return payload


def source_sections(context: ReportingContext) -> list[str]:
    """Sections that exist on pages this reader may reach, and no others.

    A picker offering a section that appears only inside restricted material
    would name that material to somebody who may not open it.
    """
    return sorted(
        {
            section
            for section in visible_pages(context).values_list("source_section", flat=True)
            if section
        }
    )


def hidden_inputs(
    context: ReportingContext, exclude: tuple[str, ...] = ()
) -> list[tuple[str, str]]:
    """Filter state a GET form must carry so submitting it does not drop it."""
    return [(key, value) for key, value in context.query_params().items() if key not in exclude]
