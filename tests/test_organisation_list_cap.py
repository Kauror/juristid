"""Haldus → Organisatsioonid: a list cut at a hundred says so."""

from __future__ import annotations

import pytest
from django.urls import reverse

from app.organisations.models import Organisation
from tests import factories

pytestmark = pytest.mark.django_db

CUT = "Näidatud on esimesed 100. Täpsusta otsingut."


@pytest.mark.parametrize(("held", "says"), [(100, False), (101, True)])
def test_the_list_says_when_it_was_cut(client, department_head, held, says):
    Organisation.objects.all().delete()
    factories.OrganisationFactory.create_batch(held)
    client.force_login(department_head)
    response = client.get(reverse("reference_data:organisations"))
    assert len(response.context["rows"]) == 100
    assert (CUT in response.content.decode()) is says
