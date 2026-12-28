"""ChatGPT is answered as if nothing «Piiratud» existed (docs/adr/0282, owner 26.12.2026).

One comparison over every read tool, as `tests/test_read_side_existence_oracles.py` does for the
pages: each tool is called with many arguments in a world the workspace may read, the restricted
records are added, and the same calls must give the same answers. A restricted record that was
searched, counted, ranked or summed moves something; that is why the answers are compared whole
instead of being searched for a title.

Two hidden worlds: a «Piiratud» Teema with every kind of child, and a NORMAL Teema with every kind
of child «Piiratud». Each also gets the records that have no visibility of their own and only
belong to it: an archive letter, a draft candidate, a Riigikogu invitation, a page comment.

The calls run through the two real `call_tool`s, which are what ChatGPT reaches. A second test
holds that the comparison can fail: read the way the application reads («Küsi»), the same calls do
change.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import timedelta
from itertools import pairwise
from types import SimpleNamespace
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from app.ai_helpers import switches
from app.ai_helpers.enums import Helper, Outcome, ProposalStage, ProposalStatus, Verdict
from app.ai_helpers.models import KodaProposal, ProposalOutcome
from app.core.authorization import (
    restricted_is_left_out,
    scope_for_user,
    without_restricted,
)
from app.core.enums import Visibility
from app.documents.derivatives import EmailAttachmentLink
from app.documents.models import Document
from app.feedback.models import PageComment
from app.legacy_import.opinion_archive import (
    OpinionArchiveBatch,
    OpinionArchiveItem,
    OpinionSubmissionImport,
)
from app.legacy_import.opinion_binary import OpinionArchiveBinary, OpinionArchiveMatterLink
from app.legacy_import.opinion_enums import ArchiveLinkBasis, OpinionMatchClass
from app.legacy_import.opinion_search import (
    ArchiveFilters,
    _write_row,
    search_archive,
    visible_archive,
)
from app.legacy_import.postipoiss_models import (
    PairingTier,
    PostipoissLetter,
    PostipoissLetterFile,
    PostipoissPairing,
)
from app.matters.enums import EngagementKind, ExternalPositionProvenance
from app.matters.models import Matter, MatterEngagement, MatterExternalPosition
from app.matters.workspace import add_matter_external_position
from app.mcp_server import anonymous, readers, sensitivity, server
from app.mcp_server.query_data import catalogue
from app.register_watch.models import (
    CandidateStatus,
    TargetOrigin,
    TopicCandidate,
    WatchSource,
    WatchTarget,
)
from app.riigikogu.enums import AnalysisStatus, AnalysisType
from app.riigikogu.models import Analysis, Bill, Invitation, ParliamentDocument
from app.search.indexing import rebuild_all
from app.submissions.models import OpinionSubjects
from tests import factories
from tests.lovable_observability_support import control
from tests.test_mcp_sensitivity_labels import _InlineRuntime
from tests.test_proposal_results import AI_YES, _mixed, _of, _outcome
from tests.test_read_side_existence_oracles import (  # noqa: F401 - `world` is a fixture
    HIDDEN_ACTION,
    HIDDEN_ENGAGEMENT,
    HIDDEN_ORGANISATION,
    HIDDEN_PHRASE,
    HIDDEN_REFERENCE_NUMBER,
    HIDDEN_TITLE,
    SHARED_WORD,
    add_restricted_children,
    add_restricted_matter,
    world,
)
from tests.test_statistika_proposal_outcomes import _on

pytestmark = pytest.mark.django_db

#: On the records that have no visibility of their own.
HIDDEN_LOOSE = "SALAJANE-LISA-5518"
MARKS = (HIDDEN_TITLE, HIDDEN_PHRASE, HIDDEN_ACTION, HIDDEN_ENGAGEMENT, HIDDEN_LOOSE, "salajane")

HIDDEN_WORLDS = {
    "restricted-matter": add_restricted_matter,
    "restricted-children": add_restricted_children,
}


@pytest.fixture(autouse=True)
def open_connection(settings):
    settings.JURISTID_PUBLIC_ORIGIN = "https://juristid.example.test"
    # Production's testing-phase switch: the department-level reads are open, so they are swept.
    settings.MCP_OPEN_READ = True
    settings.MCP_ANON_ENABLED = True


# -- the calls -----------------------------------------------------------------------------------


def _call(call_tool: Any, name: str, arguments: dict[str, Any]) -> Any:
    """The tool's result through the real coroutine (see `test_mcp_sensitivity_labels._call`)."""
    spec = next(spec for spec in server.tool_specs() if spec.name == name)
    coroutine = call_tool(spec, _InlineRuntime(), None, arguments)
    try:
        coroutine.send(None)
    except StopIteration as finished:
        return finished.value
    coroutine.close()
    raise AssertionError(f"{name}: call_tool suspended")


