"""«Koja ettepanekute arvestamine» end to end, as a night runs it (docs/adr/0264).

One sendable Teema follows one Riigikogu bill and has one sent opinion. The helper runs as
the nightly command does (`runner.run(..., nightly=True)`, under the night's spending limit)
with ONE `MockModel` answering both the listing and the outcome questions: the opinion's
proposals go into the ledger, the ministry's table gives an official place, the bill as
initiated a comparison. The Teema's «AI» tab shows them under their opinion; Statistika counts
nothing until a writer marks a proposal (owner, 20.12.2026), then its list holds exactly the
marked proposals; a second night sends nothing; narrowed to
one Teema the Statistika block is gone. No request leaves: the Riigikogu reads and the
model are replaced.
"""

from __future__ import annotations

import datetime as dt
import re
import sys
import uuid
from typing import Any

import pytest
from django.urls import reverse

import app.ai_helpers
from app.ai_helpers import outcomes, runner, switches
from app.ai_helpers import teema as ai_teema
from app.ai_helpers.enums import EvidenceLevel, Helper, ProposalStage, ProposalStatus
from app.ai_helpers.models import KodaProposal, ProposalOutcome
from app.register_watch.models import TargetOrigin, WatchSource, WatchTarget
from app.riigikogu import analysis, bills, client, documents
from app.riigikogu.enums import TextStatus
from app.riigikogu.models import Bill
from app.submissions.models import Submission
from tests.test_ai_helper_koda_said import _sent

pytestmark = pytest.mark.django_db

TITLE = "Koja ettepanekute arvestamine"
YEAR_2026 = {"periood": "aasta", "aasta": "2026"}
SENT = dt.datetime(2026, 3, 2, 10, 0, tzinfo=dt.UTC)
INITIATED = dt.date(2026, 4, 1)
INIT_FILE = "11111111-1111-1111-1111-111111111111"
TABLE_FILE = "77777777-7777-7777-7777-777777777777"

OPINION = (
    "Eesti Kaubandus-Tööstuskoda teeb ettepaneku pikendada aruande esitamise tähtaega "
    "kolmekümne päevani, et ettevõtjad jõuaksid andmed koguda. Samuti palume kehtestada "
    "seaduse jõustumiseks kuuekuulise üleminekuaja, et ettevõtjad saaksid muudatusteks valmistuda."
)
FIRST = "Pikendada aruande esitamise tähtaega 30 päevani."
SECOND = "Kehtestada seaduse jõustumiseks kuuekuuline üleminekuaeg."
LISTED = (
    (
        FIRST,
        "§ 2",
        "teeb ettepaneku pikendada aruande esitamise tähtaega kolmekümne päevani",
    ),
    (SECOND, "§ 4", "palume kehtestada seaduse jõustumiseks kuuekuulise üleminekuaja"),
)
TABLE = (
    "Esitaja | Ettepanek | Seisukoht | Selgitus\n"
    "Eesti Kaubandus-Tööstuskoda | 1-4/26/1 | Pikendada aruande tähtaega. | Arvestatud | "
    "Tähtaega on eelnõus pikendatud 30 päevani.\n"
    "Eesti Tööandjate Keskliit | 1-4/26/2 | Muuta § 1. | Mittearvestatud | Säte jääb alles.\n"
)
INITIATION = (
    "Aruandluse seadus\n"
    "§ 1. Seadust kohaldatakse ettevõtjatele.\n"
    "§ 2. Aruande esitamise tähtaeg on 30 päeva.\n"
    "§ 4. Seadus jõustub kuus kuud pärast Riigi Teatajas avaldamist.\n"
)
MINISTRY_QUOTE = "Tähtaega on eelnõus pikendatud 30 päevani."
INITIATION_QUOTE = "Seadus jõustub kuus kuud pärast Riigi Teatajas avaldamist."


def _respond(prompt: str) -> dict[str, Any]:
    """One model for every question of the night, told apart by what it is shown."""
    if "<opinion id=" in prompt:
        return {"items": [{"text": t, "provision": p, "quote": q} for t, p, q in LISTED]}
    if TABLE_FILE in prompt:
        row = {"proposal": "1", "outcome": "REFLECTED", "quote": MINISTRY_QUOTE}
        return {"proposals": [{**row, "document": TABLE_FILE}]}
    if INIT_FILE in prompt:
        row = {"proposal": "2", "outcome": "REFLECTED", "quote": INITIATION_QUOTE}
        return {"proposals": [{**row, "document": INIT_FILE}]}
    return {"proposals": []}


