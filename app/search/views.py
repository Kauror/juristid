"""Global search.

The view stays thin: it asks ``app.search.services`` and renders what comes
back. The count is taken from the database rather than from the length of the
rendered page, because those are different numbers as soon as the result set is
longer than one screen — and the count is the thing a lawyer uses to decide
whether their search was any good.

Stage 2B widens what can come back: a result may now be a Matter, an entry, a
sent opinion, or page 14 of an annex. Each row carries where it came from and
links as close to that as a server-rendered page can get.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.db.models import prefetch_related_objects
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_safe

from app.core.decorators import viewer_for
from app.core.extensions import menu_links
from app.matters.continuation_lines import continuation_lines
from app.matters.models import Matter, tell_onenote_pages
from app.matters.register_filters import COMMENCEMENT_LABELS, OPINION_LABELS, VICTORY_LABELS
from app.matters.selectors import current_action_of, open_action_prefetch
from app.other_work.models import OTHER_WORK_LABEL
from app.search import destinations
from app.search.filters import (
    CHANGED_CHOICES,
    GROUP_CHOICES,
    KIND_GROUPS,
    ORDER_CHOICES,
    STATE_CHOICES,
    SearchFilters,
)
from app.search.links import target_path
from app.search.models import SearchSourceKind
from app.search.services import (
    MATCH_REFERENCE,
    ORDER_OPEN_FIRST,
    Facet,
    SearchGroup,
    bitmap_first,
    clean_query,
    index_first,
    is_bill_mark_only,
    one_search,
    search_documents,
    search_facets,
    search_grouped_page,
    search_matters,
    search_page,
)
from app.taxonomy.vocabulary import policy_area_choices
from app.workflow.enums import Track
from app.workflow.models import StageVocabulary

#: The oldest reporting year the search page offers as a filter.
FIRST_FILTER_YEAR = 2000

#: The shortest query the results page runs (L-280).
MIN_SEARCH_CHARACTERS = 2

#: Words that begin a question (KO 17.12.2026): such a query is offered to
#: «Küsi andmetelt» as well.
QUESTION_WORDS = frozenset(
    {"kes", "mis", "mida", "millal", "kus", "mitu", "miks", "kuidas", "milline", "millised", "kas"}
)


def looks_like_question(query: str) -> bool:
    """«Mitu arvamust …», «kui palju …», or anything ending in «?»."""
    words = [word.strip("?!.,:;") for word in query.casefold().split()]
    if not words:
        return False
    return (
        query.rstrip().endswith("?") or words[0] in QUESTION_WORDS or words[:2] == ["kui", "palju"]
    )


def _ask_url(request: HttpRequest, query: str) -> str:
    """«Küsi andmetelt: …», for a question, to whoever sees «Küsi»; else "".

    The menu's «Küsi» link's own check, read from the add-on registry
    (`app.core.extensions`, docs/adr/0260 §7: the core never imports the
    add-on), which the menu asks once a page anyway.
    """
    if not query or not looks_like_question(query):
        return ""
    link = next((link for link in menu_links(request) if link.key == "kusi"), None)
    if link is None:
        return ""
    return f"{reverse(link.url_name)}?{urlencode({'kysimus': query})}"


@require_safe
@login_required
def search_view(request: HttpRequest) -> HttpResponse:
    raw = request.GET.get("q") or ""
    # The service decides what it is willing to act on, and for a hand-built URL
    # — control characters, or a query longer than it accepts — that is nothing.
    # The page has to be able to say *that* happened, because "vasteid ei
    # leitud" for a query which was never run is the exact false negative this
    # search exists to prevent.
    query = clean_query(raw)
    refused = bool(raw.strip()) and not query
    # One character matches most of the corpus, ranked by nothing typed, and
    # took 3–4 s on production (live user test L-280): not run, and said so.
    too_short = 0 < len(query) < MIN_SEARCH_CHARACTERS
    if too_short:
        query = ""

    # Narrowing by kind, Teema state, year and owner (QoL 14.12). Each is a
    # further condition on the authorized results, applied before ranking, so
    # the count and the pages are of the narrowed set (app/search/filters.py).
    filters = SearchFilters.from_query(request.GET)
    # Avatud/Suletud counts and the «Vastutaja» choices, in one statement over
    # the matches without those two filters (KO 17.12.2026). The same rows give
    # the page's total, so the full page is not counted a second time.
    with one_search():
        facets = (
            search_facets(
                query=query,
                user=request.user,
                source_kinds=filters.source_kinds(),
                narrowing=filters.narrowing(request.user, facets=True),
            )
            if query
            else []
        )
        counts = _state_counts(facets, filters)
        teemad = _state_counts(facets, filters, teemad=True)
        # A bill mark whose hits are all one Teema opens that Teema (KO
        # 17.12.2026), like a reference; counted over what this reader may see.
        jump = bool(query) and not filters.active and teemad[""] == 1 and is_bill_mark_only(query)
        if query and filters.grouped:
            return _grouped(request, query, filters, facets, counts, teemad, jump=jump)
        found = search_page(
            query=query,
            user=request.user,
            page_number=request.GET.get("leht"),
            source_kinds=filters.source_kinds(),
            narrowing=filters.narrowing(request.user),
            order=filters.order,
            total=counts[filters.state] if query else None,
        )
    results = found.results
    # Counted with the same authorized queryset that produced the rows, so the
    # number can never describe a result set the user is not allowed to have.
    total = found.total if query else 0

    if jump and results:
        return redirect("matters:matter_detail", pk=results[0].matter.pk)

    # A reference that resolves to exactly one Matter is a navigation, not a
    # search: typing 2026_184 means "open that file". Not once the reader has
    # narrowed the results: they are on this page on purpose.
    if (
        not filters.active
        and total == 1
        and len(results) == 1
        and results[0].match_kind == MATCH_REFERENCE
    ):
        return redirect("matters:matter_detail", pk=results[0].matter.pk)

    # One query for the whole page instead of one per Matter row. The results
    # are detached objects, so the prefetch is attached to them here rather
    # than declared on the queryset — `current_action_of` reads exactly this
    # attribute and falls back to a query per Matter without it.
    matters = [result.matter for result in results if result.is_matter]
    if matters:
        prefetch_related_objects(matters, open_action_prefetch(request.user))
        tell_onenote_pages(matters)

    # Where a continued Teema's work went, for the whole page in one scoped
    # batch: «Jätkub teemas 2025_196» under a Matter result whose work continues
    # elsewhere, never a query per row (app/matters/continuation_lines.py).
    continued = continuation_lines(matters, viewer_for(request))

    rows: list[dict[str, Any]] = [
        {
            "result": result,
            "action": current_action_of(result.matter, request.user) if result.is_matter else None,
            "target": _target_url(result),
            "continuation": continued.get(result.matter.pk) if result.is_matter else None,
        }
        for result in results
    ]
    # Open Teemad first (KO 17.12.2026): their rows are marked, and the first
    # closed row after an open one carries «Suletud · N».
    open_first = filters.order == ORDER_OPEN_FIRST
    previous_open = False
    for row in rows:
        is_open = bool(row["result"].matter and row["result"].matter.is_open)
        row["open"] = open_first and is_open
        row["closed_from_here"] = open_first and previous_open and not is_open
        previous_open = is_open

    return render(
        request,
        "search/results.html",
        {
            # The cleaned term, not the raw one: a refused query echoed back
            # into the search box would sit there looking like something that
            # was searched for, and a 100,000-character one would be rendered
            # into the page in full.
            "query": query,
            "rows": rows,
            "result_count": total,
            # Every result is reachable: the page is one of a numbered set, and
            # the shared pagination component carries the query to the next one
            # (ENG-048). `leht` is the register's page parameter too.
            "page": found.page,
            "closed_count": counts["suletud"],
            "as_table": filters.kind == "teemad",
            "query_was_refused": refused,
            "query_too_short": too_short,
            "ask_url": _ask_url(request, query),
            **_filter_context(
                query,
                filters,
                facets,
                counts,
                teema=results[0].matter.title if filters.matter is not None and results else None,
            ),
        },
    )


def _filter_context(
    query: str,
    filters: SearchFilters,
    facets: list[Facet],
    counts: dict[str, int],
    teema: str | None = None,
) -> dict[str, Any]:
    """What the filter bar needs, the same whether the hits are grouped or not.

    ``teema``: the one Teema's title, read off a result the reader may see —
    never looked up by the id in the address, which would name a Teema the
    reader cannot open.
    """
    return {
        "query_string": urlencode({"q": query, **filters.params()}),
        "filters": filters,
        "kind_links": _kind_links(query, filters),
        "state_choices": STATE_CHOICES,
        "state_links": _state_links(query, filters, counts),
        "owner_choices": _owner_choices(facets, filters),
        "changed_choices": CHANGED_CHOICES,
        "order_choices": ORDER_CHOICES,
        "group_choices": GROUP_CHOICES,
        "sort_links": _sort_links(query, filters),
        "teema_title": teema,
        "teema_clear_url": (
            f"{reverse('search:search')}?"
            f"{urlencode({'q': query, **filters.with_matter(None).params()})}"
        ),
        "year_choices": _year_choices() if query else (),
        "advanced_selects": _advanced_selects(filters),
        "vocabulary_selects": _vocabulary_selects(filters) if query and filters.advanced else (),
        "clear_filters_url": f"{reverse('search:search')}?{urlencode({'q': query})}",
        "nav_active": "otsing",
    }


def _grouped(
    request: HttpRequest,
    query: str,
    filters: SearchFilters,
    facets: list[Facet],
    counts: dict[str, int],
    teemad: dict[str, int],
    *,
    jump: bool = False,
) -> HttpResponse:
    """The hits under their Teema (KO 17.12.2026): open Teemad first, each with its best three."""
    found = search_grouped_page(
        query=query,
        user=request.user,
        page_number=request.GET.get("leht"),
        source_kinds=filters.source_kinds(),
        narrowing=filters.narrowing(request.user),
        order=filters.order,
        total=teemad[filters.state],
    )
    shown = [
        result
        for group in found.groups
        for result in ([group.title_hit] if group.title_hit else []) + group.hits
    ]
    if jump and len(found.groups) == 1:
        return redirect("matters:matter_detail", pk=found.groups[0].matter.pk)
    # A reference that resolves to exactly one Matter is a navigation, as on
    # the flat list.
    if (
        not filters.active
        and counts[filters.state] == 1
        and len(shown) == 1
        and shown[0].match_kind == MATCH_REFERENCE
    ):
        return redirect("matters:matter_detail", pk=shown[0].matter.pk)
    matters = [group.matter for group in found.groups]
    if matters:
        prefetch_related_objects(matters, open_action_prefetch(request.user))
        tell_onenote_pages(matters)
    continued = continuation_lines(matters, viewer_for(request))
    open_first = filters.order == ORDER_OPEN_FIRST
    groups: list[dict[str, Any]] = []
    previous_open = False
    for group in found.groups:
        is_open = bool(group.matter.is_open)
        groups.append(
            {
                "group": group,
                "matter": group.matter,
                "target": reverse("matters:matter_detail", kwargs={"pk": group.matter.pk}),
                "action": current_action_of(group.matter, request.user),
                "continuation": continued.get(group.matter.pk),
                "rows": [{"result": hit, "target": _target_url(hit)} for hit in group.hits],
                "more_url": _more_url(query, filters, group),
                "open": open_first and is_open,
                "closed_from_here": open_first and previous_open and not is_open,
            }
        )
        previous_open = is_open
    return render(
        request,
        "search/results.html",
        {
            "query": query,
            # Every result on the page, as on the flat list; the template draws
            # them from ``groups``.
            "rows": [{"result": result, "target": _target_url(result)} for result in shown],
            "groups": groups,
            "result_count": counts[filters.state],
            "page": found.page,
            "closed_count": teemad["suletud"],
            "as_table": False,
            "query_was_refused": False,
            "query_too_short": False,
            "ask_url": _ask_url(request, query),
            **_filter_context(query, filters, facets, counts),
        },
    )


def _more_url(query: str, filters: SearchFilters, group: SearchGroup) -> str:
    """«Näita kõiki N vastet selles teemas»: this search, this Teema only."""
    params = filters.with_matter(group.matter.pk).params()
    return f"{reverse('search:search')}?{urlencode({'q': query, **params})}"


#: Where clicking a result goes. The rule lives in `app.search.links` since the
#: MCP server became its second reader (docs/adr/0185); the name stays because
#: tests and this page's row building have always called it this.
_target_url = target_path


# -- live suggestions in the header -------------------------------------------

#: How many suggestions the header dropdown offers.
#:
#: Five, and enforced in SQL rather than by slicing a longer list: this endpoint
#: answers a keystroke, and the difference between `LIMIT 6` and fetching fifty
#: rows to throw forty-five away is the difference between a dropdown and a
#: reason not to have one.
SUGGESTION_LIMIT = 5

#: The shortest query this endpoint will run.
#:
#: One character matches most of the corpus and ranks it by nothing anybody
#: typed, so the dropdown would open full of noise on the first keypress. The
#: browser does not ask below this either; this is the boundary, not a hint.
MIN_SUGGESTION_CHARACTERS = 2


def _kind_links(query: str, filters: SearchFilters) -> list[dict[str, Any]]:
    """The kind chips: «Kõik» and one per group, each keeping the other filters."""
    base = reverse("search:search")
    return [
        {
            "label": label,
            "active": filters.kind == key,
            "href": f"{base}?{urlencode({'q': query, **filters.with_kind(key).params()})}",
        }
        for key, label in (("", "Kõik"), *((key, label) for key, label, _ in KIND_GROUPS))
    ]


def _state_counts(
    facets: list[Facet], filters: SearchFilters, *, teemad: bool = False
) -> dict[str, int]:
    """Kõik / Avatud / Suletud, each as many rows (or Teemad) as choosing it would show."""
    counts = {"": 0, "avatud": 0, "suletud": 0}
    for facet in facets:
        if filters.owner is not None and facet.owner_id != filters.owner:
            continue
        n = facet.teemad if teemad else facet.rows
        counts[""] += n
        if facet.is_open is True:
            counts["avatud"] += n
        elif facet.is_open is False:
            counts["suletud"] += n
    return counts


def _state_links(
    query: str, filters: SearchFilters, counts: dict[str, int]
) -> list[dict[str, Any]]:
    base = reverse("search:search")
    return [
        {
            "label": label if key else "Kõik",
            "count": counts[key],
            "active": filters.state == key,
            "href": f"{base}?{urlencode({'q': query, **filters.with_state(key).params()})}",
        }
        for key, label in STATE_CHOICES
    ]


def _owner_choices(facets: list[Facet], filters: SearchFilters) -> list[tuple[str, str]]:
    """The people whose Teemad are among the matches, by name; no query of its own."""
    owners = {
        str(facet.owner_id): facet.owner_name
        for facet in facets
        if facet.owner_id is not None
        and (not filters.state or (filters.state == "avatud") is bool(facet.is_open))
    }
    if filters.owner is not None and str(filters.owner) not in owners:
        owners[str(filters.owner)] = next(
            (f.owner_name for f in facets if f.owner_id == filters.owner), ""
        )
    return sorted(owners.items(), key=lambda item: item[1].casefold())


def _select(name: str, label: str, chosen: str, options: list[tuple[str, str]]) -> dict[str, Any]:
    """One choice of «Täpsem otsing».

    A key the vocabulary no longer offers (an old link) stays as a choice of its
    own, so the page never says «Kõik» above results that key narrowed.
    """
    if chosen and chosen not in dict(options):
        options = [*options, (chosen, chosen)]
    return {"name": name, "label": label, "chosen": chosen, "options": options}


def _advanced_selects(filters: SearchFilters) -> list[dict[str, Any]]:
    """The choices of «Täpsem otsing» in the Teemad list's own words, without a query."""
    return [
        _select("arvamus", "Arvamus", filters.opinion, list(OPINION_LABELS.items())),
        _select("menetlusliik", "Menetlusliik", filters.track, list(Track.choices)),
        _select("toovoit", "Töövõit", filters.victory, list(VICTORY_LABELS.items())),
        _select(
            "joustumine", "Jõustumine", filters.commencement, list(COMMENCEMENT_LABELS.items())
        ),
    ]


