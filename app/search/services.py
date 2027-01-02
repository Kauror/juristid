"""Estonian search over the rebuildable projection.

The shape of this module is dictated by one rule: **authorization is applied to
the base queryset, before anything is filtered, ranked, counted or sliced.**
Not after. Not as a post-pass over results. A restricted Matter must not be able
to influence a result count, a page boundary or a ranking position, because each
of those leaks its existence just as surely as showing its title would
(master specification 5.2, Stage-2A brief 27, Stage-2B brief 43–44).

Stage 2B extends that rule downward. The projection now holds entries,
submissions and document fragments as well as matters, and each of those can be
restricted *below* its Matter. So the predicate joins the live child row —
`Entry`, `Submission` or `Document` — and reads its current
`visibility_override`. Nothing about visibility is stored in the index, at
either level. A document restricted a second ago is invisible on the next query
even though its fragments' search rows have not been touched
(docs/adr/0005, 0013, 0014).

It is still **one queryset**, and each question asked of it is one statement.
Stage 2A worried that mixed source kinds would force a union, and that a count
taken across a union is a count that can disagree with the rows beside it. The
kind-to-override mapping in `app.core.authorization.projected_visibility_q` is
what avoids that. The ranked page and the count are two statements over the same
filtered queryset, so they cannot describe different result sets.

**Every matching tier is a predicate an index can serve** (ENG-010). Until that,
the tiers were ORed into one WHERE clause in which one arm tested the *joined*
Matter title, one filtered on a `word_similarity` annotation and three used
`UPPER(x) LIKE UPPER('%…%')`, which no index on `x` can answer. A single
unindexable arm makes an OR unindexable, so every search read and ranked the
whole projection — 0 of 132 audited plans used a text index, and a READER's page
also paid for a `DISTINCT` over every selected column. Now each arm tests only
this table's own columns with an operator an index serves: `@@` against the
three GIN vectors, `ILIKE` and `%>` against the trigram indexes. PostgreSQL can
then answer a selective query with one bitmap per arm OR-ed together, and still
chooses a single sequential pass when a word occurs in half the corpus — which,
for a word like that, is the right plan.

**The ranking statement carries ids and sort keys, nothing else.** The body
text, the vectors and the eleven joined presentation tables used to travel
through the sort for every matching row so that fifty of them could be shown.
They are now fetched afterwards, for the page's rows only (`_present`).

Ranking is deterministic and tiered. Exact answers come first and fuzzy answers
last, so a lawyer typing a reference gets that file rather than a relevance
ordering's opinion about it. A phrase found on page 14 of an annex never
outranks an exact `2026_17`. Nothing is ranked by how often a record is opened
or by who owns it: a search that quietly favours popular matters is a search
that hides the neglected ones.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, NamedTuple

from django.contrib.postgres.search import SearchQuery, SearchRank
from django.core.exceptions import EmptyResultSet
from django.core.paginator import Page, Paginator
from django.db import DatabaseError, connection, transaction
from django.db.models import (
    Case,
    Count,
    DateField,
    F,
    Field,
    FloatField,
    Func,
    Lookup,
    Max,
    Q,
    QuerySet,
    TextField,
    Value,
    When,
    Window,
)
from django.db.models.expressions import Expression
from django.db.models.functions import Coalesce, Collate, Greatest, Lower, RowNumber, TruncDate

from app.core.authorization import (
    projected_visibility_q,
    restricted_is_left_out,
    scope_for_user,
)
from app.core.derived_visibility import projected_derivation_q
from app.core.text import normalize_for_matching
from app.documents.inline import FileLink, file_link
from app.matters.models import Matter
from app.other_work.models import OTHER_WORK_LABEL
from app.search.generations import active_generation_expression
from app.search.models import (
    INDEX_VERSION,
    SOURCE_OVERRIDE_FIELDS,
    SearchDocument,
    SearchSourceKind,
)
from app.search.read_scope import normal_rows_q


class WordSimilarity(Func):
    """``pg_trgm`` word similarity: the query against the *best-matching run of
    words* inside the target, rather than against the whole string.

    The deployment found why this matters. ``similarity()`` divides shared
    trigrams by the trigrams of the entire string, so it decays as titles get
    longer — and real Estonian legal titles are long. Searching
    ``pakendiseeaduse`` against
    "Rehearsal: sünteetiline pakendiseaduse muutmise eelnõu" scored **0.259**,
    under the 0.3 threshold, while the intended word was sitting in plain sight.
    ``word_similarity()`` scores the same pair **0.824**.

    The earlier unit test passed only because its synthetic title was short
    enough to hide the effect, which is why the regression test for this uses a
    realistically long one.

    Argument order is not symmetric: ``word_similarity(query, target)`` asks
    "how well does the query match some part of the target", which is the
    question being asked. Reversed, it asks the opposite and scores badly.
    """

    function = "word_similarity"
    output_field = FloatField()


class Headline(Func):
    """``ts_headline``: the matching words with their neighbours.

    PostgreSQL's own snippet function rather than a hand-rolled one, because it
    highlights the *lexemes the query actually matched* — Estonian inflection
    means the word on the page is frequently not the word that was typed, and a
    substring search would highlight nothing at all.
    """

    function = "ts_headline"
    output_field = TextField()


class ContainsAnyCase(Lookup):
    """``column ILIKE '%term%'`` — the substring test a trigram index can serve.

    Django's own ``icontains`` compiles to ``UPPER(column) LIKE UPPER(…)``. That
    is the same question, and no index on ``column`` can answer it: the
    expression being compared is ``UPPER(column)``, which nothing indexes. So
    the substring tiers read every row no matter which indexes existed, and one
    such tier in an OR was enough to make the whole search a sequential scan
    (ENG-010).

    ``ILIKE`` over the plain column is what ``gin_trgm_ops`` answers. The term
    is escaped exactly as ``icontains`` escapes it — ``%``, ``_`` and the
    backslash are literal characters to a lawyer — so ``50%`` finds «50%» and
    not every title with a 5 and a 0 in it.

    Registered on the three projection columns that carry trigram indexes, and
    nowhere else, so the lookup cannot be reached for a column where it would
    silently scan (`app.search.models.SearchDocument`).
    """

    lookup_name = "contains_any_case"
    prepare_rhs = False

    def get_db_prep_lookup(self, value: Any, connection: Any) -> tuple[str, tuple[str]]:
        return "%s", ("%" + connection.ops.prep_for_like_query(value) + "%",)

    def as_sql(self, compiler: Any, connection: Any) -> tuple[str, tuple[Any, ...]]:
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        return f"{lhs} ILIKE {rhs}", (*lhs_params, *rhs_params)


for _column in ("title", "identifiers", "alias_text", "people_text"):
    _field = SearchDocument._meta.get_field(_column)
    if not isinstance(_field, Field):  # pragma: no cover - a model change, caught at import
        raise TypeError(f"SearchDocument.{_column} is not a column")
    _field.register_lookup(ContainsAnyCase)


def tsquery_of(text: str, *, config: str) -> SearchQuery:
    """``to_tsquery(config, text)``, over text this module assembled itself.

    Never a user's string: :func:`_tsquery_text` builds its argument from the
    ``\\w+`` runs of the query, joined with ``&`` and suffixed with ``:*``,
    so the only operators it can contain are the ones written here.

    A literal, always. ``to_tsquery(regconfig, text)`` is immutable, so over a
    literal PostgreSQL computes it once, at planning; over anything else it
    computes it for every row a scan tests. That is why diacritics are folded
    before this is called (:func:`_folded_words`) rather than inside it.

    A `SearchQuery` rather than a bare function call, because that is what the
    ``@@`` lookup recognises; anything else it wraps in ``plainto_tsquery``.
    """
    return SearchQuery(Value(text), config=config, search_type="raw")


#: The query's folded words for one request, when the caller opened `one_search`.
_FOLDED: ContextVar[dict[tuple[str, ...], tuple[str, ...]] | None] = ContextVar(
    "search_folded_words", default=None
)


@contextmanager
def one_search() -> Iterator[None]:
    """Fold each term once for the statements one page asks (its facets and its ranking)."""
    token = _FOLDED.set({})
    try:
        yield
    finally:
        _FOLDED.reset(token)


def _folded_words(words: tuple[str, ...]) -> tuple[str, ...]:
    """The query's words through PostgreSQL's own ``unaccent``, in one round trip.

    The index side folds with that function (`app.search.indexing._folded`),
    so the query side must too — Python's Unicode decomposition disagrees with
    it on letters such as «ß» and «æ». But ``unaccent`` is only *stable*, so
    written into the query it would run for every row a scan tests, twice:
    on a term too common for the indexes, that was a third of the scan's time
    at the LARGE corpus (ADR 0117). Folded here, once, the tsquery is a
    literal. What comes back is re-split into ``\\w+`` runs, so a character
    that folds into punctuation («½» becomes « 1/2») cannot reach
    ``to_tsquery`` as syntax.

    Inside `one_search` the answer is kept for the rest of the request: the
    search page asks the same term for its facet counts and for its ranking.
    """
    if not words:
        return ()
    memo = _FOLDED.get()
    if memo is not None and words in memo:
        return memo[words]
    folded_words = _fold(words)
    if memo is not None:
        memo[words] = folded_words
    return folded_words


def _fold(words: tuple[str, ...]) -> tuple[str, ...]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT array_agg(unaccent(word) ORDER BY position) "
            "FROM unnest(%s::text[]) WITH ORDINALITY AS words(word, position)",
            [list(words)],
        )
        (folded,) = cursor.fetchone()
    return tuple(run for word in folded for run in _WORD.findall(word))


#: Markers around the matched words. Deliberately not HTML: this string is
#: escaped like any other text, split on these markers in Python, and rendered
#: as a sequence of highlighted and plain runs. There is no path by which
#: PostgreSQL output becomes markup in the page (Stage-2B brief 42, 70).
HIGHLIGHT_START = "⦑"
HIGHLIGHT_STOP = "⦒"

HEADLINE_OPTIONS = (
    f"StartSel={HIGHLIGHT_START}, StopSel={HIGHLIGHT_STOP}, "
    "MaxWords=32, MinWords=12, ShortWord=3, MaxFragments=2, "
    "FragmentDelimiter= … , HighlightAll=FALSE"
)


#: Why a row came back. Shown beside each result so a lawyer can see whether the
#: system understood the query the way they meant it.
MATCH_REFERENCE = "reference"
MATCH_TITLE = "title"
MATCH_PHRASE = "phrase"
MATCH_TITLE_WORD = "title_word"
MATCH_TAXONOMY = "taxonomy"
MATCH_PERSON = "person"
MATCH_CHILD_TITLE = "child_title"
MATCH_DOCUMENT_TITLE = "document_title"
MATCH_FULLTEXT = "fulltext"
MATCH_SIMPLE = "simple"
MATCH_FOLDED = "folded"
MATCH_PREFIX = "prefix"
MATCH_FUZZY = "fuzzy"

MATCH_LABELS: dict[str, str] = {
    MATCH_REFERENCE: "Viide",
    MATCH_TITLE: "Pealkiri",
    MATCH_PHRASE: "Pealkirja fraas",
    MATCH_TITLE_WORD: "Pealkirja sõna",
    MATCH_TAXONOMY: "Asutus, valdkond või silt",
    # A hit on the person who wrote the row. It used to be matched through the
    # taxonomy column and labelled as an organisation, area or tag (ENG-083).
    MATCH_PERSON: "Autor",
    # The kinds this tier covers grew beyond entries and opinions (ENG-031):
    # a Märge, a Kaasamine and a received opinion are matched by their own
    # title too, so the label names the idea rather than two of the kinds.
    MATCH_CHILD_TITLE: "Kirje pealkiri",
    MATCH_DOCUMENT_TITLE: "Dokumendi nimi",
    MATCH_FULLTEXT: "Tekstiotsing",
    MATCH_SIMPLE: "Sõnaotsing",
    MATCH_FOLDED: "Täpitähtedeta",
    MATCH_PREFIX: "Sõna algus",
    MATCH_FUZZY: "Ligilähedane",
}

#: What kind of thing matched. Shown as a badge so a result set mixing a matter,
#: an entry and page 14 of an annex is readable at a glance.
SOURCE_LABELS: dict[str, str] = {
    SearchSourceKind.MATTER.value: "Teema",
    SearchSourceKind.ENTRY.value: "Sissekanne",
    SearchSourceKind.SUBMISSION.value: "Arvamus",
    SearchSourceKind.DOCUMENT_FRAGMENT.value: "Dokument",
    SearchSourceKind.LEGACY_SOURCE_PAGE.value: "Ajalooline OneNote",
    # Added when engagements started actually appearing in results. AUTH-003
    # created the source kind and only a full rebuild ever wrote one, so no
    # result carried this kind on any surface anybody looked at — and the
    # template prints `source_label` into a badge, which rendered empty. Found
    # by the visual regression the moment SEARCH-001 made a recorded
    # `Kaasamine` findable.
    SearchSourceKind.ENGAGEMENT.value: "Kaasamine",
    # Added with the kinds themselves, and for the reason the note above gives:
    # the template prints `source_label` into a badge, and a kind missing from
    # this map renders one that is empty (QA-003, QA-020).
    SearchSourceKind.PROCEDURAL_DEVELOPMENT.value: "Märge",
    SearchSourceKind.EXTERNAL_POSITION.value: "Arvamus või tagasiside",
    SearchSourceKind.DOCUMENT.value: "Dokument",
    # F-008, with the kinds themselves, for the same reason.
    SearchSourceKind.WEBSITE_OVERVIEW.value: "Ülevaade / uudis",
    SearchSourceKind.IMPORTANT_DATE.value: "Oluline tähtaeg",
    SearchSourceKind.WORK_VICTORY.value: "Töövõit",
}

#: Deterministic tiers. Higher wins, and the gaps are wide so that a strong
#: ``ts_rank`` inside one tier can never overtake the tier above it.
TIER_REFERENCE = 100
TIER_TITLE_EXACT = 90
TIER_TITLE_PHRASE = 80
#: Every word of the query is in the Teema's title in some form — «pakendiseadus»
#: in «Pakendiseaduse muutmise …» (KO 17.12.2026: a title hit outranks text).
TIER_TITLE_WORD = 75
TIER_ALIAS = 70
TIER_PERSON = 68
TIER_CHILD_TITLE = 66
TIER_DOCUMENT_TITLE = 62
TIER_FULLTEXT = 60
TIER_SIMPLE = 50
TIER_FOLDED = 48
TIER_PREFIX = 45
TIER_TRIGRAM = 40

TIER_MATCH_KIND: dict[int, str] = {
    TIER_REFERENCE: MATCH_REFERENCE,
    TIER_TITLE_EXACT: MATCH_TITLE,
    TIER_TITLE_PHRASE: MATCH_PHRASE,
    TIER_TITLE_WORD: MATCH_TITLE_WORD,
    TIER_ALIAS: MATCH_TAXONOMY,
    TIER_PERSON: MATCH_PERSON,
    TIER_CHILD_TITLE: MATCH_CHILD_TITLE,
    TIER_DOCUMENT_TITLE: MATCH_DOCUMENT_TITLE,
    TIER_FULLTEXT: MATCH_FULLTEXT,
    TIER_SIMPLE: MATCH_SIMPLE,
    TIER_FOLDED: MATCH_FOLDED,
    TIER_PREFIX: MATCH_PREFIX,
    TIER_TRIGRAM: MATCH_FUZZY,
}

#: Results per page on `/otsing/`.
#:
#: This used to be `MAX_RESULTS`, and it was a ceiling rather than a page: the
#: fifty-first result could not be reached from global search at all (ENG-048).
#: It is now the size of one page of a numbered, server-side pagination that
#: reaches every authorized result.
RESULTS_PER_PAGE = 50

#: Below this, trigram matching is noise.
#:
#: Higher than pg_trgm's 0.3 default, deliberately. `word_similarity` scores far
#: more generously than `similarity` — it ignores the length of everything it
#: did *not* match — so keeping the old threshold would turn the last-resort
#: fuzzy tier into a source of near-random results. 0.6 still catches an
#: ordinary one-letter typo (the case above scores 0.824) while rejecting words
#: that merely share a stem.
TRIGRAM_THRESHOLD = 0.6

#: The kinds whose own title is matched as a substring.
#:
#: `Kaasamine`, `Märge` and a received opinion joined in Round 6 (ENG-031).
#: They were added to the projection after this list was written and never to
#: it, so a word inside a Märge title reached the row only if the Estonian
#: stemmer happened to reduce it to the typed form — «Tarbijakaitseseadus»
#: missed «…Tarbijakaitseseaduse…».
#:
#: The three F-008 kinds joined with the kinds themselves, so as not to repeat
#: that: a row whose title is its whole identity is matched by its title.
CHILD_KINDS = (
    SearchSourceKind.ENTRY,
    SearchSourceKind.SUBMISSION,
    SearchSourceKind.LEGACY_SOURCE_PAGE,
    SearchSourceKind.ENGAGEMENT,
    SearchSourceKind.PROCEDURAL_DEVELOPMENT,
    SearchSourceKind.EXTERNAL_POSITION,
    SearchSourceKind.WEBSITE_OVERVIEW,
    SearchSourceKind.IMPORTANT_DATE,
    SearchSourceKind.WORK_VICTORY,
)

#: The kinds that actually populate ``alias_text``. A document fragment does not
#: — `fragment_values` writes ``""`` — and neither does a Märge.
#:
#: A `Kaasamine` (its link's host) and a received opinion (who gave it) joined
#: in Round 6 (ENG-031); an organisation known to a Teema only through the
#: feedback it sent was otherwise reachable only through a stemmed body match.
ALIAS_KINDS = (
    SearchSourceKind.MATTER,
    SearchSourceKind.ENTRY,
    SearchSourceKind.SUBMISSION,
    SearchSourceKind.LEGACY_SOURCE_PAGE,
    SearchSourceKind.ENGAGEMENT,
    SearchSourceKind.EXTERNAL_POSITION,
)

#: The shortest word matched by its beginning. «seadu» reaching «seaduse» is
#: what the prefix tier is for; «ma» reaching every word that starts with «ma»
#: is noise, so shorter words must match whole.
PREFIX_MINIMUM = 4

#: Words the query means literally — a phrase in quotes, an excluded word, an
#: `or` — are websearch syntax, and the prefix and diacritic-free tiers do not
#: second-guess them.
_WEBSEARCH_SYNTAX = re.compile(r'"|(?:^|\s)-\w|(?:^|\s)or(?:\s|$)', re.IGNORECASE)
_WORD = re.compile(r"\w+")
#: Digits and signs with an arithmetic sign among them, and no letter: text to
#: find as written, never digits to find anywhere. Not «-», «/», «.» or «_»,
#: which references, dates and case numbers are written with.
_LITERAL_ONLY = re.compile(r"(?=.*[+=*<>^~|&])[\W\d_]+")
#: A word the query excludes: ``-maks`` at the start or after whitespace, the
#: way `websearch_to_tsquery` reads it — outside quotes only, since a minus
#: inside a quoted phrase is part of the phrase there (``"maks -tulu"`` is
#: ``'maks' <-> 'tulu'``), so `_excluded` drops quoted segments first.
_EXCLUDED_WORD = re.compile(r"(?:^|\s)-(\w+)")
_QUOTED = re.compile(r'"[^"]*"?')
#: Nothing but one closed quoted phrase.
_ONLY_QUOTED = re.compile(r'\s*"[^"]*\w[^"]*"\s*')
#: „…“, “…” and «…» quote a phrase as "…" does; `websearch_to_tsquery` knows only
#: the last. Read by the word tiers alone: a title written with such quotes is
#: still compared as typed.
_QUOTE_MARKS = str.maketrans(dict.fromkeys("„“”‟«»", '"'))

#: The longest query this module will act on.
#:
#: Generous — no real legal phrase approaches it — and a *refusal* rather than a
#: truncation. Cutting a query silently changes what was asked and then answers
#: the shortened question confidently, which is the one failure mode a search
#: over a legal record must not have. Above this the caller gets an empty
#: result and the page says why.
MAX_QUERY_CHARACTERS = 500

#: Control characters, which reach here from a hand-built URL rather than from a
#: keyboard. NUL is the one that matters: psycopg refuses to send it and the
#: request becomes a 500 — an unhandled exception where "no results" was the
#: honest answer. The rest are stripped with it because none of them can
#: contribute a lexeme.
#:
#: Tab, newline and carriage return are deliberately absent: they are whitespace,
#: and `clean_query` collapses whitespace a line below.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_query(query: str | None) -> str:
    """The term this module will act on, or ``""`` for one it refuses.

    Every public entry point goes through here, so there is no path by which a
    hand-built query string reaches PostgreSQL unexamined. It does four things
    and nothing else: strips characters that cannot be part of a word, collapses
    whitespace so ``2026   184`` and ``2026 184`` are the same lookup, composes
    letters pasted as a base letter and separate dots (NFC, as titles and texts
    are stored), and refuses anything longer than :data:`MAX_QUERY_CHARACTERS`.
    """
    term = _CONTROL_CHARACTERS.sub(" ", query or "")
    term = unicodedata.normalize("NFC", " ".join(term.split()))
    if len(term) > MAX_QUERY_CHARACTERS:
        return ""
    return term


@dataclass(frozen=True)
class SnippetRun:
    text: str
    highlight: bool


#: Source kinds whose stored `source_locator` is a primary key, not a place.
#:
#: `source_locator` is documented as *where the result opens from, when the
#: source is not the Teema itself*, and two of its five producers honour that: a
#: document fragment writes «lk 14» and a historical page writes its OneNote
#: location. The other three wrote `kaasamine-<uuid>`, `sissekanne-<uuid>` and
#: `arvamus-<uuid>` — a prefixed database identifier, rendered under the result
#: title on `/otsing/`.
#:
#: It told a lawyer nothing. The prefix repeats the badge already beside it, the
#: identifier is not a reference used anywhere in the register or in any
#: document, it is not what the row links to (`_target_url` builds every anchor
#: from the typed `entry_id` / `submission_id` / `document_id` columns), and the
#: provenance it carries is already structural — `source_kind` plus
#: `source_object_id` say the same thing, in columns, to code that can use them.
#:
#: Filtered *here*, in the read model, rather than only at the producers. The
#: producers are fixed too, so nothing new is written; but a projection row
#: keeps whatever it was written with until something reindexes it, and
#: `INDEX_VERSION` is not the instrument for this. That version is a fail-closed
#: authorization gate: bumping it makes every existing row ineligible until a
#: rebuild has run, which is correct when a stored vector may hold text a reader
#: may not see, and much too heavy for a value that is in no vector and decides
#: no access. Suppressing on read fixes every row, old and new, on deploy
#: (docs/adr/0057).
OPAQUE_LOCATOR_KINDS: frozenset[str] = frozenset(
    {
        SearchSourceKind.ENGAGEMENT.value,
        SearchSourceKind.ENTRY.value,
        SearchSourceKind.EXTERNAL_POSITION.value,
        SearchSourceKind.PROCEDURAL_DEVELOPMENT.value,
        SearchSourceKind.SUBMISSION.value,
    }
)


def readable_locator(source_kind: str, stored: str) -> str:
    """The locator a reader may be shown, or "" when there is nothing to show.

    By source kind rather than by inspecting the string. A rule that hid
    anything UUID-shaped would be guessing at content, and would start hiding a
    legitimate locator the day one happened to contain a hyphenated hex run.
    """
    return "" if source_kind in OPAQUE_LOCATOR_KINDS else stored


@dataclass(frozen=True)
class SearchResult:
    matter: Matter
    match_kind: str
    rank: float
    source_kind: str = SearchSourceKind.MATTER.value
    source_locator: str = ""
    #: The row's own title when the source is not the Teema — the Märge, the
    #: Kaasamine, the opinion, who gave a received one — so several hits on
    #: one Teema say which of its records each is (ENG-083). Empty for a Teema
    #: and for a document, whose name `document_title` already carries.
    source_title: str = ""
    document_title: str = ""
    document_id: Any = None
    document_version_id: Any = None
    #: The matched version's own open-or-download link, for a row that is one
    #: document's text — built from the version row `PRESENTATION_RELATIONS`
    #: already joins, so it costs the page no query (`app.documents.inline`).
    #: ``None`` on every row that is not a specific file.
    document_file: FileLink | None = None
    entry_id: Any = None
    submission_id: Any = None
    source_page_id: Any = None
    snippet: tuple[SnippetRun, ...] = ()
    #: The primary key of the record this row projects — the Matter, entry,
    #: opinion, fragment, document, Kaasamine, Märge, position, overview, date,
    #: victory or Matter↔page link, by `source_kind` (`SearchDocument.
    #: source_object_id`). The page links from the typed ids above; a caller
    #: that has to *name* the record — the MCP readers' source ids
    #: (docs/adr/0185) — reads it here rather than resolving it again.
    source_object_id: Any = None
    #: The `DocumentTextFragment` a `DOCUMENT_FRAGMENT` row is, else ``None``.
    fragment_id: Any = None

    @property
    def match_label(self) -> str:
        return MATCH_LABELS.get(self.match_kind, "")

    @property
    def source_label(self) -> str:
        if self.is_matter and self.matter.is_other_work:
            return OTHER_WORK_LABEL
        return SOURCE_LABELS.get(self.source_kind, "")

    @property
    def is_matter(self) -> bool:
        return self.source_kind == SearchSourceKind.MATTER


#: Whether the statements being planned run under `index_first`.
_index_first: ContextVar[bool] = ContextVar("search_index_first", default=False)


@contextmanager
def index_first() -> Iterator[None]:
    """Run the search statements inside with the projection's indexes preferred.

    The planner costs a sequential scan of `search_searchdocument` by its 60 MB
    of rows and does not see the 900 MB of vectors behind them, which every
    `@@` of that scan detoasts. So for an ordinary word — «kliima», «tähtaeg»,
    a few thousand matches of 55,000 rows — it chose to read every row's
    vectors, twice (the total and the ranking): 2.5 to 3 seconds on production
    (2026-12-09), where the GIN and trigram indexes the predicate was built for
    (`_build`) answer the same statement in 0.1 to 0.4 seconds.

    Only the plan changes: the same rows, the same order, the same total.
    Nothing outside the block is planned differently:

    * **Outside a transaction** (a request), the block is its own transaction
      and the setting is local to it: one statement, gone at the commit.
    * **Inside one** (a test, a caller's `atomic`), the setting is put back when
      the block ends, by an error too. Where the error was the database's, the
      transaction is already failed and refuses the statement; the rollback
      that follows undoes the setting with everything else.
    """
    if _index_first.get():
        yield
        return
    token = _index_first.set(True)
    try:
        if not connection.in_atomic_block:
            with transaction.atomic():
                _seqscan_off()
                yield
            return
        before = _seqscan_off()
        try:
            yield
        finally:
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT set_config('enable_seqscan', %s, true)", [before])
            except DatabaseError:
                # The transaction failed inside the block; its rollback takes
                # the setting with it, and the error is the one that matters.
                pass
    finally:
        _index_first.reset(token)


def _seqscan_off() -> str:
    """Turn sequential scans off for this transaction; the setting it had."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_setting('enable_seqscan'), set_config('enable_seqscan', 'off', true)"
        )
        return str(cursor.fetchone()[0])


