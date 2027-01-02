"""r103 end-to-end acceptance of native Teemad numbered «J-YYYY-NNN» (docs/adr/0241, 2026-11-30).

`tests/test_native_reference_namespace.py` (r102) proves the namespace rule and
one pass through each door. This module walks what the owner's acceptance asks
for beyond it, with synthetic data only:

* every door in every state of Lovable's numbering authority — Saabunud's
  file-first form with its document processed, «Loo esimene teema», Monitooring
  «Uued eelnõud» → «Uus teema» → saved, and MCP ``create_matter`` prepared,
  approved on the trusted page and answered with its receipt;
* the whole life of one native Teema through the product's own operations:
  assignment and reassignment, a sent Koja arvamus, a meeting, a consultation
  round, an external position, an opinion deadline, a dated next step and the
  in-app notification it owes, Minu asjad and Osakond, a related Lovable Teema,
  closure and reopening, search by every J-spelling, the register's workbook,
  and MCP lookup.
"""

from __future__ import annotations

import re
from html import unescape
from io import BytesIO
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from app.documents.enums import ExtractionState
from app.legacy_import.lovable_sync_models import LovableSyncControl, LovableSyncRun, SyncMode
from app.matters.assignment_services import assign_matter
from app.matters.closure_services import close_matter, reopen_matter
from app.matters.matter_create_services import create_matter
from app.matters.models import Matter, MatterReferenceSequence
from app.register_watch.models import CandidateStatus
from app.workflow.enums import Disposition
from tests import factories
from tests import synthetic_corpus as corpus
from tests import test_mcp_write_proposals_support as mcp_support
from tests.gate import PASSWORD, apply_shared_gate
from tests.test_native_reference_namespace import _candidate

pytestmark = pytest.mark.django_db

CREATE = reverse("matters:matter_create")
SAABUNUD = reverse("matters:intake")
#: A Teema made in the application is numbered in the year it is made.
YEAR = timezone.localdate().year
J = re.compile(rf"^J-{YEAR}-\d{{3}}$")
YYYY_N = re.compile(rf"^{YEAR}_\d+$")

#: (mode, cut_over, has_run) → the namespace a new Teema is numbered in.
STATES = [
    pytest.param(SyncMode.APPLY, False, True, J, id="apply"),
    pytest.param(SyncMode.COMPARE, False, False, J, id="compare"),
    pytest.param(SyncMode.OFF, False, True, J, id="off-paused"),
    pytest.param(SyncMode.OFF, True, True, YYYY_N, id="cutover"),
]


def _state(mode: str, cut_over: bool, has_run: bool) -> None:
    LovableSyncControl.objects.update_or_create(pk=1, defaults={"mode": mode, "cut_over": cut_over})
    MatterReferenceSequence.objects.update_or_create(year=YEAR, defaults={"last_number": 240})
    if has_run:
        LovableSyncRun.objects.create(
            run_key="2026-11-29",
            trigger="SCHEDULED",
            mode=SyncMode.APPLY,
            started_at=timezone.now(),
            mapping_version="test",
        )


@pytest.fixture
def lovable_is_source() -> None:
    _state(SyncMode.APPLY, False, True)


@pytest.fixture
def specialist():
    return factories.UserFactory(display_name="Sandra Spetsialist")


@pytest.fixture
def head():
    return factories.DepartmentHeadFactory(display_name="Olev Osakonnajuhataja")


def _client(user: Any) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _page(client: Client, url: str, **params: Any) -> str:
    response = client.get(url, params)
    assert response.status_code == 200, (url, response.status_code)
    return unescape(response.content.decode())


def _token(html: str) -> str:
    return re.search(r'name="intake" value="([^"]+)"', html).group(1)  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# Every door, every state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("mode", "cut_over", "has_run", "reference"), STATES)
def test_saabunud_files_and_processes_a_document_in_every_state(
    mode, cut_over, has_run, reference, specialist
):
    _state(mode, cut_over, has_run)
    client = _client(specialist)
    response = client.post(
        SAABUNUD,
        {
            "title": f"Saabunud kiri {mode}",
            "owner": str(specialist.pk),
            "intake": _token(client.get(SAABUNUD).content.decode()),
            "uploads": SimpleUploadedFile(
                "kiri.pdf",
                corpus.text_pdf(["Ministeeriumi kiri koosoleku kohta"]),
                "application/pdf",
            ),
        },
    )
    assert response.status_code == 302
    matter = Matter.objects.get(title=f"Saabunud kiri {mode}")
    assert reference.match(matter.display_reference)

    call_command("extract_pending_documents")
    version = matter.documents.get().versions.get()
    version.refresh_from_db()
    assert version.extraction_state == ExtractionState.DONE
    detail = _page(client, response["Location"])
    assert matter.display_reference in detail and "kiri.pdf" in detail