def _vocabulary_selects(filters: SearchFilters) -> list[dict[str, Any]]:
    """«Valdkond» and «Hetkeseis», whose choices the database holds."""
    stages = StageVocabulary.objects.filter(is_active=True).order_by("sort_order")
    return [
        _select("valdkond", "Valdkond", filters.area, policy_area_choices()),
        _select(
            "hetkeseis", "Hetkeseis", filters.stage, list(stages.values_list("key", "label_et"))
        ),
    ]


@require_safe
@login_required
def vocabulary_choices(request: HttpRequest) -> HttpResponse:
    """«Valdkond» and «Hetkeseis», fetched the first time «Täpsem otsing» is opened.

    Two statements an ordinary search has no use for, and its page has no room
    for in its budget (PERFORMANCE-AUDIT.md §10). A page that already narrows by
    something in the panel draws it open, with these in place.
    """
    selects = _vocabulary_selects(SearchFilters.from_query(request.GET))
    return render(request, "search/partials/advanced_selects.html", {"selects": selects})


def _sort_links(query: str, filters: SearchFilters) -> dict[str, str]:
    """A column heading's link: that order, everything else kept."""
    base = reverse("search:search")
    return {
        key: f"{base}?{urlencode({'q': query, **filters.with_order(key).params()})}"
        for key, _ in ORDER_CHOICES
    }


