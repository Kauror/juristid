"""`get_matter_positions` and `get_matter_draft_changes`: the Teema's «AI» tab for ChatGPT and
«Küsi» (docs/adr/0243 and 0260, amendments 27.12.2026). What «Piiratud» hides is held by
tests/test_mcp_restricted_hidden.py; here is what the application's own tests need besides."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from typing import Any

import pytest
from django.utils import timezone

from app.ai_helpers import outcomes, switches
from app.ai_helpers.enums import Helper, ProposalStatus
from app.ai_helpers.models import FindingDecision
from app.core.authorization import without_restricted
from app.core.enums import Visibility
from app.matters.models import Matter
from app.mcp_server import instructions, readers, server
from app.register_watch.models import WatchFinding, WatchSource
from app.riigikogu import analysis
from app.riigikogu.enums import AnalysisStatus, AnalysisType
from app.riigikogu.models import Analysis
from tests import factories
from tests.test_ai_helper_koda_said import _sent
from tests.test_ai_helper_positions import _follow, bill  # noqa: F401

pytestmark = pytest.mark.django_db
POSITIONS, CHANGES = "get_matter_positions", "get_matter_draft_changes"
SPECS = {spec.name: spec for spec in server.tool_specs()}
WORDS = "Liit toetab aruandluskohustuse kaotamist väikeettevõtjatele."


@pytest.fixture(autouse=True)
def _origin(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"


def _ask(user: Any, name: str, **arguments: Any) -> dict[str, Any]:
    spec = SPECS[name]
    validated = spec.arguments.model_validate(arguments).model_dump_one_level()
    answer = spec.project(dict(server.read_labelled(spec, readers, user, validated)))
    found: dict[str, Any] = json.loads(json.dumps(answer, default=str))
    return found


def _on(helper: str, *, enabled: bool = True) -> None:
    switches.update(helper, enabled=enabled, matters=[], owners=[], batch_size=5, actor=None)


def analysed(
    of: Any, kind: str, result: dict[str, Any], *, read: tuple[str, ...] = ("a",), **more: Any
) -> Analysis:
    return Analysis.objects.create(
        bill=of,
        analysis_type=kind,
        source_key=uuid.uuid4().hex,
        schema_version=analysis.SCHEMA_VERSION,
        prompt_version=analysis.PROMPT_VERSION,
        status=AnalysisStatus.DONE,
        sources=[{"document": one, "hash": "x"} for one in read],
        result=result,
        **more,
    )


def position(organisation: str, quote: str = WORDS, relation: str = "SAME") -> dict[str, Any]:
    return {
        "organisation": organisation,
        "stance": f"{organisation} on nõus.",
        "quote": quote,
        "document": f"fail-{organisation}",
        "relation": relation,
    }


def _positions(of: Any, *said: dict[str, Any], **more: Any) -> Analysis:
    issues = [{"issue": "Aruandluskohustus", "provision": "§ 3", "positions": list(said)}]
    return analysed(of, AnalysisType.POSITIONS, {"issues": issues}, **more)


def change(provision: str, **more: Any) -> dict[str, Any]:
    return {
        "provision": provision,
        "kind": "changed",
        "before": "Aruanne esitatakse 30 päeva jooksul.",
        "after": "Aruanne esitatakse 10 päeva jooksul.",
        "explanation": "Tähtaeg lüheneb.",
        **more,
    }


def _changes(of: Any, *rows: dict[str, Any], **result: Any) -> Analysis:
    said = {"reliable": True, "from_label": "I lugemine", "to_label": "II lugemine", **result}
    return analysed(of, AnalysisType.VERSION_CHANGES, {**said, "changes": list(rows)})


def _decide(matter: Any, said: dict[str, Any], status: str) -> None:
    FindingDecision.objects.create(
        helper=Helper.POSITIONS,
        matter=matter,
        fingerprint=outcomes.fingerprint(said["document"], said["quote"]),
        status=status,
        decided_by=factories.UserFactory(),
        decided_at=timezone.now(),
    )


def test_an_organisations_words_and_the_ais_reading_are_apart(specialist, bill):  # noqa: F811
    _on(Helper.POSITIONS)
    matter = _follow(bill)
    first, second, third = position("Liit"), position("Ühing", "Ühing on vastu."), position("Selts")
    second["relation"] = "DIFFERENT"
    _positions(bill, first, second, third)
    _decide(matter, first, ProposalStatus.ACCEPTED)
    _decide(matter, third, ProposalStatus.DISMISSED)
    found = _ask(specialist, POSITIONS, matter=str(matter.pk))
    assert found["status"] == "found" and found["totals"] == {"confirmed": 1, "ai_unconfirmed": 1}
    assert [(p["organisation"], p["basis"]) for p in found["positions"]] == [
        ("Liit", "confirmed"),
        ("Ühing", "ai"),  # the one set aside is not here
    ]
    row = found["positions"][1]
    assert row["organisation_words"] == "Ühing on vastu."
    assert row["ai_reading"] == {
        "issue": "Aruandluskohustus",
        "provision": "§ 3",
        "stance": "Ühing on nõus.",
        "argument": None,
        "beside_koda": "different from koda's",
    }
    assert found["bills"][0]["bill"] == "892 SE" and found["url"].endswith(f"{matter.pk}/ai/")


def test_the_changes_say_what_is_the_drafts_and_what_the_ais(specialist, bill):  # noqa: F811
    _on(Helper.BILL_CHANGES)
    matter = _follow(bill)
    _changes(bill, change("§ 2."), change("§ 3.", kind="added", before="", uncertain=True))
    found = _ask(specialist, CHANGES, matter=str(matter.pk))
    assert found["drafts"][0]["versions"] == {"older": "I lugemine", "newer": "II lugemine"}
    first, second = found["changes"]
    assert first["change"] == "changed" and first["before"].endswith("30 päeva jooksul.")
    assert first["ai_explanation"] == "Tähtaeg lüheneb." and first["uncertain"] is False
    assert (second["change"], second["before"], second["uncertain"]) == ("added", None, True)


def test_a_ministrys_draft_is_there_too(specialist):
    from tests.test_ai_helper_register_drafts import _target

    _on(Helper.BILL_CHANGES)
    matter = factories.MatterFactory()
    target = _target(matter)
    WatchFinding.objects.create(
        target=target,
        matter=matter,
        external_id="77",
        title="Riigilõivuseaduse eelnõu",
        occurred_on=dt.date(2026, 11, 1),
    )
    made = _changes(
        None, change("§ 1."), register=str(WatchSource.ADR_JDM), title="Riigilõivuseaduse eelnõu"
    )
    Analysis.objects.filter(pk=made.pk).update(
        sources=[{"document": f"{WatchSource.ADR_JDM}:77#eelnou.docx", "hash": "x"}]
    )
    found = _ask(specialist, CHANGES, matter=str(matter.pk))
    assert [c["draft"] for c in found["changes"]] == ["Riigilõivuseaduse eelnõu"]
    assert found["drafts"][0]["from"] == WatchSource.ADR_JDM.label


@pytest.mark.parametrize(
    ("name", "helper"), [(POSITIONS, Helper.POSITIONS), (CHANGES, Helper.BILL_CHANGES)]
)
def test_off_and_not_compared_are_never_nothing(specialist, bill, name, helper):  # noqa: F811
    matter = _follow(bill)
    off = _ask(specialist, name, matter=str(matter.pk))
    assert off["status"] == "not_available" and "never say" in off["note"]
    _on(helper)
    found = _ask(specialist, name, matter=str(matter.pk))
    assert found["status"] == "nothing_compared" and "does not mean" in found["note"]
    assert found["total"] == 0
    with pytest.raises(readers.NotFound):
        _ask(specialist, name, matter="2026_99999")
    with pytest.raises(readers.NotFound):
        getattr(readers, name.removeprefix("get_"))(
            factories.UserFactory(is_active=False), str(matter.pk)
        )


@pytest.mark.parametrize("set_aside", [True, False])
def test_compared_with_nothing_to_show_is_not_never_compared(
    specialist,
    bill,  # noqa: F811
    set_aside,
):
    _on(Helper.POSITIONS)
    matter = _follow(bill)
    said = position("Liit")
    _positions(bill, *([said] if set_aside else []))
    if set_aside:
        _decide(matter, said, ProposalStatus.DISMISSED)
    found = _ask(specialist, POSITIONS, matter=str(matter.pk))
    assert found["status"] == "compared_nothing_to_show" and found["positions"] == []
    assert "have been read" in found["note"] and found["bills"][0]["compared_on"]
    assert "Liit" not in json.dumps(found, ensure_ascii=False)


@pytest.mark.parametrize("empty", [True, False])
def test_a_comparison_with_a_closed_opinion_reads_as_never_made(
    specialist,
    bill,  # noqa: F811
    empty,
):
    _on(Helper.POSITIONS)
    matter = _follow(bill)
    with without_restricted():
        never = _ask(specialist, POSITIONS, matter=str(matter.pk))
    closed = _sent()
    said = [] if empty else [position("Liit")]
    _positions(bill, *said, read=("a", f"arvamus-{closed.pk}"))
    with without_restricted():  # while it is open
        assert _ask(specialist, POSITIONS, matter=str(matter.pk))["status"] != never["status"]
    Matter.objects.filter(pk=closed.matter_id).update(visibility=Visibility.RESTRICTED)
    with without_restricted():
        assert _ask(specialist, POSITIONS, matter=str(matter.pk)) == never


def test_a_helper_limited_to_other_teemad_shows_what_the_tab_shows(specialist, bill):  # noqa: F811
    from app.ai_helpers import teema

    matter, other = _follow(bill), factories.MatterFactory()
    _positions(bill, position("Liit"))
    _changes(bill, change("§ 2."))
    for helper in (Helper.POSITIONS, Helper.BILL_CHANGES):
        switches.update(helper, enabled=True, matters=[other], owners=[], batch_size=5, actor=None)
    tab = {panel["key"]: panel for panel in teema.panels(specialist, matter)}
    assert "Liit" in str(tab[Helper.POSITIONS]) and tab[Helper.BILL_CHANGES]["bills"][0]["analysis"]
    assert _ask(specialist, POSITIONS, matter=str(matter.pk))["total"] == 1
    assert _ask(specialist, CHANGES, matter=str(matter.pk))["total"] == 1


def test_nothing_simulated_is_read_in_production(specialist, bill, settings):  # noqa: F811
    _on(Helper.POSITIONS)
    _on(Helper.BILL_CHANGES)
    matter = _follow(bill)
    _positions(bill, position("Liit"), mocked=True)
    Analysis.objects.filter(pk=_changes(bill, change("§ 2.")).pk).update(mocked=True)
    settings.APPLICATION_ENVIRONMENT = "production"
    for name in (POSITIONS, CHANGES):
        assert _ask(specialist, name, matter=str(matter.pk))["total"] == 0


def test_both_connections_are_told_when_to_use_them():
    for text in (instructions.INSTRUCTIONS, instructions.ANONYMOUS_INSTRUCTIONS):
        assert POSITIONS in text and CHANGES in text


def test_a_hidden_teema_is_not_read(specialist, bill):  # noqa: F811
    _on(Helper.POSITIONS)
    matter = _follow(bill, visibility=Visibility.RESTRICTED)
    with without_restricted(), pytest.raises(readers.RestrictedRecord):
        readers.matter_positions(specialist, str(matter.pk))