@contextmanager
def bitmap_first() -> Iterator[None]:
    """Inside `index_first`: plain index scans off too, for an aggregate over every match.

    The facets and the grouped Teemad page (KO 17.12.2026) read every match,
    not a ranked top: no ``LIMIT`` decides their order. Denied a sequential
    scan, the planner walked the whole projection through the ``matter_id``
    btree for them, the whole predicate a filter on each of 97,000 rows: for
    «eelnõu» 1.2 and 0.6 seconds on production (2026-12-17, QA w2-06), twice
    r135's whole page. With plain index scans off as well it reads the matches
    through the GIN and trigram indexes as one bitmap: 0.35 and 0.5 seconds.

    Only the plan changes, as with `index_first`, and only for the statements
    inside: the setting is put back when the block ends, by an error too. It is
    transaction-local, so it is used inside `index_first`, which opens the
    transaction a request does not have.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_setting('enable_indexscan'),"
            " set_config('enable_indexscan', 'off', true)"
        )
        before = str(cursor.fetchone()[0])
    try:
        yield
    finally:
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT set_config('enable_indexscan', %s, true)", [before])
        except DatabaseError:
            # As in `index_first`: the failed transaction's rollback takes it.
            pass


def visible_documents(user: Any) -> QuerySet[SearchDocument]:
    """The projection, scoped to one user, before any query term is applied.

    This is the chokepoint. Everything else in the module builds on the
    queryset this returns, so there is no path to a result that skipped it.

    It joins nothing it does not decide with: the Matter, for its visibility and
    owner, and a child's own row, for that child's current override. Presentation
    joins are added by whoever presents (`_present`, `search_matters`), because a
    ranked search over the whole projection must not carry eleven tables' worth
    of columns through its sort (ENG-010).
    """
    scope = scope_for_user(user)
    # Rows built under an older projection contract are not read at all.
    #
    # Visibility filtering is row-granular: it decides whether a row is returned,
    # never what is inside one. A MATTER row indexed before AUTH-003 can hold a
    # RESTRICTED Kaasamine's words in its tsvector, and no predicate can take
    # them back out — so the only safe answer is to stop trusting the row.
    #
    # The cost is that search is empty between deploying this and running
    # `rebuild_search_index`. That is the correct direction to fail: a reader
    # sees too little and can tell, rather than reading something they should
    # not and cannot (docs/adr/0038).
    #
    # And only the active generation (`app.search.generations`): while a full
    # rebuild fills the next one, its rows sit beside these, complete for no
    # one yet (ENG-011, docs/adr/0118).
    documents = SearchDocument.objects.filter(
        index_version=INDEX_VERSION, generation=active_generation_expression()
    )
    # The predicate is evaluated against the joined live rows — the Matter, and
    # for a child row its own current override — never against anything the
    # projection stores. Restricting either takes effect on the next query with
    # no reindex.
    #
    # Filtered without `.distinct()`. Participation reaches the collaborators
    # through an uncorrelated subquery rather than a join, so no row can appear
    # twice, and the `DISTINCT` over every selected column — the READER's and
    # the administrator's four-second planning cost — has nothing to do
    # (`restricted_participation_subquery_q`, ENG-010).
    #
    # And the derived-record half (docs/adr/0162): a reply to a restricted
    # `Kaasamine`, and the file captured for it, never reach a reader the round
    # excludes — read live through the reply's round, so rows indexed before
    # replies inherited the restriction need no reindex.
    #
    # And a deleted opinion is not found (docs/adr/0120, 2026-12-22), read off the
    # live row for the same reason.
    from app.submissions.enums import SubmissionStatus

    documents = documents.exclude(submission__status=SubmissionStatus.REGISTERED_IN_ERROR)
    if scope.is_authenticated and restricted_is_left_out():
        # The same rows as the condition below gives this scope, without its joins.
        return documents.filter(normal_rows_q())
    return documents.filter(
        projected_visibility_q(
            scope,
            kind_field="source_kind",
            kind_overrides=SOURCE_OVERRIDE_FIELDS,
            parent_prefix="matter__",
            participation_by_subquery=True,
        )
        & projected_derivation_q(
            scope,
            kind_field="source_kind",
            document_kinds=(
                SearchSourceKind.DOCUMENT.value,
                SearchSourceKind.DOCUMENT_FRAGMENT.value,
            ),
            external_position_kind=SearchSourceKind.EXTERNAL_POSITION.value,
        )
    )


#: What a result row needs to render, joined for the page's rows only.
PRESENTATION_RELATIONS = (
    "matter",
    "matter__owner",
    "matter__stage",
    "matter__addressee_organisation",
    "document",
    "document_version",
    "entry",
    "engagement",
    "submission",
    "matter_source_page",
    "matter_source_page__source_page",
)


#: A Riigikogu proceeding mark — `837 SE`, `21 OE`, `5 AE`, `3 RKE` — the
#: types `app.riigikogu.bills.BILL_MARK` reads. Typed without the space
#: (`837SE`) it is one token to PostgreSQL's parser (`837se`) and reached
#: nothing that stores the mark spaced, which is how titles carry it (QA-01
#: F-01). Deliberately narrow: one to four digits directly followed by one of
#: these four types, as a whole word; nothing else is rewritten.
BILL_TYPES = ("SE", "OE", "AE", "RKE")
#: Not after a minus: ``-837SE`` excludes what it always excluded.
_COMPACT_BILL_MARK = re.compile(r"(?<![-\w])(\d{1,4})(SE|OE|AE|RKE)\b", re.IGNORECASE)
_BILL_MARK_ONLY = re.compile(r"^(\d{1,4})[ -](SE|OE|AE|RKE)$", re.IGNORECASE)


def is_bill_mark_only(term: str) -> bool:
    """Whether the query is one bill mark and nothing else: «1124 SE», «1124SE»."""
    return _BILL_MARK_ONLY.match(bill_marks_spaced(clean_query(term))) is not None


def bill_marks_spaced(term: str) -> str:
    """``837SE`` → ``837 SE``; every other character of the term as it was."""
    return _COMPACT_BILL_MARK.sub(r"\1 \2", term)


def _bill_mark_build(term: str, number: str, kind: str) -> tuple[Q, Expression, Expression]:
    """A query that is nothing but a bill mark, answered as that mark and nothing else.

    The mark itself, in the `simple` vector: the number immediately followed by
    the type (``837 <-> se``, which is how «837 SE» and «837-SE» are stored), or
    the one token a text that wrote it compact carries (``837se``). Not the
    number and the type anywhere in the row — «837 lehekülge … SE» is not bill
    837 — and not a substring: «1837 SE» holds «837 SE» as characters but is
    another bill, which is why the `ILIKE` arms of the other tiers are not
    used here. Like a reference, answered exactly or not at all: no prefix, no
    fuzzy neighbour (QA-02 review A1).
    """
    lexeme = kind.casefold()
    mark_query = tsquery_of(f"{number} <-> {lexeme} | {number}{lexeme}", config="simple")
    mark = Q(search_simple=mark_query)
    is_matter = Q(source_kind=SearchSourceKind.MATTER)
    exactly_titled = Matter.all_objects.filter(title__iexact=term).values("pk")
    title_exact = is_matter & Q(title__iexact=term) | is_matter & Q(matter__in=exactly_titled)
    title_mark = is_matter & Q(
        search_title=SearchQuery(term, config="estonian", search_type="phrase")
    )
    tier = Case(
        When(title_exact, then=Value(TIER_TITLE_EXACT)),
        When(title_mark, then=Value(TIER_TITLE_PHRASE)),
        default=Value(TIER_SIMPLE),
        output_field=FloatField(),
    )
    return title_exact | mark, tier, SearchRank(F("search_simple"), mark_query)


def _literal_build(term: str) -> tuple[Q, Expression, Expression]:
    """«1+1» or «=1»: the characters as typed, in titles, names and identifiers.

    The word tiers read such a query as its digits, so «1+1» answered with every
    Teema holding a «1» (UI test 22.12.2026, P6-019). A body text is not looked
    in: its index holds words, and these are not words.
    """
    is_matter = Q(source_kind=SearchSourceKind.MATTER)
    title = Q(title__contains_any_case=term)
    found = title | Q(identifiers__contains_any_case=term) | Q(alias_text__contains_any_case=term)
    tier = Case(
        When(is_matter & Q(title__iexact=term), then=Value(TIER_TITLE_EXACT)),
        When(is_matter & title, then=Value(TIER_TITLE_PHRASE)),
        default=Value(TIER_CHILD_TITLE),
        output_field=FloatField(),
    )
    return found, tier, Value(1.0, output_field=FloatField())


def _reference_condition(term: str) -> Q | None:
    """``2026_184``, ``2026-184`` and ``2026 184`` all mean the same file.

    Returns ``None`` when the term is not a reference at all, which is what
    tells the caller to fall through to the text tiers.
    """
    # Juristid's own «J-2026-001» too, and never one for the other
    # (`Matter.reference_q`, docs/adr/0241).
    return Matter.reference_q(term, prefix="matter__")


def straight_quotes(term: str) -> str:
    """Closed „…“, “…” and «…» as "…"; a mark with no pair is left as typed, a non-word."""
    straight = term.translate(_QUOTE_MARKS)
    return term if straight.count('"') % 2 else straight


def _plain_words(term: str) -> tuple[str, ...]:
    """The query's words, when it is plain words, for the recall tiers.

    Empty for a query that uses websearch syntax (a quoted phrase, ``-word``,
    ``or``): that query says exactly what it means, and the exact tiers answer
    it as written.
    """
    if _WEBSEARCH_SYNTAX.search(straight_quotes(term)):
        return ()
    return tuple(_WORD.findall(term))


#: ``-"maks"``: one quoted word excluded as written, whole, never as a prefix
#: (the escape when ``-maks`` would also take «maksimaalne»).
_EXCLUDED_QUOTED_WORD = re.compile(r'(?:^|\s)-"(\w+)"')

#: ``-"töölepingu seadus"``: several quoted words excluded as the phrase they are.
_EXCLUDED_PHRASE = re.compile(r'(?:^|\s)-"([^"]*\w[^"\w]+\w[^"]*)"')

#: Case endings stripped from an excluded word before it is matched as a
#: prefix, longest first, so «-maksude» excludes «maks» and «maksud» too.
_CASE_ENDINGS = (
    "dele", "tele", "dest", "test", "deks", "teks", "desse",
    "ide", "ude", "des", "tes", "sse", "ga", "ta", "st", "le", "lt", "ks", "na",
    "de", "te", "d", "t", "s", "l", "u", "i", "e", "a",
)  # fmt: skip
#: Shorter than this, an excluded word is matched whole: a three-letter root
#: would exclude half the corpus.
_ROOT_MINIMUM = 4


def _excluded_root(word: str) -> str:
    """«maksude» → «maks»: the word with one case ending off, never under four letters."""
    word = word.casefold()
    for ending in _CASE_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= _ROOT_MINIMUM:
            return word[: -len(ending)]
    return word


def _excluded(term: str) -> Q | None:
    """Rows a word the query excludes reaches, or ``None`` when it excludes none.

    The full-text tiers obey ``-maks`` because `websearch_to_tsquery` does. The
    title-phrase and fuzzy tiers read the term another way — `phraseto_tsquery`
    drops the minus, trigram similarity never sees it — so without this a title
    *containing* the excluded word was ranked first, as a title phrase; the
    `simple` word tier obeys the minus only for the word exactly as typed.
    Applied by `_build` to every tier but the exact title.

    **Every form of the word, and its Teema** (KO 17.12.2026). The Estonian
    stemmer gives «maks» and «maksud» different stems, so ``-maks`` let
    «maksud» through and ``-maksude`` let a Teema titled «… maks» through. The
    word is now also matched as a prefix of its root (`_excluded_root`) in the
    unstemmed `simple` vector, ``-"maks"`` counts as ``-maks``, and a row of a
    Teema whose title holds the word is excluded with it: grouped under its
    Teema, that row would bring back the very title the reader excluded.
    """
    term = straight_quotes(term)
    phrases = _excluded_phrases(term)
    unquoted = _QUOTED.sub(" ", term)
    loose = tuple(dict.fromkeys(_EXCLUDED_WORD.findall(unquoted)))
    exact = tuple(dict.fromkeys(word.casefold() for word in _EXCLUDED_QUOTED_WORD.findall(term)))
    words = loose + exact
    if not words:
        return phrases
    roots = tuple(dict.fromkeys(_excluded_root(word) for word in loose))
    # A word under four letters is matched whole, never as a prefix: «-tee»
    # must not take «teenus» with it. A quoted word is always matched whole.
    prefixes = " | ".join(
        (*(f"{root}:*" if len(root) >= _ROOT_MINIMUM else root for root in roots), *exact)
    )
    in_row = Q(search_estonian=tsquery_of(" | ".join(words), config="estonian")) | Q(
        search_simple=tsquery_of(prefixes, config="simple")
    )
    excluded_teemad = SearchDocument.objects.filter(
        source_kind=SearchSourceKind.MATTER,
        search_title=tsquery_of(prefixes, config="estonian"),
    ).values("matter_id")
    excluded = in_row | Q(matter_id__in=excluded_teemad)
    return excluded if phrases is None else excluded | phrases


def _excluded_phrases(term: str) -> Q | None:
    """Rows, and Teemad by title, that hold a phrase the query excludes."""
    found: Q | None = None
    for text in dict.fromkeys(_EXCLUDED_PHRASE.findall(term)):
        phrase = SearchQuery(text, config="estonian", search_type="phrase")
        teemad = SearchDocument.objects.filter(
            source_kind=SearchSourceKind.MATTER, search_title=phrase
        ).values("matter_id")
        one = Q(search_estonian=phrase) | Q(matter_id__in=teemad)
        found = one if found is None else found | one
    return found


def _tsquery_text(words: tuple[str, ...], *, prefix: bool = False) -> str:
    """``word & word``, or ``word:* & word:*`` — the only tsquery text built here.

    Every word is a ``\\w+`` run, so it contains no quote, operator or
    parenthesis; the syntax is all ours. A word shorter than
    :data:`PREFIX_MINIMUM` is matched whole even in the prefix tier.
    """
    return " & ".join(
        f"{word}:*" if prefix and len(word) >= PREFIX_MINIMUM else word for word in words
    )


def _any_case(term: str, normalized: str, column: str) -> Q:
    """``column ILIKE %term%``, and its diacritic-free form when that differs."""
    found = Q(**{f"{column}__contains_any_case": term})
    if normalized != term:
        found |= Q(**{f"{column}__contains_any_case": normalized})
    return found


def _build(term: str) -> tuple[Q, Expression, Expression]:
    """Every tier as SQL: the eligibility predicate, the tier, the relevance.

    One predicate, and every arm of it is served by an index on this table's
    own columns (ENG-010). That is what the three rules below are for, and each
    one replaced an arm that forced a full scan:

    * **Substrings are `ILIKE`** (:class:`ContainsAnyCase`), which the trigram
      indexes answer, instead of ``UPPER(x) LIKE``, which nothing does.
    * **An exact title is found through the projection's own title.** The arm
      used to test ``matters_matter.title`` directly — a column of another
      table, which turned the whole OR into a filter applied *after* joining
      every row. A MATTER row's title begins with its Matter's title, so the
      trigram index narrows first, and the exact comparison against the Matter
      is an uncorrelated ``IN`` that PostgreSQL evaluates once.
    * **Fuzzy matching uses the operator** ``%>``, which the trigram index
      serves, and only then the threshold on ``word_similarity`` — the same
      number as before, now computed for the rows the index returned rather
      than for all of them.

    What each arm *means* is unchanged, and `tests/test_search_differential.py`
    holds that against the query as it stood before, row for row and in order.
    """
    # `837SE` is `837 SE` (F-01) everywhere in a query, so a mark among other
    # words, in a quoted phrase or beside an exclusion means exactly what the
    # spaced spelling always meant. A query that is nothing but a bill mark
    # names one proceeding and is answered as that mark (`_bill_mark_build`).
    term = bill_marks_spaced(term)
    mark_only = _BILL_MARK_ONLY.match(term)
    if mark_only is not None:
        return _bill_mark_build(term, mark_only.group(1), mark_only.group(2))
    if _LITERAL_ONLY.fullmatch(term):
        return _literal_build(term)
    normalized = normalize_for_matching(term)
    asked = straight_quotes(term)
    estonian = SearchQuery(asked, config="estonian", search_type="websearch")
    simple = SearchQuery(asked, config="simple", search_type="websearch")
    phrase = SearchQuery(term, config="estonian", search_type="phrase")

    reference = _reference_condition(term)
    if reference is not None:
        # A well-formed reference is answered exactly or not at all. Fuzziness
        # here is actively harmful: `2026_1` and `2026_2` are two different
        # files, trigram similarity rates them as nearly identical, and a lawyer
        # asking for one would be handed the other. It also breaks the
        # navigation shortcut, which fires only when a query resolves to
        # exactly one result.
        #
        # Restricted to the Matter row: a reference lookup means "open that
        # file", and returning its twelve indexed pages alongside it would turn
        # a navigation into a result list.
        return (
            reference & Q(source_kind=SearchSourceKind.MATTER),
            Value(float(TIER_REFERENCE), output_field=FloatField()),
            Value(1.0, output_field=FloatField()),
        )

    is_matter = Q(source_kind=SearchSourceKind.MATTER)
    # The Matter's own title, exactly, or the row's whole projected title. The
    # substring test is implied by either and is what the trigram index serves;
    # the subquery is a single hashed lookup, not a join.
    exactly_titled = Matter.all_objects.filter(title__iexact=term).values("pk")
    title_exact = (
        is_matter
        & Q(title__contains_any_case=term)
        & (Q(matter__in=exactly_titled) | Q(title__iexact=term))
    )
    # Against the title-only vector. The combined vector also carries
    # identifiers and aliases, so a phrase query against it would report an
    # organisation-name hit as a title match.
    title_phrase = is_matter & Q(search_title=phrase)
    alias = Q(source_kind__in=ALIAS_KINDS) & _any_case(term, normalized, "alias_text")
    child_title = Q(source_kind__in=CHILD_KINDS) & (
        Q(title__contains_any_case=term)
        | (Q(identifiers__contains_any_case=term) & Q(identifiers__iexact=term))
    )
    # A document's own row as well as its pages: an upload nobody extracted
    # has only the former, and before it existed was unfindable by name
    # (ENG-030). Its title and filenames are the whole of the row.
    document_title = Q(
        source_kind__in=(SearchSourceKind.DOCUMENT_FRAGMENT, SearchSourceKind.DOCUMENT)
    ) & (Q(title__contains_any_case=term) | Q(identifiers__contains_any_case=term))
    person = _any_case(term, normalized, "people_text")
    fulltext = Q(search_estonian=estonian)
    simple_match = Q(search_simple=simple)
    # Two recall tiers below the exact ones (ENG-031), both answered by GIN:
    #
    # * **Diacritic-free.** The query's words, folded, against a vector of the
    #   row's words folded the same way — «tahtaja» reaches «tähtaja».
    # * **The start of a word.** Each word of four letters or more as a prefix,
    #   against the Estonian vector (its stem: «seadus» becomes «seadu», which
    #   begins «seaduse») and against the folded one (the word as typed, which
    #   begins its inflected forms). This is where a nominative query finds the
    #   genitive the stemmer does not reduce. It is not a stemmer: a stem that
    #   *alternates* — «tähtaeg»/«tähtaja», «riigihange»/«riigihanke» — is not a
    #   prefix of its other forms, and stays a documented miss
    #   (tests/estonian_recall_corpus.py).
    words = _plain_words(term)
    if words:
        # Never empty for non-empty words in practice; if every word folded
        # into punctuation, the words as typed are the next best thing.
        folded_words = _folded_words(words) or words
        folded_query = tsquery_of(_tsquery_text(folded_words), config="simple")
        stem_prefix = tsquery_of(_tsquery_text(words, prefix=True), config="estonian")
        word_prefix = tsquery_of(_tsquery_text(folded_words, prefix=True), config="simple")
        folded = Q(search_folded=folded_query)
        prefix = Q(search_estonian=stem_prefix) | Q(search_folded=word_prefix)
        # The title-only vector against the same stem prefixes: every word of
        # the query starts a word of the Teema's title. Only ranks rows the
        # eligibility predicate already found (a title word is in
        # `search_estonian` too), so it adds no scan.
        title_word = is_matter & Q(search_title=stem_prefix)
        # For *eligibility*, one `@@` per vector with the queries OR-ed inside
        # it, instead of one per tier. Same rows — `v @@ (a || b)` is
        # `v @@ a OR v @@ b` — but PostgreSQL detoasts a vector afresh for every
        # `@@` that reads it, and on a term too common for the indexes to help,
        # the scan paid that twice per vector per row: the broad queries on the
        # IMPORT corpus took twice as long as before these tiers (ADR 0117).
        # The tier below still tells the arms apart, on the matching rows only.
        estonian_any = Q(search_estonian=estonian | stem_prefix)
        folded_any = Q(search_folded=folded_query | word_prefix)
    else:
        folded = prefix = title_word = Q(pk__in=[])
        estonian_any = fulltext
        folded_any = Q(pk__in=[])
    # Fuzzy matching is a short-string feature: titles, references, names. It is
    # confined to Matter rows because "which page of this annex is nearly spelled
    # like your typo" is not a question anybody has (Stage-2B brief 40, 41).
    #
    # `%>` is `word_similarity(term, column) >= pg_trgm.word_similarity_threshold`,
    # and it is here because the index can answer it; the explicit comparison
    # beside it is the rule, so a server configured with a lower threshold
    # returns exactly what this one does. One configured *higher* would narrow
    # the tier, which `check_search_capabilities` refuses.
    fuzzy = (
        is_matter
        & (Q(title__trigram_word_similar=term) | Q(identifiers__trigram_word_similar=term))
        & Q(title_similarity__gte=TRIGRAM_THRESHOLD)
    )
    if _ONLY_QUOTED.fullmatch(asked):
        # Nothing but a quoted phrase is asked for as written; near spellings do
        # not see the quotes and brought back titles with the words in another
        # order. A title pasted with quotes in it, or with a stray one, keeps them.
        fuzzy = Q(pk__in=[])

    matched = (
        title_phrase
        | alias
        | person
        | child_title
        | document_title
        | estonian_any
        | simple_match
        | folded_any
        | fuzzy
    )
    excluded = _excluded(term)
    if excluded is not None:
        # **An excluded word is never matched back in** (E-01, V-04), by any
        # tier: the title phrase drops the minus, trigram similarity never sees
        # it, and the `simple` word tier reads it unstemmed — `-teemad` there
        # does not exclude «teema», which the Estonian tier, the one that
        # defines "excluded", does. One stemmed exclusion over all of them
        # rather than one per tier, so a tier added later cannot leak again.
        # Only the exact title is exempt: that query names its row outright.
        matched &= ~excluded
    matched = title_exact | matched

    tier = Case(
        When(title_exact, then=Value(TIER_TITLE_EXACT)),
        When(title_phrase, then=Value(TIER_TITLE_PHRASE)),
        When(title_word, then=Value(TIER_TITLE_WORD)),
        When(alias, then=Value(TIER_ALIAS)),
        When(person, then=Value(TIER_PERSON)),
        When(child_title, then=Value(TIER_CHILD_TITLE)),
        When(document_title, then=Value(TIER_DOCUMENT_TITLE)),
        When(fulltext, then=Value(TIER_FULLTEXT)),
        When(simple_match, then=Value(TIER_SIMPLE)),
        When(folded, then=Value(TIER_FOLDED)),
        When(prefix, then=Value(TIER_PREFIX)),
        default=Value(TIER_TRIGRAM),
        output_field=FloatField(),
    )
    # Within a tier, relevance decides. The weights set at index time (title A,
    # identifiers B, aliases C, body D) are what ts_rank reads.
    relevance_by_folding: list[When] = []
    if words:
        relevance_by_folding = [
            When(
                folded,
                then=SearchRank(F("search_folded"), folded_query),
            ),
            When(
                prefix,
                then=SearchRank(F("search_folded"), word_prefix),
            ),
        ]
    relevance = Case(
        When(fulltext, then=SearchRank(F("search_estonian"), estonian)),
        When(simple_match, then=SearchRank(F("search_simple"), simple)),
        *relevance_by_folding,
        default=F("title_similarity"),
        output_field=FloatField(),
    )
    return matched, tier, relevance


def search_documents(
    *,
    query: str,
    user: Any,
    source_kinds: Collection[str] | None = None,
    matter_id: Any = None,
    narrowing: Q | None = None,
) -> QuerySet[SearchDocument]:
    """The ranked, authorized queryset. Countable and sliceable as it stands.

    Model instances without presentation joins: a caller that renders fetches
    those for the rows it renders (`_present`). Iterating this over a broad
    query is the whole matching set, so the page and the count use
    ``values_list`` and ``count`` on it rather than this.

    ``source_kinds`` and ``matter_id`` narrow the authorized projection in SQL,
    before anything is ranked, counted or sliced — so a narrowed page is a page
    of the narrowed results, never a filtered page of the whole ones. Neither
    widens anything: both are further conditions on `visible_documents`. The
    search page passes neither; the MCP `search_records` tool passes both
    (docs/adr/0185 §2).
    """
    term = clean_query(query)
    if not term:
        return visible_documents(user).none()
    # The fuzzy tier's similarity reads the same word as the tiers (`_build`):
    # `837SE` is `837 SE` here too, or a compact mark among other words would
    # reach a different set of near matches than its spaced spelling.
    term = bill_marks_spaced(term)

    narrowed = visible_documents(user)
    if source_kinds is not None:
        narrowed = narrowed.filter(source_kind__in=list(source_kinds))
    if matter_id is not None:
        narrowed = narrowed.filter(matter_id=matter_id)
    if narrowing is not None:
        # The search page's own filters (app/search/filters.py): conditions on
        # the result's Teema, and like the two above, only ever narrower.
        narrowed = narrowed.filter(narrowing)
    scoped = narrowed.annotate(
        # Computed only for Matter rows. PostgreSQL's CASE short-circuits, so
        # `word_similarity` is never called on a document fragment — which
        # matters when the design headroom for that kind is millions of rows.
        title_similarity=Case(
            When(
                source_kind=SearchSourceKind.MATTER,
                then=Greatest(
                    WordSimilarity(Value(term), F("title")),
                    WordSimilarity(Value(term), F("identifiers")),
                    output_field=FloatField(),
                ),
            ),
            default=Value(0.0),
            output_field=FloatField(),
        )
    )
    matched, tier, relevance = _build(term)
    return (
        scoped.filter(matched)
        .annotate(match_tier=tier, relevance=relevance)
        .order_by(*RESULT_ORDER)
    )


#: The ranking, deterministic to the last row.
RESULT_ORDER = (
    "-match_tier",
    "-relevance",
    "-matter__reference_year",
    "-matter__reference_number",
    "source_kind",
    "source_locator",
    # The last tie-break, and the only one guaranteed to break the tie.
    # Everything above it can repeat: an archive Matter has no reference at
    # all, and two fragments of two different files attached to the same
    # Matter are both "lk 3". Without a unique final key PostgreSQL is free to
    # return those rows in a different order on every request, which moves
    # results between pages — a row that vanishes on the next page, or appears
    # on two, for no reason a reader can see (ENG-048).
    "pk",
)

#: The orders a reader can pick on `/otsing/` (KO 17.12.2026). Each ends in
#: `RESULT_ORDER`, so every one is deterministic to the last row and a page is
#: the same rows on every request. «avatud» is the page's default: the open
#: Teemad first, then the ranking. The MCP tools and every other caller keep
#: the plain ranking («vastavus»).
ORDER_RELEVANCE = "vastavus"
ORDER_OPEN_FIRST = "avatud"
ORDER_TITLE = "pealkiri"
ORDER_CHANGED = "muudetud"
ORDER_OWNER = "vastutaja"
#: A to Z as Estonian reads it, õ ä ö ü after w and capitals beside small
#: letters, the register's own «Pealkiri» order (UI test 22.12.2026, L-228).
_TITLE_IN_ESTONIAN_ORDER = Collate(Lower("matter__title"), "et-x-icu").asc(nulls_last=True)
ORDERINGS: dict[str, tuple[Any, ...]] = {
    ORDER_RELEVANCE: RESULT_ORDER,
    ORDER_OPEN_FIRST: (F("matter__is_open").desc(nulls_last=True), *RESULT_ORDER),
    ORDER_TITLE: (_TITLE_IN_ESTONIAN_ORDER, *RESULT_ORDER),
    ORDER_CHANGED: (F("matter__updated_at").desc(nulls_last=True), *RESULT_ORDER),
    ORDER_OWNER: (F("matter__owner__display_name").asc(nulls_last=True), *RESULT_ORDER),
}


def result_count(*, query: str, user: Any) -> int:
    """How many results this user has. Never includes anything they cannot see.

    A ``COUNT(*)`` over the same filtered queryset the page is sliced from, and
    nothing else: no ranking, no sort, no presentation joins. It used to be a
    second copy of the whole ranked search wrapped in a count (ENG-010).
    """
    with index_first():
        return search_documents(query=query, user=user).count()


def matching_matter_ids(*, query: str, user: Any) -> QuerySet[SearchDocument, Any]:
    """The Matters this query reaches, as a subquery for another queryset.

    The register's live search narrows itself with this rather than growing a
    text search of its own. One projection, one set of tiers, one authorization
    predicate — a second full-text implementation over the same Matters would
    be a second opinion about what a word means, and the two would drift
    (Stage-2E.1 brief 8).

    Returns a values queryset rather than a list of ids on purpose: composed
    into ``filter(pk__in=...)`` it stays a single SQL statement, so a keystroke
    over a corpus-scale register never becomes a Python-side pass over
    thousands of rows.

    ``order_by()`` clears the ranking first. Ordering columns join a ``SELECT
    DISTINCT`` and a ``GROUP BY``, and the ranking annotations are not columns
    the caller wants — leaving them in produces a subquery PostgreSQL rejects.

    Ranking is deliberately discarded here. The register has its own sort
    (``?jarjestus=``), and silently reordering it by relevance the moment
    somebody types would move rows for reasons the column headers do not
    explain.
    """
    return search_documents(query=query, user=user).order_by().values("matter_id")


@dataclass(frozen=True)
class SearchPage:
    """One page of results, and the paginator that says where it sits."""

    results: list[SearchResult]
    page: Page

    @property
    def total(self) -> int:
        return self.page.paginator.count


def search_page(
    *,
    query: str,
    user: Any,
    page_number: Any = None,
    per_page: int = RESULTS_PER_PAGE,
    source_kinds: Collection[str] | None = None,
    matter_id: Any = None,
    narrowing: Q | None = None,
    order: str = ORDER_RELEVANCE,
    total: int | None = None,
) -> SearchPage:
    """A numbered page of the ranked results, every one of them reachable.

    Offset pagination over an order that ends in the primary key, so a page is
    the same rows on every request and consecutive pages neither repeat nor
    skip a row (ENG-048). Authorization is in the queryset being sliced, so a
    row the reader may not see is not a gap on their page: it was never one of
    their results.

    `Paginator.get_page` is the malformed-input policy, and it is the
    register's too: anything that is not a page number reads as the first page,
    and a number past the end reads as the last one.

    Two statements, each bounded by what it answers: the page's ids in rank
    order **with the total beside them**, and the page's rows with what they
    need to render (plus excerpts, for the rows that have a body).

    **One statement, not two** (2026-10-17 audit, JPERF-006). The total used to
    be its own ``COUNT(*)`` before the ranking statement. It is now carried by
    the ranking statement itself (`_total`): ``COUNT(*) OVER ()`` where an index
    answers the term, so one pass over the matches yields both; and, for a term
    the planner would answer by reading the whole projection, the same
    ``COUNT(*)`` as a scalar subquery, which keeps its parallel scan. Either way
    it is computed over the same filtered, authorized rows before the page's
    ``LIMIT``, so it is the number the ``COUNT(*)`` gave. A page past the end,
    which returns no rows to carry the total, falls back to counting and then
    reads the last page, exactly as `Paginator.get_page` did.

    ``source_kinds`` and ``matter_id`` are `search_documents`' narrowing, applied
    before the ranking statement — the page, its total and its numbering are all
    of the narrowed set.
    """
    term = clean_query(query)
    page = _counted_page(
        term,
        user,
        page_number,
        per_page,
        source_kinds=source_kinds,
        matter_id=matter_id,
        narrowing=narrowing,
        order=order,
        total=total,
    )
    results = _present(list(page.object_list), term=term, user=user)
    page.object_list = results
    return SearchPage(results=results, page=page)


#: Page numbers answered in one statement. Anything above is past the end of any
#: projection this application holds (a million rows is 20,000 pages of 50), and
#: is answered the old way: counted, then the last page.
_DIRECT_PAGE_LIMIT = 1_000_000


def _count(ranked: Any) -> int:
    """How many rows `ranked` matches: a ``COUNT(*)`` of its keys alone.

    Its own statement, after the page's rows. Until 2026-12-15 the total rode in
    the ranking statement — a ``COUNT(*) OVER ()``, or a scalar subquery where
    the planner scanned everything (JPERF-006). That paid while both were
    sequential scans of every row. Since `index_first` both are index scans,
    and carrying the window made PostgreSQL rank and keep every match before it
    could cut the page: measured on production (_worklogs/speed-2026-12-15),
    «eelnõu» (36,553 matches) took 2.43 s as one statement and 1.21 s + 0.85 s
    as two; «maks» 2.23 s against 1.09 s + 0.61 s; a rare word costs the same
    either way. Counting keys only also skips every rank and tier expression.

    The SQL is Django's own compilation of the authorized queryset, with every
    value still a bound parameter; nothing typed reaches the string.
    """
    sql, params = ranked.order_by().values("pk").query.sql_with_params()
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT COUNT(*) FROM ({sql}) AS matched", params)  # noqa: S608
        return int(cursor.fetchone()[0])


class _CountedPaginator(Paginator):
    """A `Paginator` whose total was read beside the page rather than counted apart."""

    def __init__(self, total: int, per_page: int) -> None:
        super().__init__([], per_page)
        self.__dict__["count"] = total  # the `cached_property`, already answered


def _counted_page(
    term: str,
    user: Any,
    page_number: Any,
    per_page: int,
    *,
    source_kinds: Collection[str] | None = None,
    matter_id: Any = None,
    narrowing: Q | None = None,
    order: str = ORDER_RELEVANCE,
    total: int | None = None,
) -> Page:
    """`Paginator(_ranked(...), per_page).get_page(page_number)`, with the total counted after.

    The same page for every input `get_page` accepts: anything that is not a
    whole number is page 1, and a number below 1 or past the end is the last
    page — which is the one case that needs the total before the rows, so it is
    answered the old way.
    """
    if not term:
        return Paginator([], per_page).get_page(page_number)
    try:
        if isinstance(page_number, float) and not page_number.is_integer():
            raise ValueError
        number = int(page_number)
    except (TypeError, ValueError):
        number = 1
    with index_first():
        return _counted_page_of(
            term, user, number, per_page, source_kinds, matter_id, narrowing, order, total
        )


def _counted_page_of(
    term: str,
    user: Any,
    number: int,
    per_page: int,
    source_kinds: Collection[str] | None,
    matter_id: Any,
    narrowing: Q | None = None,
    order: str = ORDER_RELEVANCE,
    known_total: int | None = None,
) -> Page:
    """`_counted_page` once the page number is read; run under `index_first`.

    ``known_total``: the caller already counted the same rows (the search
    page's facets, `search_facets`), so a full page is not counted again.
    """
    ranked = _ranked(
        term,
        user,
        source_kinds=source_kinds,
        matter_id=matter_id,
        narrowing=narrowing,
        order=order,
    )
    # A page number no corpus reaches — `?leht=99999999999999999999999` — is past
    # the end by definition, and its offset would not fit the database's integer.
    if 1 <= number <= _DIRECT_PAGE_LIMIT:
        bottom = (number - 1) * per_page
        rows = list(ranked[bottom : bottom + per_page])
        if rows:
            # A page that is not full is the last one, so its rows give the
            # total and nothing needs counting; a full page is counted apart.
            if len(rows) < per_page:
                total = bottom + len(rows)
            elif known_total is not None:
                total = known_total
            else:
                total = _count(ranked)
            return Page(rows, number, _CountedPaginator(total, per_page))
        if number == 1:
            return Page([], 1, _CountedPaginator(0, per_page))
    return Paginator(ranked, per_page).get_page(number)


def record_day_expression() -> Coalesce:
    """The day a projected record belongs to, as SQL: its own date, kind by kind.

    The same days the MCP rows report (`app.mcp_server.readers._source_dates`): an entry's day,
    a sent opinion's send, a document's acquisition, an engagement's, development's, position's,
    overview's, deadline's and work victory's own date, an old OneNote page's creation, and a
    Teema's arrival. A record with none is NULL. Read by `search_pool`, so a date range and a
    date order are applied *before* the page of results is cut, not after.
    """
    from app.submissions.enums import SubmissionStatus

    sent = [SubmissionStatus.SENT, SubmissionStatus.WITHDRAWN, SubmissionStatus.SUPERSEDED]
    return Coalesce(
        TruncDate("entry__occurred_at"),
        Case(
            When(submission__status__in=sent, then=TruncDate("submission__sent_at")),
            output_field=DateField(),
        ),
        TruncDate("document__current_version__acquired_at"),
        "engagement__occurred_on",
        "development__occurred_on",
        "external_position__stated_on",
        "website_overview__published_on",
        "important_date__date_value",
        "work_victory__period_date",
        TruncDate("matter_source_page__source_page__source_created_at"),
        Case(
            When(source_kind=SearchSourceKind.MATTER, then="matter__received_date"),
            output_field=DateField(),
        ),
        output_field=DateField(),
    )


def search_pool(
    *,
    query: str,
    user: Any,
    limit: int,
    source_kinds: Collection[str] | None = None,
    since: Any = None,
    until: Any = None,
    newest_first: bool = False,
) -> tuple[list[SearchResult], int]:
    """The best ``limit`` results *after* a date range, in rank order or newest first.

    ``(results, total)``: ``total`` counts every authorized match inside the range. Authorization
    is `search_documents`' own; the range and the order are further conditions on it. A record
    with no date of its own is outside a given range and last under ``newest_first``.
    """
    term = clean_query(query)
    if not term:
        return [], 0
    ranked = search_documents(query=term, user=user, source_kinds=source_kinds)
    if since is not None or until is not None or newest_first:
        ranked = ranked.annotate(record_day=record_day_expression())
        if since is not None:
            ranked = ranked.filter(record_day__gte=since)
        if until is not None:
            ranked = ranked.filter(record_day__lte=until)
        if newest_first:
            ranked = ranked.order_by(F("record_day").desc(nulls_last=True), *RESULT_ORDER)
    with index_first():
        total = ranked.count()
        # `match_tier` and `relevance` are annotations django-stubs cannot see, as in `_ranked`.
        rows = list(ranked.values_list("pk", "match_tier", "relevance")[:limit])  # type: ignore[misc]
    return _present(rows, term=term, user=user), total


def search(*, query: str, user: Any, limit: int = RESULTS_PER_PAGE) -> list[SearchResult]:
    """Find things. Authorization first, deterministic tiers, then relevance.

    The first ``limit`` results. The page uses :func:`search_page`, which can
    reach the rest.
    """
    term = clean_query(query)
    with index_first():
        rows = list(_ranked(term, user)[:limit])
    return _present(rows, term=term, user=user)


def _ranked(
    term: str,
    user: Any,
    *,
    source_kinds: Collection[str] | None = None,
    matter_id: Any = None,
    narrowing: Q | None = None,
    order: str = ORDER_RELEVANCE,
) -> Any:
    """``(pk, tier, relevance)`` in rank order — the slim ranking statement.

    An empty term, including a refused one, is no results, and asks the
    database nothing.
    """
    if not term:
        return []
    # The two annotations are invisible to django-stubs, not to Django.
    ranked = search_documents(
        query=term,
        user=user,
        source_kinds=source_kinds,
        matter_id=matter_id,
        narrowing=narrowing,
    )
    if order != ORDER_RELEVANCE:
        ranked = ranked.order_by(*ORDERINGS.get(order, RESULT_ORDER))
    return ranked.values_list("pk", "match_tier", "relevance")  # type: ignore[misc]


def _present(
    ranked: list[tuple[Any, Any, Any]],
    *,
    term: str,
    user: Any,
    fetched: dict[Any, SearchDocument] | None = None,
) -> list[SearchResult]:
    """The page's rows, in rank order, with what they need to render.

    Fetched through :func:`visible_documents` rather than by primary key alone.
    The ids came from an authorized query a moment ago, so this is redundant;
    it is here because "the ids are already checked" is exactly the assumption
    that stops being true when somebody later reuses this function.

    ``fetched``: the rows already read, with `PRESENTATION_RELATIONS`, by an
    authorized statement of the caller's (the grouped page's best hits).
    A Teema row is excerpted from its own text alone: a title excerpt only
    repeated the heading above it.
    """
    if not ranked:
        return []
    documents = (
        fetched
        if fetched is not None
        else {
            document.pk: document
            for document in visible_documents(user)
            .filter(pk__in=[pk for pk, _, _ in ranked])
            .select_related(*PRESENTATION_RELATIONS)
        }
    )
    ordered = [
        (documents[pk], tier, relevance) for pk, tier, relevance in ranked if pk in documents
    ]
    snippets = _snippets_for([document for document, _, _ in ordered], term=term, user=user)
    return [
        SearchResult(
            matter=document.matter,
            match_kind=TIER_MATCH_KIND.get(int(tier or TIER_FULLTEXT), MATCH_FULLTEXT),
            rank=float(relevance or 0.0),
            source_kind=document.source_kind,
            source_locator=readable_locator(document.source_kind, document.source_locator),
            source_title=_source_title(document),
            document_title=document.document.title if document.document else "",
            document_id=document.document_id,
            document_version_id=document.document_version_id,
            document_file=(
                file_link(document.document_version)
                if document.document_id and document.document_version_id
                else None
            ),
            entry_id=document.entry_id,
            submission_id=document.submission_id,
            source_page_id=document.matter_source_page_id,
            snippet=snippets.get(document.pk, ()),
            source_object_id=document.source_object_id,
            fragment_id=document.fragment_id,
        )
        for document, tier, relevance in ordered
    ]


#: Kinds whose row title is not already on the result under another name.
_OWN_TITLE_KINDS = frozenset(
    {
        SearchSourceKind.ENTRY.value,
        SearchSourceKind.SUBMISSION.value,
        SearchSourceKind.ENGAGEMENT.value,
        SearchSourceKind.PROCEDURAL_DEVELOPMENT.value,
        SearchSourceKind.EXTERNAL_POSITION.value,
        SearchSourceKind.LEGACY_SOURCE_PAGE.value,
        SearchSourceKind.WEBSITE_OVERVIEW.value,
        SearchSourceKind.IMPORTANT_DATE.value,
        SearchSourceKind.WORK_VICTORY.value,
    }
)


def _source_title(document: SearchDocument) -> str:
    """The row's own title, where it is not the Teema's or a document's name.

    Read from the projection row, which the reader was just authorized to see —
    the same row, and the same visibility, as the excerpt beside it.
    """
    if document.source_kind not in _OWN_TITLE_KINDS:
        return ""
    # A withdrawn opinion stays findable — the letter went — but says so, not as
    # a standing «Arvamus» (L-155). A deleted one is not found (`visible_documents`).
    submission = document.submission if document.submission_id else None
    if submission is not None:
        from app.submissions.enums import SubmissionStatus

        if submission.status == SubmissionStatus.WITHDRAWN:
            return f"{document.title} · tagasi võetud"
    return str(document.title)


class TsQueryOr(Func):
    """``(a || b)`` over two tsqueries: either one's words are worth marking."""

    template = "(%(expressions)s)"
    arg_joiner = " || "
    output_field = TextField()