def _year_choices() -> list[int]:
    """Reporting years, newest first, without asking the database.

    A fixed span rather than the years Teemad have: the search page's query
    budget (PERFORMANCE-AUDIT.md §10, ≤ 10 statements) has no room for one more,
    and a year nothing was filed in only narrows to «Nende filtritega vasteid
    ei leitud».
    """
    return list(range(timezone.localdate().year + 1, FIRST_FILTER_YEAR - 1, -1))


@require_safe
@login_required
def suggestions(request: HttpRequest) -> JsonResponse:
    """The header search's live results — the same search, five rows of it.

    Deliberately thin. Every decision about *what* may come back is already
    made in ``app.search.services``: ``search_matters`` is the picker-shaped
    entry point that module has always offered, it goes through
    ``visible_documents`` like everything else, and the tiers it orders by are
    the tiers the full results page shows. There is no query here, no
    authorization predicate here, and nothing in the browser is trusted to
    filter anything — a second implementation of any of those would be a second
    opinion about who may see what, and the two would drift
    (docs/adr/0005, 0038, Stage-2B brief 43–44).

    Matter rows only. The full page answers with entries, sent opinions and page
    14 of an annex as well; a dropdown under a 320px field is a way to *open a
    file*, and mixing five kinds of target into it makes the one thing it is for
    harder. What the corpus holds beyond these five is one row away —
    «Vaata kõiki tulemusi» — rather than absent.

    ``login_required``, exactly like the page the form posts to. In shared-gate
    mode a session that has not chosen a persona is redirected there as well, so
    the dropdown can never answer a question the full search would refuse.
    """
    query = clean_query(request.GET.get("q") or "")
    full_url = reverse("search:search")

    if len(query) < MIN_SUGGESTION_CHARACTERS:
        # Not "no results" — nothing was asked. The two are different and the
        # browser renders them differently: this closes the dropdown, an empty
        # result set says so.
        return JsonResponse(
            {"query": query, "app": [], "results": [], "has_more": False, "all_url": ""}
        )

    # One row more than is shown, so "is there more behind this" is answered by
    # the same LIMIT instead of a second COUNT over the whole match set.
    # The open Teemad first, then the closed ones (KO 17.12.2026).
    found = search_matters(
        query=query,
        user=request.user,
        limit=SUGGESTION_LIMIT + 1,
        open_first=True,
        with_other_work=True,
    )
    shown = found[:SUGGESTION_LIMIT]

    return JsonResponse(
        {
            "query": query,
            # The app's own pages and settings this reader may open (owner,
            # 2026-11-23), shown as «Rakendus» above the Teemad.
            "app": destinations.find(request, query),
            "results": [
                {
                    "title": result.matter.title,
                    "url": reverse("matters:matter_detail", kwargs={"pk": result.matter.pk}),
                    "context": _suggestion_context(result.matter),
                }
                for result in shown
            ],
            "has_more": len(found) > SUGGESTION_LIMIT or _other_kinds_match(query, request.user),
            "all_url": f"{full_url}?{urlencode({'q': query})}",
        }
    )


