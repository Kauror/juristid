"""What can stand on «Minu statistika töölaud» (docs/adr/0281).

A closed list: Ülevaade's panels, the blocks and cards of Teemad and Tegevus, and the
signed-in person's own figures from «Minu statistika» (docs/adr/0223).
Ajalugu and Andmekvaliteet describe the data rather than Koda's work and stay in
Haldus. A tile names one of these by key; anything else is refused before a write.

This module only names them. How one is read is `app.reporting.board_reading`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from app.matters.my_statistics import OWN
from app.reporting import context as ctx
from app.reporting import proposal_outcomes, services
from app.reporting.chart_spec import GROUPS, PANEL_TITLES
from app.reporting.context import ReportingContext
from app.reporting.metric_catalogue import CATALOGUE
from app.reporting.opinion_stats import TREND_TITLES

#: How a block is drawn: the partial its body comes from (`board_reading`).
PANEL = "panel"
TREND_PANEL = "trend_panel"
SUCCESS = "success"
PROPOSALS = "proposals"
CARD = "card"
COMPARISON = "comparison"
TREND = "trend"
COMPOSITION = "composition"
MATRIX = "matrix"
OWN_FIGURE = "own"

#: The width of a tile in the row of small ones over the rest of the board; the others are
#: thirds of it. Only a single number may have it.
SMALL = 0

ULEVAADE_PREFIX = "ulevaade-"
SUCCESS_KEY = f"{ULEVAADE_PREFIX}arvestamine"
PROPOSALS_KEY = f"{ULEVAADE_PREFIX}ettepanekud"

OWN_PREFIX = "oma-"
OWN_TAB = "oma"
#: On the board an own figure stands beside the department's, so four say whose they are.
_OWN_LABELS = {
    "saadetud": "Minu saadetud arvamused",
    "lopetatud": "Minu lõpetatud teemad",
    "uued": "Minu uued teemad",
    "menetluses": "Minu menetluses teemad",
}

#: The filters a block of Ülevaade keeps; the trend range only means something to a trend.
PARAM_JURIST = "jurist"
PARAM_TREND = "trend"

#: The filters a block of Teemad or Tegevus keeps: everything but the period, which
#: is the board's.
CONTEXT_FILTERS = (
    ctx.PARAM_RECORD_MODE,
    ctx.PARAM_ORIGIN,
    ctx.PARAM_OWNER,
    ctx.PARAM_POLICY_AREA,
    ctx.PARAM_STAGE,
    ctx.PARAM_TRACK,
    ctx.PARAM_TAG,
)

#: Longer than any key a filter takes; a hand-made request does not fill the table.
MAX_FILTER_LENGTH = 200


@dataclass(frozen=True)
class Block:
    key: str
    label: str
    #: The Statistika tab the block stands on (`views.TABS`), or `OWN_TAB`.
    tab: str
    kind: str
    #: The width a new tile takes: thirds of the board, or `SMALL`.
    width: int = 1

    @property
    def is_opinion(self) -> bool:
        """Read by Ülevaade's own reader rather than by a catalogued metric."""
        return self.tab == "arvamused"

    @property
    def is_own(self) -> bool:
        """The signed-in person's own figure: no filter, and nobody else's to ask for."""
        return self.kind == OWN_FIGURE

    @property
    def is_number(self) -> bool:
        """One number and nothing else."""
        return self.kind in (OWN_FIGURE, CARD)

    @property
    def department_only(self) -> bool:
        """Never one lawyer's (ADR 0264)."""
        return self.kind in (SUCCESS, PROPOSALS)


def _opinion_blocks() -> list[Block]:
    blocks = [
        Block(f"{ULEVAADE_PREFIX}{key}", PANEL_TITLES[key], "arvamused", PANEL)
        for key in ("kuud", "voog")
    ]
    blocks += [
        Block(f"{ULEVAADE_PREFIX}{key}", title, "arvamused", PANEL, width=2)
        for key, (title, _heading, _anchor) in GROUPS.items()
    ]
    blocks += [
        Block(f"{ULEVAADE_PREFIX}{key}", PANEL_TITLES[key], "arvamused", PANEL)
        for key in ("aeg", "otsus")
    ]
    blocks += [
        Block(SUCCESS_KEY, proposal_outcomes.SUCCESS_TITLE, "arvamused", SUCCESS),
        Block(PROPOSALS_KEY, proposal_outcomes.TITLE, "arvamused", PROPOSALS),
    ]
    blocks += [
        Block(f"{ULEVAADE_PREFIX}trend-{key}", title, "arvamused", TREND_PANEL)
        for key, title in TREND_TITLES.items()
    ]
    return blocks