#: How the Postipoiss import begins the note it leaves on an imported letter
#: (app/legacy_import/postipoiss.py `_provenance`).
_IMPORT_NOTE = re.compile(r"\APostipoiss \S+\.\s*Teema alus: ")


def is_import_note(body: str) -> bool:
    """Whether a body is only the import's own bookkeeping about a letter.

    «Postipoiss V2019-0276. Teema alus: Automaatne…» says how the letter was
    paired, not what it says, and as a hit's excerpt it crowded out the title
    that does (live user test L-174). The row still matches and still shows its
    title and source; only the excerpt is left out.
    """
    return bool(_IMPORT_NOTE.match(body))


def _snippets_for(
    documents: list[SearchDocument], *, term: str, user: Any, titles: bool = False
) -> dict[Any, tuple[SnippetRun, ...]]:
    """Highlighted excerpts for the rows about to be rendered, and no others.

    A second query rather than an annotation on the first. ``ts_headline`` is
    expensive — it re-parses the text it is summarising — and annotating it onto
    the ranked queryset would compute it for every row the filter matched, not
    the fifty being shown.

    The queryset is re-scoped through :func:`visible_documents` rather than
    fetched by primary key alone. The ids came from an authorized query a moment
    ago, so this is redundant; it is here because "the ids are already checked"
    is exactly the assumption that stops being true when somebody later reuses
    this function.

    ``titles``: a Teema row whose own text does not hold the words is excerpted
    from its title instead, marked the same way, so a group's heading says
    where its Teema matched (KO 17.12.2026). Same statement, one more column.
    """
    with_body = {
        document.pk
        for document in documents
        if document.body_text and not is_import_note(document.body_text)
    }
    teemad = (
        {document.pk for document in documents if document.source_kind == SearchSourceKind.MATTER}
        if titles
        else set()
    )
    if not with_body and not teemad:
        return {}

    highlight: Any = SearchQuery(straight_quotes(term), config="estonian", search_type="websearch")
    words = _plain_words(term)
    if words:
        # A word matched by its beginning is marked as well: the stem-prefix
        # tier's own query, so «seadus» marks «seaduse» in the excerpt.
        highlight = TsQueryOr(
            highlight, tsquery_of(_tsquery_text(words, prefix=True), config="estonian")
        )
    rows = (
        visible_documents(user)
        .filter(pk__in=with_body | teemad)
        .annotate(
            headline=Headline(
                Value("estonian"),
                F("body_text"),
                highlight,
                Value(HEADLINE_OPTIONS),
            ),
            title_headline=Case(
                When(
                    pk__in=teemad,
                    then=Headline(
                        Value("estonian"), F("title"), highlight, Value(HEADLINE_OPTIONS)
                    ),
                ),
                default=Value(""),
                output_field=TextField(),
            )
            if teemad
            else Value("", output_field=TextField()),
        )
        .values_list("pk", "headline", "title_headline")
    )
    snippets: dict[Any, tuple[SnippetRun, ...]] = {}
    for pk, headline, title_headline in rows:
        runs = _split_highlights(headline or "") if pk in with_body else ()
        if pk in teemad and not any(run.highlight for run in runs):
            in_title = _split_highlights(title_headline or "")
            if any(run.highlight for run in in_title):
                runs = in_title
        if runs:
            snippets[pk] = runs
    return snippets


