"""QA-03 / F-12, R2-13, R17-01, R2-07: Monitooring says what it knows, and no more.

- A Riigikogu sitting the bill is only on the agenda of is «Tulemas» while its
  date is ahead and «oli … päevakorras (kas seda arutati, register ei
  kinnita)» after it — never «arutas» because the date passed. Findings stored
  before the change with the old «… arutas eelnõu» read the same way.
- A Government agenda nobody judged does not say «no relevant items».
- «Uued eelnõud» after a search that has not succeeded for 36 hours says it is
  stale, by the integration overview's own rule.
- «Loobu» on a Teema started from «Uued eelnõud» returns there.

Every record here is synthetic.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from app.register_watch.models import SweepRun, TopicCandidate, WatchFinding
from tests import factories
from tests.test_agenda_ai_retries import _agenda

pytestmark = pytest.mark.django_db

TODAY = timezone.localdate()


@pytest.mark.parametrize(
    ("stored", "body"),
    [
        ("Täiskogu istungi päevakorras", "täiskogu"),
        ("Juhtivkomisjoni istungi päevakorras", "juhtivkomisjoni"),
        ("Täiskogu arutas eelnõu", "täiskogu"),  # written before QA-03
        ("Juhtivkomisjon arutas eelnõu", "juhtivkomisjoni"),
    ],
)
def test_a_sitting_on_the_agenda_is_never_said_to_have_happened(stored, body):
    ahead = WatchFinding(title=stored, occurred_on=TODAY + dt.timedelta(days=7))
    passed = WatchFinding(title=stored, occurred_on=TODAY - dt.timedelta(days=1))

    assert ahead.shown_title == f"Tulemas: {body} istung, eelnõu on päevakorras"
    assert passed.shown_title.startswith(f"Eelnõu oli {body} istungi päevakorras")
    assert "register ei kinnita" in passed.shown_title
    for finding in (ahead, passed):
        assert "arutas" not in finding.shown_title


def test_a_confirmed_step_reads_as_stored():
    for title in ("Eelnõu algatati", "Juhtivkomisjon: Teha ettepanek", "Eelnõu tekst: Seletuskiri"):
        assert WatchFinding(title=title, occurred_on=TODAY).shown_title == title


def _head_client(client):
    head = factories.DepartmentHeadFactory()
    client.force_login(head)
    return client


def test_an_agenda_nobody_judged_is_not_called_irrelevant(client):
    _agenda()  # its items are unjudged: the model is off

    html = _head_client(client).get(reverse("register_watch:agendas")).content.decode()

    assert "Punkte ei ole hinnatud" in html
    assert "koja jaoks selgelt olulisi punkte ei leitud" not in html


@override_settings(REGISTER_SWEEP=True)
def test_an_old_search_says_it_is_stale(client):
    finished = timezone.now() - dt.timedelta(hours=42)
    SweepRun.objects.create(started_at=finished - dt.timedelta(minutes=16), finished_at=finished)

    html = _head_client(client).get(reverse("register_watch:candidates")).content.decode()

    assert "data-sweep-stale" in html
    assert "Aegunud" in html and "üle 36 tunni" in html


@override_settings(REGISTER_SWEEP=True)
def test_a_fresh_search_is_not_marked(client):
    finished = timezone.now() - dt.timedelta(hours=5)
    SweepRun.objects.create(started_at=finished - dt.timedelta(minutes=16), finished_at=finished)

    html = _head_client(client).get(reverse("register_watch:candidates")).content.decode()

    assert "data-sweep-stale" not in html


@override_settings(REGISTER_SWEEP=False)
def test_a_switched_off_search_is_said_as_off_not_stale(client):
    html = _head_client(client).get(reverse("register_watch:candidates")).content.decode()

    assert "Öine otsing on välja lülitatud" in html
    assert "data-sweep-stale" not in html


def test_giving_up_a_teema_from_a_proposal_returns_to_the_proposals(client):
    candidate = TopicCandidate.objects.create(
        title="Sünteetilise seaduse eelnõu", match_key="sünteetilise", strength="STRONG"
    )
    signed = _head_client(client)

    from_proposal = signed.get(reverse("matters:matter_create"), {"kandidaat": str(candidate.pk)})
    plain = signed.get(reverse("matters:matter_create"))

    drafts = reverse("register_watch:candidates")
    assert f'href="{drafts}">Tühista</a>' in from_proposal.content.decode()
    assert f'href="{reverse("matters:matter_list")}">Tühista</a>' in plain.content.decode()