def _file(name: str, title: str, file_uuid: str) -> dict[str, Any]:
    return {
        "readingCode": "INITIATION",
        "document": {"title": "VV algatatud eelnõu"},
        "file": {
            "uuid": file_uuid,
            "fileName": name,
            "fileTitle": title,
            "accessRestrictionType": "PUBLIC",
            "created": "2026-04-01",
        },
    }


DETAIL = {
    "texts": [
        _file("Seaduseelnõu.docx", "Eelnõu docx", INIT_FILE),
        _file("SK_Lisa_2.docx", "Seletuskirja lisa 2 (kooskõlastustabel) docx", TABLE_FILE),
    ]
}


@pytest.fixture(autouse=True)
def _document_ai_off(settings):
    settings.RIIGIKOGU_DOCUMENT_AI = False


@pytest.fixture
def riigikogu(monkeypatch):
    """The Riigikogu API replaced: the bill's detail and its two files."""
    files = {INIT_FILE: INITIATION, TABLE_FILE: TABLE}
    fetched: list[str] = []

    def read(bill_uuid: Any, budget: Any = None) -> tuple[Bill, dict[str, Any]]:
        return Bill.objects.get(uuid=bill_uuid), DETAIL

    def get_bytes(path: str, budget: Any = None, max_bytes: int = 0) -> bytes:
        if budget is not None:
            budget.take()
        fetched.append(path)
        return files[path.split("/")[3]].encode()

    monkeypatch.setattr(bills, "read", read)
    monkeypatch.setattr(client, "get_bytes", get_bytes)
    monkeypatch.setattr(
        documents,
        "read",
        lambda raw, name: documents.Text(TextStatus.READ, raw.decode(), documents.digest(raw)),
    )
    return fetched


@pytest.fixture
def model(monkeypatch) -> analysis.MockModel:
    """The nightly run with one `MockModel`: the helper's registered runner, given it."""
    mock = analysis.MockModel(_respond)
    runner._load()
    monkeypatch.setitem(
        runner.RUNNERS,
        Helper.OUTCOMES,
        lambda switch, limit, dry_run, _model=None: outcomes.run(switch, limit, dry_run, mock),
    )
    return mock


def _on(**scope: Any) -> None:
    switches.update(
        Helper.OUTCOMES,
        enabled=True,
        matters=scope.get("matters", []),
        owners=[],
        batch_size=20,
        actor=None,
    )


def _night() -> runner.Result:
    (result,) = runner.run(Helper.OUTCOMES, nightly=True)
    return result


def _world(specialist: Any) -> tuple[Any, Submission, Bill]:
    submission = _sent(OPINION, owner=specialist, is_open=True)
    Submission.objects.filter(pk=submission.pk).update(sent_at=SENT)
    submission.refresh_from_db()
    bill = Bill.objects.create(
        uuid=uuid.uuid4(),
        mark=1125,
        type_code="SE",
        title="Aruandluse seadus",
        initiated_on=INITIATED,
    )
    WatchTarget.objects.create(
        matter=submission.matter,
        source=WatchSource.RIIGIKOGU,
        identifier=str(bill.uuid),
        label="1125 SE",
        origin=TargetOrigin.TITLE,
    )
    return submission.matter, submission, bill


def _statistika(client: Any) -> str:
    response = client.get(reverse("reporting:dashboard"), YEAR_2026)
    assert response.status_code == 200
    return str(response.content.decode())


def _listed(client: Any, **params: str) -> list[str]:
    response = client.get(reverse("reporting:proposal_rows"), {**YEAR_2026, **params})
    assert response.status_code == 200
    return re.findall(r'#ai-outcomes">([^<]+)</a></td>', response.content.decode())