def _split_highlights(headline: str) -> tuple[SnippetRun, ...]:
    """Marked text into runs, so the template can render without raw HTML.

    The markers are two private-use bracket characters that PostgreSQL inserted
    and that cannot occur in the source text. Splitting on them here means the
    page never receives a string that has to be trusted — every run is escaped
    normally and the highlight is a tag the template writes itself.
    """
    runs: list[SnippetRun] = []
    for chunk in headline.split(HIGHLIGHT_START):
        if HIGHLIGHT_STOP in chunk:
            highlighted, _, rest = chunk.partition(HIGHLIGHT_STOP)
            if highlighted:
                runs.append(SnippetRun(text=highlighted, highlight=True))
            if rest:
                runs.append(SnippetRun(text=rest, highlight=False))
        elif chunk:
            runs.append(SnippetRun(text=chunk, highlight=False))
    return tuple(runs)


def search_matters(
    *,
    query: str,
    user: Any,
    limit: int = RESULTS_PER_PAGE,
    open_first: bool = False,
    with_other_work: bool = False,
) -> list[SearchResult]:
    """Matter-level results only.

    Kept for callers that want the Stage-2A behaviour — a navigation shortcut,
    a picker — rather than the full mixed corpus. The Matter's owner, addressee
    and stage are joined because the header's suggestions print them.
    ``open_first``: the open Teemad before the closed ones, each in rank order
    (the header's suggestions, KO 17.12.2026).
    ``with_other_work``: the «Muud tööd» pages too (docs/adr/0290). Asked for by the
    header alone; every picker here chooses a Teema.
    """
    documents = search_documents(query=query, user=user).filter(source_kind=SearchSourceKind.MATTER)
    if not with_other_work:
        documents = documents.filter(matter__is_other_work=False)
    if open_first:
        documents = documents.order_by(*ORDERINGS[ORDER_OPEN_FIRST])
    documents = documents.select_related(
        "matter", "matter__owner", "matter__stage", "matter__addressee_organisation"
    )[:limit]
    return [
        SearchResult(
            matter=document.matter,
            match_kind=TIER_MATCH_KIND.get(
                int(getattr(document, "match_tier", TIER_FULLTEXT)), MATCH_FULLTEXT
            ),
            rank=float(getattr(document, "relevance", 0.0) or 0.0),
        )
        for document in documents
    ]


