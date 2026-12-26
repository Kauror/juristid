"""A former colleague's kept name groups their Teemad, instead of «Määramata»."""

from __future__ import annotations

import pytest

from app.reporting import metric_catalogue as keys
from app.reporting.context import from_params
from app.reporting.selectors import responsibility
from app.reporting.services import compute
from tests import factories

pytestmark = pytest.mark.django_db

NAME = "Endine Ene"


def test_the_kept_name_comes_after_the_register_and_the_owner() -> None:
    assert responsibility.label_for("Mari Ajalooline", "Praegune Peeter", NAME) == "Mari Ajalooline"
    assert responsibility.label_for("", "Praegune Peeter", NAME) == "Praegune Peeter"
    assert responsibility.label_for(None, None, f" {NAME} ") == NAME
    assert responsibility.label_for(None, None, "") == responsibility.UNASSIGNED_LABEL


def test_a_former_colleagues_teemad_stand_under_their_name(department_head):
    factories.MatterFactory(owner=None, former_owner_name=NAME, reporting_year=2025)
    factories.MatterFactory(owner=None, former_owner_name="", reporting_year=2025)
    context = from_params(department_head, {"periood": "koik"})

    result = compute(keys.MATTERS_BY_RESPONSIBILITY, context)
    assert {s.label: s.value for s in result.segments} == {
        NAME: 1,
        responsibility.UNASSIGNED_LABEL: 1,
    }
    matrix = compute(keys.MATTERS_BY_YEAR_AND_RESPONSIBILITY, context).matrix
    assert matrix is not None
    assert matrix.columns == (NAME, responsibility.UNASSIGNED_LABEL)
    assert matrix.column_totals == (1, 1)