def test_loo_esimene_teema_leads_to_the_form_that_creates_a_native_teema(
    lovable_is_source, specialist
):
    client = _client(specialist)
    inbox = _page(client, reverse("matters:inbox"))
    assert "Loo esimene teema" in inbox and f'href="{CREATE}"' in inbox
    html = client.get(CREATE).content.decode()
    client.post(CREATE, {"title": "Esimene teema", "intake": _token(html)})
    assert J.match(Matter.objects.get(title="Esimene teema").display_reference)


@pytest.mark.parametrize(("mode", "cut_over", "has_run", "reference"), STATES)
def test_uued_eelnoud_uus_teema_is_saved_and_closes_the_candidate(
    mode, cut_over, has_run, reference, head
):
    _state(mode, cut_over, has_run)
    candidate = _candidate("Atmosfääriõhu kaitse seaduse muutmise eelnõu")
    client = _client(head)
    redirect = client.post(
        reverse("register_watch:candidate_decide", kwargs={"pk": candidate.pk}), {"otsus": "lisa"}
    )
    assert redirect["Location"] == f"{CREATE}?kandidaat={candidate.pk}"
    form = client.get(redirect["Location"]).content.decode()
    assert "Atmosfääriõhu kaitse seaduse muutmise eelnõu" in unescape(form)

    saved = client.post(
        CREATE,
        {
            "title": "Atmosfääriõhu kaitse seaduse muutmise eelnõu",
            "intake": _token(form),
            "kandidaat": str(candidate.pk),
        },
    )
    assert saved.status_code == 302
    matter = Matter.objects.get(title="Atmosfääriõhu kaitse seaduse muutmise eelnõu")
    assert reference.match(matter.display_reference)
    candidate.refresh_from_db()
    assert candidate.status == CandidateStatus.ADDED and candidate.matter == matter


@pytest.mark.parametrize(("mode", "cut_over", "has_run", "reference"), STATES)
def test_mcp_create_is_prepared_approved_on_the_trusted_page_and_receipted(
    mode, cut_over, has_run, reference, settings, monkeypatch
):
    from app.mcp_writes import proposals
    from app.mcp_writes.models import McpWriteProposal, ProposalStatus

    apply_shared_gate(settings)
    mcp_support.enable(settings)
    mcp_support.install_access(monkeypatch)
    _state(mode, cut_over, has_run)
    user = factories.UserFactory()
    _grant, _raw, access = mcp_support.writer(user)

    answer = proposals.prepare(
        access=access,
        user=user,
        operation_name="create_matter",
        raw_arguments={"title": f"MCP teema {mode}"},
    )
    assert isinstance(answer, dict), answer
    proposal = McpWriteProposal.objects.get(pk=answer["proposal"]["id"])
    assert not Matter.objects.filter(title=f"MCP teema {mode}").exists()

    client = Client()
    assert client.post("/konto/varav/", {"password": PASSWORD}).status_code == 302
    assert client.post("/konto/kasutaja/vaheta/", {"user_id": str(user.pk)}).status_code == 302
    url = f"/mcp-ligipaas/muudatus/{proposal.pk}/"
    page = client.get(url).content.decode()
    binding = re.search(r'name="sidumine" value="([0-9a-f]{64})"', page).group(1)  # type: ignore[union-attr]
    client.post(url, {"otsus": "kinnita", "sidumine": binding, "kood": mcp_support.GOOD_CODE})

    proposal.refresh_from_db()
    assert proposal.status == ProposalStatus.EXECUTED
    matter = Matter.objects.get(title=f"MCP teema {mode}")
    assert reference.match(matter.display_reference)
    assert matter.data_class == "REAL"
    assert str(matter.pk) in str(proposal.result)
    if reference is J:
        assert MatterReferenceSequence.objects.get(year=YEAR).last_number == 240


# ---------------------------------------------------------------------------
# The whole life of one native Teema
# ---------------------------------------------------------------------------