class Facet(NamedTuple):
    """One (state, owner) cell of the matches: its rows and its Teemad."""

    is_open: bool | None
    owner_id: Any
    owner_name: str
    rows: int
    teemad: int


def search_facets(
    *,
    query: str,
    user: Any,
    source_kinds: Collection[str] | None = None,
    narrowing: Q | None = None,
) -> list[Facet]:
    """The matches counted by Teema state and owner, one statement.

    What the page's Avatud/Suletud counts and its «Vastutaja» choices are read
    from (KO 17.12.2026). The caller leaves the state and owner conditions out
    of ``narrowing``, so each count describes what choosing it would show. Keys
    only, no ranking expressions, like `_count`. A Teema has one state and one
    owner, so the Teemad of the cells add up to the Teemad of the matches —
    the grouped page's total.
    """
    term = clean_query(query)
    if not term:
        return []
    with index_first(), bitmap_first():
        rows = (
            search_documents(query=term, user=user, source_kinds=source_kinds, narrowing=narrowing)
            .order_by()
            .values_list("matter__is_open", "matter__owner_id", "matter__owner__display_name")
            .annotate(rows=Count("pk"), teemad=Count("matter_id", distinct=True))
        )
        return [
            Facet(is_open, owner, name or "", int(n), int(teemad))
            for is_open, owner, name, n, teemad in rows
        ]