def _suggestion_context(matter: Matter) -> str:
    """The secondary line: facts this Matter already carries, or nothing.

    Owner, addressee and stage, in that order, and only the ones that are
    actually set — an archive record frequently has none of them, and a row
    reading "· ·" would be the dropdown inventing punctuation to look complete.

    Every field is already joined by ``visible_documents``'s ``select_related``,
    so this costs no query per row however many rows there are.

    No reference. A Matter is named by its title everywhere in this product;
    printing `2026_184` beside it in one dropdown would reintroduce the
    identifier every ordinary reading surface deliberately stopped showing
    (`app/matters/matter_edit_views.py`, `_immutable_facts`; review of PR #72 §2).
    """
    owner = matter.owner
    if matter.is_other_work:
        return " · ".join(filter(None, [OTHER_WORK_LABEL, owner.display_name if owner else ""]))
    addressee = matter.addressee_organisation
    stage = matter.stage
    parts = [
        owner.display_name if owner else "",
        addressee.name if addressee else "",
        stage.label_et if stage else "",
    ]
    return " · ".join(part for part in parts if part)


def _other_kinds_match(query: str, user: Any) -> bool:
    """Whether the full page would show something this dropdown does not.

    An entry, a sent opinion or a page of an annex can match a query that
    reaches five matters or fewer, and «Vaata kõiki tulemusi» claiming there is
    more when there is not — or hiding that there is — are both the endpoint
    saying something untrue about the corpus.

    ``exists()`` rather than a count: PostgreSQL stops at the first row, and
    Django drops the ordering for the subquery, so this is a bounded probe and
    not a second search. Only when five Teemad or fewer matched, so for a rare
    word: expecting a row early, the planner read every row's vectors to find
    none, two seconds for each pause in the typing over 107,000 rows. Read
    through the indexes it is a hundredth of that (from three letters up).
    """
    with index_first(), bitmap_first():
        return (
            search_documents(query=query, user=user)
            .exclude(source_kind=SearchSourceKind.MATTER)
            .exists()
        )
