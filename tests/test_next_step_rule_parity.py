"""One next-step rule, two doors, the differences kept on purpose (ENG-127).

«A date with no sentence is refused on the sentence» holds for `NextActionForm`
(PRAEGUNE TEGEVUS) and for a `Märge` that is also the next step
(`workspace.add_procedural_development`). The table below pins what each does
with the same inputs, so a difference between them is visibly deliberate:

* `NextActionForm` *is* the step, so a missing sentence is always refused;
* a `Märge` carries a step as an extra, so nothing answered is «no step».

A `Märge`'s step is the activity itself (docs/adr/0124): its «sentence» is the
title and its «date» a day after today with the step asked for.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from app.matters.action_forms import NextActionForm
from app.workflow.enums import DatePrecision
from tests import factories
from tests.marge import file_marge

pytestmark = pytest.mark.django_db

REFUSAL = "Kirjuta järgmine tegevus."
SOON = timezone.localdate() + timedelta(days=5)

#: (panel, input) -> refused on the sentence?
EXPECTED = {
    ("next_action", "empty"): True,
    ("next_action", "sentence"): False,
    ("next_action", "date"): True,
    ("next_action", "sentence+date"): False,
    ("next_action", "sentence+period"): False,
    ("progress", "empty"): False,
    ("progress", "sentence"): False,
    ("progress", "date"): True,
    ("progress", "sentence+date"): False,
}


def _next_action(shape):
    data = {
        "empty": {},
        "sentence": {"text": "Vaatan eelnõu üle"},
        "date": {"target_date": SOON.isoformat()},
        "sentence+date": {"text": "Vaatan eelnõu üle", "target_date": SOON.isoformat()},
        "sentence+period": {
            "text": "Vaatan eelnõu üle",
            "next_precision": DatePrecision.MONTH,
            "next_month": str(SOON.month),
            "next_year": str(SOON.year),
        },
    }[shape]
    form = NextActionForm(data, periods=True)
    form.is_valid()
    return form.errors.get("text", [])


def _progress(shape):
    today = timezone.localdate().isoformat()
    data = {
        # No sentence and no step: refused as empty, but not for a missing
        # sentence of a step, which is the only thing asked here.
        "empty": {"occurred_on": today},
        # A sentence on a day that is not ahead: the box is inert.
        "sentence": {"title": "Vaatan eelnõu üle", "occurred_on": today, "as_next_step": "on"},
        "date": {"occurred_on": SOON.isoformat(), "as_next_step": "on"},
        "sentence+date": {
            "title": "Vaatan eelnõu üle",
            "occurred_on": SOON.isoformat(),
            "as_next_step": "on",
        },
    }[shape]
    matter = factories.MatterFactory()
    filed = file_marge(matter=matter, author=matter.owner, data=data)
    return [filed.error] if filed.error else []


@pytest.mark.parametrize(("panel", "shape"), sorted(EXPECTED))
def test_each_door_applies_the_rule_as_the_table_says(panel, shape):
    refusals = _next_action(shape) if panel == "next_action" else _progress(shape)

    assert (REFUSAL in refusals) is EXPECTED[(panel, shape)], (panel, shape, refusals)
    if shape != "empty":
        # Nothing else about the step refused it either.
        assert [r for r in refusals if r != REFUSAL] == [], (panel, shape, refusals)