@pytest.fixture
def ask(world, monkeypatch):  # noqa: F811
    """``ask(name, arguments, connection)``: the wire answer, or ``{"error": text}``."""
    reader = world["reader"]
    monkeypatch.setattr(server, "verified_access", lambda request: SimpleNamespace(user_id="t"))
    monkeypatch.setattr(server, "budget_key", lambda access: "t")
    monkeypatch.setattr(
        server, "verification_module", lambda: SimpleNamespace(reader_for=lambda access: reader)
    )
    unlimited = SimpleNamespace(admit=lambda key: None)
    monkeypatch.setattr(anonymous, "_current_budgets", SimpleNamespace(overall=unlimited))
    monkeypatch.setattr(anonymous, "reading_account", lambda: reader)
    doors = {"signed-in": server.call_tool, "anonymous": anonymous.call_tool}

    def run(name: str, arguments: dict[str, Any], connection: str = "signed-in") -> Any:
        result = _call(doors[connection], name, arguments)
        if result.is_error:
            return {"error": result.content[0].text}
        return result.structured_content

    return run


def calls(world: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:  # noqa: F811
    """Every read tool, with the arguments that reach its different queries."""
    first, host = str(world["first"].pk), str(world["host"].pk)
    out: list[tuple[str, dict[str, Any]]] = []
    for query in (SHARED_WORD, HIDDEN_TITLE, HIDDEN_PHRASE, HIDDEN_LOOSE, HIDDEN_ORGANISATION):
        out += [
            ("search", {"query": query}),
            ("search_records", {"query": query}),
            ("search_everything", {"query": query}),
            ("search_everything", {"query": query, "sort": "date"}),
        ]
    out.append(("search", {"query": f"2099_{HIDDEN_REFERENCE_NUMBER}"}))
    out.append(("search_records", {"query": SHARED_WORD, "page": 2}))
    for matter in (first, host):
        out += [
            ("fetch", {"id": f"matter:{matter}"}),
            ("get_matter", {"matter": matter}),
            ("get_matter_activity", {"matter": matter}),
            ("get_matter_activity", {"matter": matter, "kind": "entries"}),
            ("get_matter_activity", {"matter": matter, "kind": "events"}),
            ("get_matter_documents", {"matter": matter}),
            ("search_records", {"query": SHARED_WORD, "matter": matter}),
        ]
        out.append(("get_koda_proposals", {"matter": matter}))
        out.append(("get_matter_positions", {"matter": matter}))
        out.append(("get_matter_draft_changes", {"matter": matter}))
    out += [("get_koda_proposals", {}), ("get_koda_proposals", {"words": SHARED_WORD})]
    out += [("get_koda_proposals", {"basis": basis}) for basis in ("confirmed", "ai", "unknown")]
    out += [("list_matters", {}), ("list_matters", {"record_mode": "ALL"})]
    out += [("list_matters", {"next_action_kind": k}) for k in ("DO", "WAIT", "MONITOR", "NONE")]
    out += [
        ("list_matters", {"responsible": "Peeter Paas"}),
        ("list_matters", {"organisation": HIDDEN_ORGANISATION}),
        ("get_upcoming_commencements", {}),
        ("get_upcoming_deadlines", {}),
        ("get_upcoming_deadlines", {"include_overdue": True, "responsible": "Peeter Paas"}),
        ("get_recent_activity", {"scope": "department", "days": 30}),
        ("get_recent_activity", {"scope": "department", "days": 30, "actor": "Peeter Paas"}),
        ("get_recent_activity", {}),
        ("list_draft_candidates", {"status": "waiting"}),
        ("list_draft_candidates", {"status": "all"}),
        ("list_draft_candidates", {"status": "added"}),
        ("get_opinion_statistics", {"period": "12m", "with_opinions": True}),
        ("get_opinion_statistics", {"year": timezone.localdate().year}),
        ("get_department", {"section": "team"}),
        ("get_department", {"section": "done", "period": "30d"}),
        ("list_feedback", {"status": "all"}),
        ("get_metric", {}),
        ("query_data", {}),
        ("get_lovable_sync_status", {}),
        ("get_lovable_sync_history", {}),
        ("get_lovable_observed_changes", {}),
        ("get_lovable_sync_readiness", {}),
        ("get_data_freshness", {}),
    ]
    for entity in catalogue().values():
        out.append(("query_data", {"entity": entity.name}))
        out += [
            ("query_data", {"entity": entity.name, "group_by": [field.name]})
            for field in entity.fields
            if field.groupable
        ]
    return out


#: Tools of `tool_specs()` this file calls by an id of a hidden record instead of comparing.
BY_ID = {"get_draft_candidate", "get_feedback", "get_lovable_sync_matter_changes"}


def _key(name: str, arguments: dict[str, Any]) -> str:
    return f"{name} {json.dumps(arguments, ensure_ascii=False, sort_keys=True)}"


def _metric_calls(ask: Any) -> list[tuple[str, dict[str, Any]]]:
    listed = ask("get_metric", {})
    keys = [row["metric"] for row in listed["metrics"]]
    assert len(keys) > 10
    return [("get_metric", {"metric": key}) for key in keys]


# -- the hidden records that have no visibility of their own ---------------------------------------


def _index(binary: Any, title: str) -> None:
    """The letter's search row, with its text: tying a letter to something writes it anew."""
    _write_row(binary, {"title": title, "body_text": f"{title} {SHARED_WORD}", "source_year": 2099})


def _letter(title: str, *, matter: Any = None, sha: str | None = None) -> Any:
    digest = sha or hashlib.sha256(title.encode()).hexdigest()
    binary = OpinionArchiveBinary.objects.create(
        sha256=digest,
        size_bytes=1,
        mime_type="application/pdf",
        storage_key=f"synthetic/{digest}",
        source_archive_sha256="b" * 64,
        materialized_at=timezone.now(),
    )
    if matter is not None:
        OpinionArchiveMatterLink.objects.create(
            binary=binary,
            matter=matter,
            basis=ArchiveLinkBasis.values[0],
            linked_at=timezone.now(),
        )
    _index(binary, title)
    return binary


def _catalogue() -> None:
    """Two files of the archive's inventory, whose totals count files and name no Teema."""
    batch = OpinionArchiveBatch.objects.create(
        archive_file_name="sünteetiline.zip",
        archive_sha256="e" * 64,
        importer_version="synthetic/1",
        started_at=timezone.now(),
    )
    for digit in "cd":
        OpinionArchiveItem.objects.create(
            batch=batch,
            archive_sha256=batch.archive_sha256,
            archive_relative_path=f"Arvamused/{digit}.pdf",
            original_filename=f"{digit}.pdf",
            sha256=digit * 64,
        )


def _imported_letter(title: str, submission: Any) -> Any:
    """A letter tied to an opinion by the archive import alone.

    The other occurrence has no stored bytes: a NULL among the ids that are left out.
    """
    binary = _letter(title, sha="c" * 64)
    OpinionArchiveItem.objects.filter(sha256=binary.sha256).update(binary=binary)
    for item in OpinionArchiveItem.objects.all():
        OpinionSubmissionImport.objects.create(
            item=item,
            submission=submission,
            batch=item.batch,
            match_class=OpinionMatchClass.EXACT_BINARY_MATTER,
        )
    _index(binary, title)
    return binary


def _paired_letter(title: str, **tie: Any) -> Any:
    """A letter tied to a Teema or an opinion by its Postipoiss pairing alone."""
    binary = _letter(title)
    letter = PostipoissLetter.objects.create(
        kirja_id=title, year=2021, title=title, package_sha256="0" * 64
    )
    PostipoissLetterFile.objects.create(letter=letter, binary=binary, filename="kiri.pdf")
    PostipoissPairing.objects.create(letter=letter, tier=PairingTier.values[0], **tie)
    _index(binary, title)
    return binary


def _reply_to_a_restricted_round(world: dict[str, Any], matter: Any) -> Any:  # noqa: F811
    """A reply and its file marked NORMAL themselves, in a «Piiratud» round (ADR 0162)."""
    round_ = MatterEngagement.objects.create(
        matter=matter,
        kind=EngagementKind.EMAIL_CAMPAIGN,
        title=HIDDEN_ENGAGEMENT,
        created_by=world["owner"],
        lifecycle_tracked=True,
        visibility_override=Visibility.RESTRICTED,
    )
    reply = add_matter_external_position(
        matter=matter,
        author=world["owner"],
        organisation=None,
        provenance=ExternalPositionProvenance.RECEIVED.value,
        source_label="Liikmete vastused",
        summary=f"{HIDDEN_LOOSE} {SHARED_WORD}",
        stated_on=timezone.localdate(),
        engagement=round_,
        uploads=[
            SimpleUploadedFile(
                f"{HIDDEN_LOOSE}.pdf", b"%PDF-1.4 vastus", content_type="application/pdf"
            )
        ],
    ).record
    MatterExternalPosition.objects.filter(pk=reply.pk).update(visibility_override="NORMAL")
    Document.objects.filter(links__external_position=reply).update(visibility_override="NORMAL")
    return reply


def _attachments_of_a_restricted_message(world: dict[str, Any], matter: Any) -> list[Any]:  # noqa: F811
    """A letter in a message in a «Piiratud» message, both marked NORMAL themselves (ADR 0282)."""
    files = [
        factories.DocumentVersionFactory(
            document=factories.DocumentFactory(
                matter=matter,
                title=f"{HIDDEN_LOOSE} {SHARED_WORD} {name}",
                visibility_override=override,
            ),
            sha256=hashlib.sha256(name.encode()).hexdigest(),
            original_filename=f"{HIDDEN_LOOSE}-{name}",
        )
        for name, override in (
            ("kiri.eml", Visibility.RESTRICTED),
            ("edasi.eml", Visibility.NORMAL),
            ("lisa.pdf", Visibility.NORMAL),
        )
    ]
    for file in files:
        Document.objects.filter(pk=file.document_id).update(current_version=file)
    for message, attachment in pairwise(files):
        EmailAttachmentLink.objects.create(
            parent_version=message,
            attachment_version=attachment,
            ordinal=1,
            declared_filename=attachment.original_filename,
        )
    return [Document.objects.get(pk=file.document_id) for file in files]


def _invitation(title: str, **ties: Any) -> Any:
    now = timezone.now()
    document = ParliamentDocument.objects.create(
        uuid=uuid.uuid4(),
        title=title,
        first_seen_at=now,
        last_seen_at=now,
        registered_on=timezone.localdate(),
    )
    return Invitation.objects.create(document=document, committee="Majanduskomisjon", **ties)


def _comment(number: int, author: Any, matter: Any, text: str) -> Any:
    return PageComment.objects.create(
        number=number,
        author=author,
        page_type="matters:matter_detail",
        page_family="teema",
        path="/teemad/x/",
        page_title=text,
        selected_text=text,
        matter=matter,
        body=text,
    )


def _open_records(world: dict[str, Any]) -> None:  # noqa: F811
    """One of each loose kind the workspace may read, so its tools have something to answer."""
    first = world["first"]
    control()
    _catalogue()
    _letter(f"Avalik kiri {SHARED_WORD}", matter=first)
    _letter(f"Sidumata kiri {SHARED_WORD}")
    TopicCandidate.objects.create(title=f"Avalik eelnõu {SHARED_WORD}", match_key="avalik")
    TopicCandidate.objects.create(
        title=f"Lisatud eelnõu {SHARED_WORD}",
        match_key="lisatud",
        status=CandidateStatus.ADDED,
        matter=first,
    )
    _invitation(f"Avalik kutse {SHARED_WORD}")
    _comment(1, world["owner"], first, f"Avalik märkus {SHARED_WORD}")
    _comment(2, world["owner"], None, "Märkus lehel, mis pole teema")
    _on()
    now = timezone.now()
    _mixed(Verdict.YES, AI_YES, "", "", on=first, sent=now)
    _mixed("", on=world["host"], sent=now)
    # A bill both Teemad follow, whose positions nobody has compared with what they may read.
    bill = Bill.objects.create(
        uuid=uuid.uuid4(), mark=901, type_code="SE", membership=15, title="Avalik eelnõu"
    )
    for matter in (first, world["host"]):
        WatchTarget.objects.create(
            matter=matter,
            source=WatchSource.RIIGIKOGU,
            identifier=str(bill.uuid),
            label="901 SE",
            origin=TargetOrigin.TITLE,
        )
    for helper in (Helper.POSITIONS, Helper.BILL_CHANGES):
        switches.update(helper, enabled=True, matters=[], owners=[], batch_size=5, actor=None)


def _hidden_comparison(hidden: dict[str, Any]) -> None:
    """Others' positions on the open bill, compared with the hidden opinion of koda's."""
    said = {
        "organisation": HIDDEN_LOOSE,
        "stance": HIDDEN_LOOSE,
        "quote": HIDDEN_LOOSE,
        "document": "avalik-fail",
        "relation": "SAME",
    }
    Analysis.objects.create(
        bill=Bill.objects.get(mark=901),
        analysis_type=AnalysisType.POSITIONS,
        source_key="hidden",
        schema_version="1",
        prompt_version="1",
        status=AnalysisStatus.DONE,
        sources=[{"document": f"arvamus-{hidden['submission'].pk}", "hash": "x"}],
        result={"issues": [{"issue": HIDDEN_LOOSE, "positions": [said]}]},
    )


def _hidden_proposals(hidden: dict[str, Any]) -> None:
    """A proposal of the hidden opinion; one merged into a proposal ChatGPT reads; and, on two more
    it reads, a place whose source is the hidden document."""
    submission = hidden["submission"]
    own, merged = (
        KodaProposal.objects.create(
            submission=submission,
            matter=submission.matter,
            position=place,
            text=f"{HIDDEN_LOOSE} {SHARED_WORD} {place}",
            quote=HIDDEN_LOOSE,
        )
        for place in (91, 92)
    )
    for proposal in (own, merged):
        _outcome(proposal, official=False)
    seen = KodaProposal.objects.exclude(submission=submission)
    answered, read, unread, target = _of(seen.get(position=4).submission)
    KodaProposal.objects.filter(pk=merged.pk).update(
        status=ProposalStatus.DISMISSED, merged_into=target
    )
    document = hidden["version"].document
    for proposal in (answered, read, unread):
        place = _outcome(
            proposal, Outcome.NOT_REFLECTED, official=False, stage=ProposalStage.ADOPTED
        )
        ProposalOutcome.objects.filter(pk=place.pk).update(
            quote=HIDDEN_LOOSE,
            explanation=HIDDEN_LOOSE,
            source_title=HIDDEN_LOOSE,
            source_document=str(document.pk),
            source_url=f"/dokumendid/{document.pk}/",
        )


def _hidden_records(world: dict[str, Any], which: str, hidden: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    """The loose records that belong to what is hidden in this world."""
    from app.intelligence.models import MatterImportantDate

    matter = hidden["matter"]
    title = f"{HIDDEN_LOOSE} {SHARED_WORD}"
    made: dict[str, Any] = {
        # The very bytes of a restricted document, as an archive letter nobody linked.
        "same bytes": _letter(f"{title} baidid", sha=hidden["version"].sha256),
        "imported letter": _imported_letter(f"{title} import", hidden["submission"]),
        "paired letter": _paired_letter(f"{title} paar", submission=hidden["submission"]),
        "reply": _reply_to_a_restricted_round(world, matter),
        "attachments": _attachments_of_a_restricted_message(world, matter),
        "same bytes as an attachment": _letter(
            f"{title} manus", sha=hashlib.sha256(b"lisa.pdf").hexdigest()
        ),
        "comment": _comment(90, world["owner"], matter, title),
        "dated invitation": _invitation(
            f"{title} tähtaeg",
            important_date=MatterImportantDate.objects.get(matter=matter, title=HIDDEN_PHRASE),
        ),
    }
    if which == "restricted-matter":
        made["letter"] = _letter(title, matter=matter)
        made["letter paired with the Teema"] = _paired_letter(f"{title} teema", matter=matter)
        made["candidate"] = TopicCandidate.objects.create(
            title=title, match_key="s1", status=CandidateStatus.ADDED, matter=matter
        )
        made["related candidate"] = TopicCandidate.objects.create(
            title=f"{title} seotud", match_key="s2", reason=HIDDEN_TITLE, related_matter=matter
        )
        made["invitation"] = _invitation(f"{title} kutse", candidate=made["candidate"])
    return made


# -- the comparison --------------------------------------------------------------------------------


def test_every_read_tool_is_called(world):  # noqa: F811
    """A tool added later is compared here, or named with the reason it is not."""
    called = {name for name, _ in calls(world)}
    assert {spec.name for spec in server.tool_specs()} == called | BY_ID


@pytest.mark.parametrize("which", sorted(HIDDEN_WORLDS))
def test_no_answer_changes_when_restricted_records_appear(
    which,
    world,  # noqa: F811
    ask,
    capture_evidence,
    extract,
    monkeypatch,
):
    # One moment for both rounds: some answers count hours or carry the time they were made.
    moment = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: moment)
    _open_records(world)
    rebuild_all()
    asked = calls(world) + _metric_calls(ask)
    before = {_key(n, a): ask(n, a) for n, a in asked}
    assert before == {_key(n, a): ask(n, a) for n, a in asked}, "the control differs"
    refused = [key for key, answer in before.items() if "error" in answer]
    assert refused == [], "a refused call compares nothing"
    open_as_the_app = _as_the_application(world["reader"], asked)

    hidden = HIDDEN_WORLDS[which](world, capture_evidence, extract)
    loose = _hidden_records(world, which, hidden)
    _hidden_proposals(hidden)
    OpinionSubjects.objects.create(
        submission=hidden["submission"],
        version=hidden["submission"].final_version,
        words=f"{HIDDEN_LOOSE}\n{SHARED_WORD}",
    )
    _hidden_comparison(hidden)
    rebuild_all()

    after = {_key(n, a): ask(n, a) for n, a in asked}
    moved = [key for key in before if before[key] != after[key]]
    assert moved == []
    echoes = [
        key
        for key, answer in after.items()
        for mark in MARKS
        # The question itself comes back in the answer; only what was found counts.
        if mark.lower() in json.dumps(answer, ensure_ascii=False).lower()
        and mark.lower() not in key.lower()
    ]
    assert echoes == []

    # The comparison can fail: the application's own reads of the same questions do change.
    changed = {
        key.split(" ", 1)[0]
        for key, answer in _as_the_application(world["reader"], asked).items()
        if answer != open_as_the_app[key]
    }
    assert {
        "search",
        "search_records",
        "search_everything",
        "list_matters",
        "get_upcoming_deadlines",
        "get_upcoming_commencements",
        "get_recent_activity",
        "get_opinion_statistics",
        "get_koda_proposals",
        "get_matter_positions",
        "get_metric",
        "query_data",
        "list_feedback",
    } <= changed

    # Letter by letter: every tie hides its own, and the ordinary ones are still found.
    letters = {key: made for key, made in loose.items() if isinstance(made, OpinionArchiveBinary)}
    assert len(letters) == (6 if which == "restricted-matter" else 4)
    whole = set(visible_archive(world["reader"]).values_list("binary_id", flat=True))
    assert {letter.pk for letter in letters.values()} <= whole
    everything = search_archive(user=world["reader"], filters=ArchiveFilters(query=HIDDEN_LOOSE))
    assert {letter.pk for letter in letters.values()} <= set(
        everything.values_list("binary_id", flat=True)
    )
    with without_restricted():
        found = search_archive(user=world["reader"], filters=ArchiveFilters(query=SHARED_WORD))
        titles = set(found.values_list("title", flat=True))
        assert visible_archive(world["reader"]).count() == 2
    assert titles == {f"Avalik kiri {SHARED_WORD}", f"Sidumata kiri {SHARED_WORD}"}

    # By id: a record of the hidden world answers like one that never existed.
    nobody = str(uuid.uuid4())
    for prefix, record in (("sub", hidden["submission"]), ("doc", hidden["document"])):
        real = ask("fetch", {"id": sensitivity.ids.format_source_id(_prefix(prefix), record.pk)})
        random = ask("fetch", {"id": sensitivity.ids.format_source_id(_prefix(prefix), nobody)})
        assert real == random and "error" in real
    assert ask("get_feedback", {"comment": "TS-0090"}) == ask(
        "get_feedback", {"comment": "TS-0999"}
    )
    for key in ("candidate", "related candidate"):
        if key in loose:
            assert ask("get_draft_candidate", {"candidate": str(loose[key].pk)}) == ask(
                "get_draft_candidate", {"candidate": nobody}
            )


def _prefix(kind: str) -> str:
    return {"sub": sensitivity.ids.SUBMISSION, "doc": sensitivity.ids.DOCUMENT}[kind]


def _as_the_application(user: Any, asked: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """The same questions read the way «Küsi» and the statistics board read them."""
    specs = {spec.name: spec for spec in server.tool_specs()}
    out = {}
    for name, given in asked:
        spec = specs[name]
        arguments = spec.arguments.model_validate(given).model_dump(by_alias=False)
        try:
            answer = server.read_labelled(spec, readers, user, arguments)
        except readers.ReaderError as refusal:
            answer = {"error": str(refusal)}
        out[_key(name, given)] = server._jsonable(dict(answer))
    return out


# -- the Teema asked for by name -------------------------------------------------------------------


@pytest.fixture
def restricted(db):
    owner = factories.UserFactory(display_name="Mari Maasikas")
    return factories.MatterFactory(
        owner=owner,
        title=HIDDEN_TITLE,
        visibility=Visibility.RESTRICTED,
        reference_year=2099,
        reference_number=HIDDEN_REFERENCE_NUMBER,
    )


@pytest.mark.parametrize("connection", ["signed-in", "anonymous"])
def test_a_restricted_teema_asked_for_by_number_names_the_person_to_ask(
    ask, restricted, connection
):
    reference = f"2099_{HIDDEN_REFERENCE_NUMBER}"
    asked = [
        (name, {"matter": value})
        for name in ("get_matter", "get_matter_activity", "get_matter_documents")
        for value in (reference, str(restricted.pk), f"matter:{restricted.pk}")
    ]
    asked.append(("search_records", {"query": "eelnõu", "matter": reference}))
    asked.append(("fetch", {"id": f"matter:{restricted.pk}"}))
    asked.append(("get_lovable_sync_matter_changes", {"matter": reference}))
    answers = {_key(n, a): ask(n, a, connection) for n, a in asked}
    assert len({json.dumps(answer) for answer in answers.values()}) == 1, answers
    [text] = {answer["error"] for answer in answers.values()}
    assert "«Piiratud»" in text
    assert "Mari Maasikas" in text
    assert "https://juristid.example.test/" in text
    assert HIDDEN_TITLE not in text
    # Whole on the wire: the server cuts a longer message.
    assert text.endswith(".") and len(text) < server.MAX_ERROR_TEXT


def test_an_unknown_number_and_a_deleted_restricted_teema_are_not_found(ask, restricted):
    unknown = ask("get_matter", {"matter": "2099_1"})
    assert unknown == {"error": server.NOT_FOUND_TEXT}
    Matter.objects.filter(pk=restricted.pk).update(deleted_at=timezone.now())
    assert ask("get_matter", {"matter": str(restricted.pk)}) == unknown


def test_a_restricted_teema_nobody_is_responsible_for_names_the_department(ask, restricted):
    Matter.objects.filter(pk=restricted.pk).update(owner=None, former_owner_name="")
    text = ask("get_matter", {"matter": str(restricted.pk)})["error"]
    assert "legal department" in text


def test_a_normal_teema_hidden_for_another_reason_is_not_called_restricted(restricted, reader):
    normal = factories.MatterFactory()
    with without_restricted():
        readers._refuse_if_restricted(reader, {"pk": normal.pk})
        with pytest.raises(readers.RestrictedRecord):
            readers._refuse_if_restricted(reader, {"pk": restricted.pk})


def test_an_opinion_does_not_name_a_file_that_a_restricted_round_brought(ask, world):  # noqa: F811
    reply = _reply_to_a_restricted_round(world, world["host"])
    document = Document.objects.get(links__external_position=reply)
    opinion = SimpleNamespace(final_version=SimpleNamespace(document=document))
    assert readers._opinion_file(opinion)["id"].endswith(str(document.pk))
    with without_restricted():
        assert readers._opinion_file(opinion) is None


def test_an_attachment_follows_its_message(world, reader):  # noqa: F811
    message, forwarded, letter = _attachments_of_a_restricted_message(world, world["host"])
    ordinary = factories.DocumentVersionFactory(
        document=factories.DocumentFactory(matter=world["host"])
    )
    # The same letter also came with an ordinary message: the restricted one decides.
    EmailAttachmentLink.objects.create(
        parent_version=ordinary,
        attachment_version=letter.current_version,
        ordinal=1,
        declared_filename="lisa.pdf",
    )
    mine = [message.pk, forwarded.pk, letter.pk, ordinary.document_id]
    opinion = SimpleNamespace(final_version=SimpleNamespace(document=letter))

    def readable() -> set[Any]:
        return set(
            Document.objects.visible_to(reader).filter(pk__in=mine).values_list("pk", flat=True)
        )

    assert readable() == set(mine), "in the application «Piiratud» is a label"
    with without_restricted():
        assert readable() == {ordinary.document_id}
        assert readers._opinion_file(opinion) is None
    labels = sensitivity.of_sources(f"doc:{pk}" for pk in mine)
    assert [labels[f"doc:{pk}"] for pk in mine] == [
        *[sensitivity.RESTRICTED] * 3,
        sensitivity.NORMAL,
    ]

    # Live: once the message is ordinary, so is what came with it.
    Document.objects.filter(pk=message.pk).update(visibility_override="")
    with without_restricted():
        assert readable() == set(mine)


def test_somebody_who_reads_nothing_is_not_told_that_it_is_restricted(restricted, administrator):
    with without_restricted(), pytest.raises(readers.NotFound):
        readers.resolve_matter(administrator, str(restricted.pk))


# -- the switch ------------------------------------------------------------------------------------


def test_the_owner_of_a_restricted_teema_does_not_get_it_back(restricted):
    with without_restricted():
        assert not Matter.objects.visible_to(restricted.owner).filter(pk=restricted.pk).exists()
    assert Matter.objects.visible_to(restricted.owner).filter(pk=restricted.pk).exists()


def test_the_switch_ends_with_its_block_and_never_widens(administrator, reader):
    assert not restricted_is_left_out()
    with pytest.raises(RuntimeError, match="stop"), without_restricted():
        assert restricted_is_left_out()
        assert not scope_for_user(administrator).is_authenticated
        assert not scope_for_user(None).is_authenticated
        assert scope_for_user(reader).is_authenticated
        assert not scope_for_user(reader).sees_all_restricted
        raise RuntimeError("stop")
    assert not restricted_is_left_out()
    assert scope_for_user(reader).sees_all_restricted


def test_a_break_glass_grant_reads_the_normal_part_only(administrator, restricted, department_head):
    from app.accounts.services import grant_break_glass

    grant_break_glass(
        user=administrator,
        granted_by=department_head,
        reason="Sünteetiline kontroll",
        duration=timedelta(hours=1),
    )
    assert Matter.objects.visible_to(administrator).filter(pk=restricted.pk).exists()
    with without_restricted():
        assert not Matter.objects.visible_to(administrator).filter(pk=restricted.pk).exists()


def test_an_answer_that_names_a_restricted_record_after_all_is_refused(restricted):
    answer = {"id": f"matter:{restricted.pk}", "title": HIDDEN_TITLE}
    with without_restricted(), pytest.raises(sensitivity.RestrictedInAnswer) as refused:
        sensitivity.label_answer(answer)
    assert HIDDEN_TITLE not in str(refused.value)


# -- the write gateway, which answers ChatGPT too --------------------------------------------------


def test_no_change_is_prepared_on_a_restricted_teema(restricted, specialist):
    from app.mcp_writes.operations.common import OperationRefused, resolve_matter

    reference = f"2099_{HIDDEN_REFERENCE_NUMBER}"
    assert resolve_matter(specialist, reference) == restricted
    with without_restricted(), pytest.raises(OperationRefused) as refused:
        resolve_matter(specialist, reference)
    assert "«Piiratud»" in str(refused.value) and "Mari Maasikas" in str(refused.value)
    assert HIDDEN_TITLE not in str(refused.value)


def test_the_gateway_works_without_restricted_records(monkeypatch, specialist):
    from app.mcp_writes import gateway

    scope = gateway.write_access.write_scope()
    verified = SimpleNamespace(user_id=specialist.pk, scopes=(scope,))
    monkeypatch.setattr(gateway.write_access, "verify_access_token", lambda raw: verified)
    monkeypatch.setattr(gateway.write_access, "writer_for", lambda access: specialist)
    seen = []
    run = gateway._as_the_writer("t", lambda access, user: seen.append(restricted_is_left_out()))
    run()
    assert seen == [True]
    assert not restricted_is_left_out()


def test_a_receipt_loses_what_was_saved_once_its_teema_is_restricted(restricted):
    from app.mcp_writes.commit import _shown_receipt

    open_teema = factories.MatterFactory()
    saved = {"title": HIDDEN_TITLE}
    receipts = {
        teema.pk: {"matter_id": str(teema.pk), "saved": saved} for teema in (restricted, open_teema)
    }
    with without_restricted():
        assert _shown_receipt(receipts[restricted.pk])["saved"] == {}
        assert _shown_receipt(receipts[open_teema.pk])["saved"] == saved
    assert _shown_receipt(receipts[restricted.pk])["saved"] == saved
