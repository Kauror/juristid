"""Late is decided once, in Python, from the day the page was built.

DUP-06. Three templates compared a date against `today` themselves:

    {% if matter.response_deadline and matter.response_deadline < today %}
    {% if not row.is_effective_date and row.record.period_end < today %}
    {% if row.effective_date.period_end < today %}

`app/matters/overview.py`'s docstring states the rule they broke — *"**One
definition of overdue.** Everything dated comes from `app.matters.work_items` …
A second idea of *late* written next door is how a department head ends up
looking at two screens that disagree about the same Matter."* — and
`WorkItem` says why the comparison cannot live in a template at all: *"a Django
template cannot hand an argument to a property — and a row that had to be told
what day it is would end up being told twice, differently."*

That is the defect, and it is about **provenance**, not arithmetic. `today` in a
template is whatever the view happened to put in the context; two views can put
two different things there, and one of them can put nothing at all — in which
case the comparison silently reads `None` and every date renders as not-late.

The predicate itself is unchanged on purpose. `wi.outstanding_response_deadlines`
knows a stronger rule — a `Järgmiseks` supersedes the register's date
(docs/adr/0050) — and adopting it here would change what the rail shows. That is
a product decision, and this round is a cleanup.

That stronger rule answers *what is on a lawyer's desk today*, and only that. It
is not a statement that Koda has responded — `wi.response_obligations` is the
function that asks that, and an open `Järgmiseks` does not discharge it. The
rail reads the operational side, which is the right one for a work surface; the
distinction is recorded here so the next reader does not take one for the other.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.django_db

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"


# ---------------------------------------------------------------------------
# No template decides this any more
# ---------------------------------------------------------------------------


def test_no_template_compares_a_date_against_today():
    """The whole class, not the three that were found.

    A grep rather than three assertions, because the next copy will be written
    somewhere none of them looks — and the reason it is wrong is the same
    wherever it appears.
    """
    offenders = [
        f"{path.relative_to(TEMPLATES)}:{number}"
        for path in TEMPLATES.rglob("*.html")
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if ("< today" in line or "> today" in line) and "{%" in line
    ]

    assert not offenders, (
        "a template is deciding whether a date has passed: "
        + ", ".join(offenders)
        + ". `today` in a template is whatever the view put there; decide it on "
        "the read model, the way `WorkItem` does."
    )