def _own_blocks() -> list[Block]:
    return [
        Block(
            f"{OWN_PREFIX}{figure.key}",
            _OWN_LABELS.get(figure.key, figure.label),
            OWN_TAB,
            OWN_FIGURE,
            width=SMALL,
        )
        for figure in OWN
    ]


def _metric_blocks() -> list[Block]:
    groups: tuple[tuple[str, str, int, list[str]], ...] = (
        ("teemad", CARD, SMALL, services.MATTERS_CARDS),
        ("teemad", TREND, 1, services.MATTERS_TRENDS),
        ("teemad", MATRIX, 3, services.MATTERS_MATRICES),
        ("teemad", MATRIX, 3, services.MATTERS_COMPOSITION_MATRICES),
        ("teemad", COMPOSITION, 1, services.MATTERS_CHARTS),
        ("teemad", COMPOSITION, 1, services.MATTERS_TABLES),
        ("tegevus", CARD, SMALL, services.ACTIVITY_CARDS),
        ("tegevus", TREND, 1, services.ACTIVITY_TRENDS),
        ("tegevus", COMPARISON, 1, services.ACTIVITY_COMPARISONS),
        ("tegevus", MATRIX, 3, services.ACTIVITY_VOLUME_MATRICES),
        ("tegevus", COMPOSITION, 1, services.ACTIVITY_DEADLINE_CHARTS),
        ("tegevus", TREND, 1, services.ACTIVITY_ARCHIVE_TRENDS),
        ("tegevus", COMPOSITION, 1, services.ACTIVITY_ARCHIVE_CHARTS),
        ("tegevus", MATRIX, 3, services.ACTIVITY_ARCHIVE_MATRICES),
        ("tegevus", COMPOSITION, 1, services.ACTIVITY_CHARTS),
        ("tegevus", COMPOSITION, 1, services.ACTIVITY_TABLES),
    )
    return [
        Block(key, CATALOGUE[key].label_et, tab, kind, width)
        for tab, kind, width, keys in groups
        for key in keys
    ]


#: Every block by key, in the order its tab draws it.
BLOCKS: dict[str, Block] = {
    block.key: block for block in (*_opinion_blocks(), *_metric_blocks(), *_own_blocks())
}

#: What the board offers a reader before they have chosen anything (plan of 25.12.2026):
#: the block, and the name it is offered and added under. The same list for everybody,
#: each with the reader's own figure.
SUGGESTIONS: dict[str, str] = {
    "oma-saadetud": BLOCKS["oma-saadetud"].label,
    "oma-lopetatud": BLOCKS["oma-lopetatud"].label,
    "oma-uued": BLOCKS["oma-uued"].label,
    "oma-menetluses": BLOCKS["oma-menetluses"].label,
    "oma-ule-tahtaja": BLOCKS["oma-ule-tahtaja"].label,
    "ulevaade-kuud": "Arvamused kuude kaupa",
    "ulevaade-saatjad": "Arvamused saatja järgi",
    SUCCESS_KEY: BLOCKS[SUCCESS_KEY].label,
}


class UnknownBlock(ValueError):
    """A key or a filter no Statistika page offers: refused, nothing is written."""


def get(key: str) -> Block:
    try:
        return BLOCKS[key]
    except KeyError as exc:
        raise UnknownBlock(key) from exc


def recipe(block: Block, params: Mapping[str, str]) -> dict[str, str]:
    """The filters ``params`` puts on ``block``, in the form a tile keeps.

    Only what the block's own page reads, and never the period. A department-only block
    under one lawyer's filter does not exist on the page and is refused here (ADR 0264).
    """
    if block.is_own:
        return {}
    if block.is_opinion:
        names: tuple[str, ...] = (PARAM_JURIST,)
        if block.kind == TREND_PANEL:
            names += (PARAM_TREND,)
    else:
        names = CONTEXT_FILTERS
    kept = {name: str(params.get(name, "") or "").strip() for name in names}
    kept = {name: value for name, value in kept.items() if value}
    if any(len(value) > MAX_FILTER_LENGTH for value in kept.values()):
        raise UnknownBlock(block.key)
    if block.department_only and kept:
        raise UnknownBlock(block.key)
    return kept


def offered(context: ReportingContext) -> list[Block]:
    """The blocks this reader may put on the board, in order.

    The archive's figures only to who may read the archive (docs/adr/0175); the two
    «arvestamine» blocks only while they are drawn for the whole department.
    """
    department = proposal_outcomes.department_wide()
    return [
        block
        for block in BLOCKS.values()
        if (department or not block.department_only)
        and (block.is_opinion or block.is_own or not services.withheld(block.key, context))
    ]


def may_add(block: Block, context: ReportingContext) -> bool:
    if block.department_only:
        return proposal_outcomes.department_wide()
    return block.is_opinion or block.is_own or not services.withheld(block.key, context)