def test_a_night_from_the_opinion_to_statistika(client, specialist, riigikogu, model):
    matter, submission, bill = _world(specialist)
    _on()

    result = _night()

    # Three questions: the opinion's proposals, the ministry's table, the bill as initiated.
    assert (result.state, result.sent, result.failed) == (runner.DONE, 3, 0)
    assert len(model.prompts) == 3
    first, second = KodaProposal.objects.filter(submission=submission).order_by("position")
    assert (first.text, second.text) == (FIRST, SECOND)
    assert first.status == second.status == ProposalStatus.ACCEPTED and first.mocked

    ministry = ProposalOutcome.objects.get(proposal=first, stage=ProposalStage.MINISTRY)
    assert (ministry.official, ministry.evidence_level) == (True, EvidenceLevel.DIRECT)
    assert ministry.bill == bill and ministry.quote == MINISTRY_QUOTE
    submitted = ProposalOutcome.objects.get(proposal=second, stage=ProposalStage.SUBMITTED)
    assert (submitted.official, submitted.evidence_level) == (False, EvidenceLevel.ALIGNMENT)
    counted = outcomes.counted(ProposalOutcome.objects.all())
    assert list(counted) == [ministry]

    # The Teema's «AI» tab: the section, the proposals under their opinion, what waits.
    client.force_login(specialist)
    tab = client.get(reverse("matters:matter_ai", kwargs={"pk": matter.pk})).content.decode()
    section = tab.split('id="ai-outcomes"', 1)[1].split("</section>", 1)[0]
    head = section.index(f"#koja-arvamus-{submission.pk}-sisu")
    assert head < section.index(FIRST) < section.index(SECOND)
    assert MINISTRY_QUOTE in section and INITIATION_QUOTE in section
    assert "2 ettepanekut ootab otsust" in tab
    assert ai_teema.tab_badge(specialist, matter) == 2

    # Until a writer marks a proposal, Statistika lists what the model found as unconfirmed.
    page = _statistika(client)
    assert TITLE in page
    assert _listed(client, naita="tulemusega") == []
    assert sorted(_listed(client, naita="ai")) == sorted([FIRST, SECOND])
    assert _listed(client, naita="tulemuseta") == []

    # A writer chooses the ministry's answer as the source and marks the first «Jah».
    decide = reverse(
        "matters:matter_ai_decide_key", kwargs={"pk": matter.pk, "helper": "arvestamine"}
    )
    assert client.post(decide, {"leid": str(ministry.pk), "otsus": "vali"}).status_code == 302
    mark = reverse("matters:matter_ai_decide_key", kwargs={"pk": matter.pk, "helper": "ettepanek"})
    answer = client.post(
        mark, {"leid": str(first.pk), "otsus": "margi", "hinnang": "YES", "markus": ""}
    )
    assert answer.status_code == 302
    first.refresh_from_db()
    assert first.verdict == "YES" and first.chosen_outcome == ministry
    assert ai_teema.tab_badge(specialist, matter) == 1
    assert _listed(client, naita="tulemusega") == [FIRST]
    assert _listed(client, naita="ai") == [SECOND]

    # A second night: nothing new, nothing sent.
    again = _night()
    assert again.sent == 0 and len(model.prompts) == 3
    assert ProposalOutcome.objects.count() == 2

    # Narrowed to one Teema, the figures are no longer the department's: no block, no list.
    _on(matters=[matter])
    assert TITLE not in _statistika(client)
    assert client.get(reverse("reporting:proposal_rows"), YEAR_2026).status_code == 404


def test_the_loader_registers_both_helpers_tab_parts_and_panels(monkeypatch):
    """`runner._load()` alone registers what the tab and Haldus need of OUTCOMES and
    POSITIONS: their modules are imported afresh into empty registries here."""
    for registry in (ai_teema.SECTIONS, ai_teema.BADGES, ai_teema.DECIDERS):
        monkeypatch.setattr(ai_teema, _name(registry), {})
    monkeypatch.setattr(runner, "PANELS", {})
    monkeypatch.setattr(runner, "RUNNERS", dict(runner.RUNNERS))
    for name in ("outcomes_teema", "positions"):
        monkeypatch.delitem(sys.modules, f"app.ai_helpers.{name}", raising=False)
        monkeypatch.delattr(app.ai_helpers, name, raising=False)

    runner._load()

    for helper in (Helper.OUTCOMES, Helper.POSITIONS):
        assert helper in ai_teema.SECTIONS and helper in ai_teema.BADGES
        assert helper in runner.PANELS and helper in runner.RUNNERS
    assert ai_teema.DECIDERS["arvestamine"][0] == Helper.OUTCOMES
    assert ai_teema.DECIDERS["ettepanek"][0] == Helper.OUTCOMES
    assert ai_teema.DECIDERS["seisukohad"][0] == Helper.POSITIONS


def _name(registry: dict[str, Any]) -> str:
    return next(
        name for name in ("SECTIONS", "BADGES", "DECIDERS") if getattr(ai_teema, name) is registry
    )