# -- results grouped by Teema (KO 17.12.2026) ----------------------------------

#: How many of a Teema's hits its group shows; «Näita kõiki N vastet selles
#: teemas» opens the rest.
GROUP_HITS = 3

#: Teemad per page when grouped.
GROUPS_PER_PAGE = 20

_GROUP_RANK = (
    "-best_tier",
    "-best_relevance",
    "-matter__reference_year",
    "-matter__reference_number",
    "matter_id",
)
GROUP_ORDERINGS: dict[str, tuple[Any, ...]] = {
    ORDER_RELEVANCE: _GROUP_RANK,
    ORDER_OPEN_FIRST: (F("matter__is_open").desc(nulls_last=True), *_GROUP_RANK),
    ORDER_TITLE: (_TITLE_IN_ESTONIAN_ORDER, *_GROUP_RANK),
    ORDER_CHANGED: (F("matter__updated_at").desc(nulls_last=True), *_GROUP_RANK),
    ORDER_OWNER: (F("matter__owner__display_name").asc(nulls_last=True), *_GROUP_RANK),
}


@dataclass(frozen=True)
class SearchGroup:
    """One Teema of the matches: its own result when its title matched, and its best hits."""

    matter: Matter
    title_hit: SearchResult | None
    hits: list[SearchResult]
    #: Every match in this Teema except the Teema itself.
    hit_count: int

    @property
    def more(self) -> int:
        return max(self.hit_count - len(self.hits), 0)