def test_a_native_teema_lives_its_whole_life(lovable_is_source, specialist, head):
    from app.matters import workspace
    from app.matters.response_deadlines import change_response_deadline
    from app.mcp_server.readers import resolve_matter
    from app.notifications import deadlines
    from app.notifications.models import DeadlineNotification
    from app.related_materials.services import link_related_matters
    from app.reporting.opinions import opinion_facts
    from app.search.indexing import refresh_matter
    from app.search.services import search_matters
    from app.submissions.models import Submission
    from app.workflow.services import set_next_action_for_new_work
    from tests.follow_ups import day, send_koja_arvamus

    colleague = factories.UserFactory(display_name="Kaarel Kolleeg")
    ministry = factories.OrganisationFactory(name="Sünteetiline Ministeerium")
    matter = create_matter(
        title="Natiivse teema elukaar", actor=specialist, owner=specialist, reference_year=2026
    )
    assert matter.display_reference == "J-2026-001"
    lovable = factories.MatterFactory(title="Lovable'i seotud teema", reference_year=2026)

    # Assignment and reassignment.
    assign_matter(matter=matter, owner=colleague, actor=head)
    assign_matter(matter=matter, owner=specialist, actor=head)

    # Deadlines and the next step; the in-app notification the step owes.
    change_response_deadline(matter=matter, deadline=day(10), actor=specialist)
    workspace.add_matter_important_date(
        matter=matter,
        author=specialist,
        title="Kooskõlastuse tähtaeg",
        date_value=day(7),
        period_end=day(7),
        date_precision="EXACT",
    )
    set_next_action_for_new_work(
        matter=matter, text="Koosta arvamus", target_date=day(1), actor=specialist
    )
    deadlines.reconcile_deadline_notifications()
    assert DeadlineNotification.objects.filter(matter=matter, recipient=specialist).exists()

    # Meeting, consultation round, external position, a sent Koja arvamus.
    workspace.add_matter_meeting(
        matter=matter, author=specialist, summary="Kohtumine ministeeriumiga", occurred_on=day(-1)
    )
    workspace.add_matter_engagement(
        matter=matter, author=specialist, audience="Liikmed", occurred_on=day(-2)
    )
    workspace.add_matter_external_position(
        matter=matter, author=specialist, organisation=ministry, summary="Ministeeriumi seisukoht"
    )
    send_koja_arvamus(matter, specialist, [ministry], day(0))
    assert Submission.objects.filter(matter=matter, status="SENT").exists()
    assert matter.pk in {fact.matter.matter_id for fact in opinion_facts(head)}

    # Related Teemad across namespaces.
    link_related_matters(matter=matter, other=lovable, actor=specialist)

    # Minu asjad and Osakond.
    assert "Natiivse teema elukaar" in _page(_client(specialist), reverse("matters:my_work"))
    assert "Natiivse teema elukaar" in _page(_client(head), reverse("matters:department"))

    # Closure and reopening.
    close_matter(
        matter=matter, disposition=Disposition.COMPLETED, actor=head, follow_ups_confirmed=True
    )
    matter.refresh_from_db()
    assert not matter.is_open
    reopen_matter(matter=matter, actor=head)
    matter.refresh_from_db()
    assert matter.is_open and matter.display_reference == "J-2026-001"

    # Search, every spelling; never Lovable's «2026_1».
    refresh_matter(matter)
    for typed in ("J-2026-001", "J-2026-1", "j 2026 1", "J_2026_001", "J2026-001"):
        found = [r.matter.pk for r in search_matters(query=typed, user=specialist)]
        assert found == [matter.pk], typed
    assert resolve_matter(specialist, "J-2026-1") == matter

    # The detail page and its tabs read the J-reference.
    detail = _page(_client(specialist), reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
    assert "J-2026-001" in detail and "Lovable'i seotud teema" in detail

    # «Laadi Excel kõikide andmetega» carries it (the table export has no Viide by default).
    from openpyxl import load_workbook

    response = _client(head).get(reverse("matters:export_full"))
    assert response.status_code == 200
    book = load_workbook(
        BytesIO(b"".join(response.streaming_content) if response.streaming else response.content)
    )  # PERF-11: streamed
    cells = {str(c.value) for sheet in book.worksheets for row in sheet.iter_rows() for c in row}
    assert "J-2026-001" in cells
    assert matter.reference_number is None and matter.native_reference_number == 1
