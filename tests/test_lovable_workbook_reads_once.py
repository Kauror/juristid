"""`Laadi Excel` on the Lovable pages asks for the whole list once, not once per page."""

from __future__ import annotations

import pytest

from app.core import views as core_views
from app.legacy_import import lovable_observability as obs
from app.legacy_import.lovable_observation_models import MappingStatus
from tests.lovable_observability_support import night_at, observation_run, observed
from tests.test_lovable_pages import (  # noqa: F401
    EXPORT,
    _observed_world,
    _two_nights,
    _url,
    _xlsx_text,
    clock,
    pilot,
    reader,
)

pytestmark = pytest.mark.django_db

SERVICE = {"oised": "nights", "ootel": "review_queue", "vaadeldud": "observed_changes"}


def _several_observed(pilot):  # noqa: F811
    _observed_world(pilot)
    run = observation_run(night_at(2))
    for number in (601, 602, 603):
        pilot.add(number)
        reference = f"2026_{number}"
        observed(
            run,
            reference,
            mapping=MappingStatus.PILOT_LINKED,
            matter=pilot.matter(reference),
            source_id=pilot.states[reference].source_id,
            in_pilot=True,
            fields=[("stage", "Ministeeriumis", "Valitsuses")],
        )


def _counted(monkeypatch, view):
    calls = []
    real = getattr(obs, SERVICE[view])

    def service(*args, **kwargs):
        answer = real(*args, **kwargs)
        calls.append(answer)
        return answer

    monkeypatch.setattr(obs, SERVICE[view], service)
    return calls


@pytest.mark.parametrize(
    ("view", "params", "build"),
    [
        ("oised", {}, _two_nights),
        ("oised", {"ulatus": "koik"}, _observed_world),
        ("ootel", {}, _two_nights),
        ("vaadeldud", {"ulatus": "koik"}, _several_observed),
    ],
)
def test_every_page_is_in_the_file_from_one_reading(
    client,
    pilot,  # noqa: F811
    reader,  # noqa: F811
    monkeypatch,
    view,
    params,
    build,
):
    build(pilot)
    monkeypatch.setattr(core_views, "_lovable_now", lambda: night_at(4))
    client.force_login(reader)
    whole = _xlsx_text(client.get(_url(view, name=EXPORT, **params)))

    monkeypatch.setattr(obs, "PAGE_SIZE", 1)
    monkeypatch.setitem(obs._page.__kwdefaults__, "size", 1)
    monkeypatch.setattr(obs, "NIGHTS_PAGE", 1)
    calls = _counted(monkeypatch, view)
    paged = _xlsx_text(client.get(_url(view, name=EXPORT, **params)))

    assert len(calls) == 1
    assert calls[0].total > 1  # several pages of one
    assert "2026_501" in whole or "2026_777" in whole
    assert paged.splitlines()[2:] == whole.splitlines()[2:]
    assert "lehekülge" not in paged


def test_a_list_over_the_limit_is_cut_and_says_how_long_it_is(
    client,
    pilot,  # noqa: F811
    reader,  # noqa: F811
    monkeypatch,
):
    pilot.add(501)
    for n in range(5):
        pilot.night(night_at(n))
    monkeypatch.setattr(core_views, "_lovable_now", lambda: night_at(6))
    monkeypatch.setattr(obs, "NIGHTS_PAGE", 2)
    monkeypatch.setattr(core_views, "LOVABLE_EXPORT_PAGES", 2)
    client.force_login(reader)
    text = _xlsx_text(client.get(_url("oised", name=EXPORT)))
    assert "Väljavõttes on esimesed 2 lehekülge 3-st; kitsenda filtrit" in text