@dataclass(frozen=True)
class SearchGroupPage:
    groups: list[SearchGroup]
    page: Page


def search_grouped_page(
    *,
    query: str,
    user: Any,
    page_number: Any = None,
    per_page: int = GROUPS_PER_PAGE,
    source_kinds: Collection[str] | None = None,
    narrowing: Q | None = None,
    order: str = ORDER_OPEN_FIRST,
    total: int | None = None,
) -> SearchGroupPage:
    """A numbered page of Teemad, each with its best `GROUP_HITS` hits.

    Two statements and the excerpts: the page's Teemad in order (one row per
    Teema, ranked by its best hit), and their best hits with what they render
    (a window over just those Teemad). ``total`` is the number of Teemad when
    the caller has it (`Facet.teemad`); otherwise a full page is counted.
    """
    term = clean_query(query)
    if not term:
        return SearchGroupPage([], Paginator([], per_page).get_page(page_number))
    try:
        number = int(page_number)
    except (TypeError, ValueError):
        number = 1
    with index_first():
        documents = search_documents(
            query=term, user=user, source_kinds=source_kinds, narrowing=narrowing
        )
        grouped = (
            documents.order_by()
            .values(
                "matter_id",
                "matter__is_open",
                "matter__title",
                "matter__updated_at",
                "matter__owner__display_name",
                "matter__reference_year",
                "matter__reference_number",
            )
            .annotate(
                best_tier=Max("match_tier"),
                best_relevance=Max("relevance"),
                hits=Count("pk", filter=~Q(source_kind=SearchSourceKind.MATTER)),
            )
            .order_by(*GROUP_ORDERINGS.get(order, _GROUP_RANK))
        )
        if not 1 <= number <= _DIRECT_PAGE_LIMIT:
            number = 1
        # The Teemad and their count aggregate every match. The best hits
        # below are a few Teemad's rows, which the `matter_id` index serves.
        with bitmap_first():
            bottom = (number - 1) * per_page
            rows = list(grouped[bottom : bottom + per_page])
            if not rows and number > 1:
                count = total if total is not None else _count_groups(grouped)
                number = max((count + per_page - 1) // per_page, 1)
                bottom = (number - 1) * per_page
                rows = list(grouped[bottom : bottom + per_page])
            if len(rows) < per_page:
                count = bottom + len(rows)
            elif total is not None:
                count = total
            else:
                count = _count_groups(grouped)
        ids = [row["matter_id"] for row in rows]
        best = (
            documents.filter(matter_id__in=ids)
            .annotate(
                group_rank=Window(
                    RowNumber(),
                    partition_by=[F("matter_id")],
                    order_by=[
                        Case(
                            When(source_kind=SearchSourceKind.MATTER, then=Value(0)),
                            default=Value(1),
                        ).asc(),
                        F("match_tier").desc(),
                        F("relevance").desc(),
                        F("source_kind").asc(),
                        F("source_locator").asc(),
                        F("pk").asc(),
                    ],
                )
            )
            .filter(group_rank__lte=GROUP_HITS + 1)
            .order_by()
            .select_related(*PRESENTATION_RELATIONS)
            if ids
            else []
        )
        # The best hits are read whole, with what they render, by the same
        # authorized statement: no second fetch by id.
        rows_of: dict[Any, SearchDocument] = {document.pk: document for document in best}
        results = _present(
            [
                (pk, getattr(d, "match_tier", None), getattr(d, "relevance", None))
                for pk, d in rows_of.items()
            ],
            term=term,
            user=user,
            fetched=rows_of,
        )
    by_matter: dict[Any, list[SearchResult]] = {}
    for result in results:
        by_matter.setdefault(result.matter.pk, []).append(result)
    groups = []
    for row in rows:
        found = by_matter.get(row["matter_id"])
        if not found:
            continue
        title_hit = next((r for r in found if r.is_matter), None)
        hits = [r for r in found if not r.is_matter][:GROUP_HITS]
        groups.append(
            SearchGroup(
                matter=found[0].matter,
                title_hit=title_hit,
                hits=hits,
                hit_count=int(row["hits"]),
            )
        )
    page = Page(groups, number, _CountedPaginator(count, per_page))
    return SearchGroupPage(groups, page)


def _count_groups(grouped: Any) -> int:
    """How many Teemad `grouped` has: one row per Teema, counted.

    A query that compiles to nothing (a narrowing such as ``pk__in=[]``) has no
    SQL to wrap; Django answers such a query with no rows, and so does this.
    """
    try:
        sql, params = grouped.order_by().query.sql_with_params()
    except EmptyResultSet:
        return 0
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT COUNT(*) FROM ({sql}) AS teemad", params)  # noqa: S608
        return int(cursor.fetchone()[0])
