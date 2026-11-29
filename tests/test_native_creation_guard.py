"""While Lovable numbers the Teemad, no Teema takes a number here (docs/adr/0241, PROD-02).

A Teema created natively allocates the next number from `MatterReferenceSequence`
— the number Lovable gives its next topic — and the night then refuses that topic
as REFERENCE_TAKEN (it happened with 2026_241, docs/adr/0203). So while the
synchronisation follows Lovable (COMPARE or APPLY, not cut over), every door that
would create a Teema natively is refused by `create_matter` itself, and each door
says why before anything is typed:

* `Uus teema` (also reached from the top bar, Saabunud and Monitooring), GET + POST;
* `Saabunud → Lisa saabunud materjal`, GET + POST;
* Monitooring → «Uued eelnõud» → «Uus teema»;
* MCP `create_matter`, prepare and execute;
* a direct call of `file_new_matter` / `create_matter`.

What is not touched: the synchronisation's and the importers' creation
(`create_imported_matter`, which carries its source's number), attaching a
finding to an existing Teema, and every permission rule.
"""

from __future__ import annotations

import ast
import inspect
import re
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from django.contrib.messages import get_messages
from django.test import Client, override_settings
from django.urls import reverse

from app.accounts.enums import UserRole
from app.audit.models import ChangeEvent
from app.legacy_import.lovable_sync_models import LovableSyncControl, SyncMode
from app.matters import creation_authority
from app.matters.creation_authority import (
    NATIVE_CREATION_PAUSED,
    NativeCreationPaused,
    native_creation_paused,
)
from app.matters.enums import MatterOrigin, RecordMode
from app.matters.intake import file_new_matter
from app.matters.models import Matter, MatterReferenceSequence
from app.matters.services import create_imported_matter, create_matter
from app.mcp_writes.operations.base import OperationRefused
from app.register_watch import candidates
from app.register_watch.models import CandidateItem, CandidateStatus, TopicCandidate, WatchSource
from tests import factories
from tests.test_mcp_write_operations_support import commit, prepare, refusal

pytestmark = pytest.mark.django_db

CREATE = reverse("matters:matter_create")
SAABUNUD = reverse("matters:intake")
DRAFTS = reverse("register_watch:candidates")
ROOT = Path(__file__).resolve().parents[1]


def _mode(mode: str, *, cut_over: bool = False) -> None:
    LovableSyncControl.objects.update_or_create(pk=1, defaults={"mode": mode, "cut_over": cut_over})


@pytest.fixture
def lovable_is_source() -> None:
    """Tonight's production state: the synchronisation writes (APPLY)."""
    _mode(SyncMode.APPLY)


def _client(user: Any) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _snapshot() -> tuple[int, int, dict[int, int]]:
    return (
        Matter.all_objects.count(),
        ChangeEvent.objects.count(),
        dict(MatterReferenceSequence.objects.values_list("year", "last_number")),
    )


def _candidate(title: str = "Äriseadustiku muutmise seaduse eelnõu") -> TopicCandidate:
    candidate = TopicCandidate.objects.create(
        title=title, match_key=candidates.match_key(title), strength="STRONG"
    )
    CandidateItem.objects.create(
        candidate=candidate,
        source=WatchSource.ADR_MKM,
        external_id=f"adr:mkm:{candidate.pk}",
        title=title,
        url=f"https://adr.rik.ee/mkm/dokument/{str(candidate.pk)[:6]}",
    )
    return candidate


# ---------------------------------------------------------------------------
# The predicate
# ---------------------------------------------------------------------------


def _has_run() -> None:
    """The synchronisation has run here: a Lovable register is established."""
    from django.utils import timezone

    from app.legacy_import.lovable_sync_models import LovableSyncRun, SyncTrigger

    LovableSyncRun.objects.create(
        run_key="2026-11-29",
        trigger=SyncTrigger.SCHEDULED,
        mode=SyncMode.APPLY,
        started_at=timezone.now(),
        mapping_version="test",
    )


@pytest.mark.parametrize(
    ("mode", "cut_over", "ran", "block"),
    [
        (SyncMode.APPLY, False, True, creation_authority.FOLLOWING),
        # A number taken in COMPARE collides on the first APPLY night (E9).
        (SyncMode.COMPARE, False, False, creation_authority.FOLLOWING),
        # Owner 2026-11-29: a temporary pause does not hand the numbering back.
        (SyncMode.OFF, False, True, creation_authority.SYNC_OFF),
        # An OFF row that never ran and follows nothing: no register here.
        (SyncMode.OFF, False, False, None),
        # The explicit final cutover restores native creation.
        (SyncMode.OFF, True, True, None),
    ],
)
def test_the_guard_stands_throughout_lovables_numbering_authority(mode, cut_over, ran, block):
    if ran:
        _has_run()
    _mode(mode, cut_over=cut_over)
    assert creation_authority.creation_block() == block
    assert native_creation_paused() is (block is not None)


def test_a_paused_synchronisation_promises_no_next_night(specialist):
    _has_run()
    _mode(SyncMode.OFF)
    with pytest.raises(NativeCreationPaused) as refused:
        create_matter(title="Uus teema pausi ajal", actor=specialist)
    assert str(refused.value) == creation_authority.NATIVE_CREATION_PAUSED_SYNC_OFF
    assert "öise" not in str(refused.value)
    html = unescape(_client(specialist).get(CREATE).content.decode())
    assert "pärast sünkroonimise jätkumist" in html
    assert "öise sünkroonimisega" not in html


@pytest.mark.parametrize(
    ("mode", "cut_over", "ran", "shown"),
    [
        (SyncMode.APPLY, False, True, False),
        (SyncMode.COMPARE, False, True, False),
        (SyncMode.OFF, False, True, False),
        (SyncMode.OFF, True, True, True),
    ],
)
def test_the_creation_buttons_are_hidden_while_the_guard_stands(
    specialist, mode, cut_over, ran, shown
):
    if ran:
        _has_run()
    _mode(mode, cut_over=cut_over)
    client = _client(specialist)
    inbox = unescape(client.get(reverse("matters:inbox")).content.decode())
    home = unescape(client.get(reverse("matters:my_work")).content.decode())
    assert ("topbar__cta" in home) is shown
    assert (f'href="{CREATE}"' in inbox) is shown
    assert (f'href="{SAABUNUD}"' in inbox) is shown
    assert ("Uued teemad luuakse Lovable'is" in inbox) is (not shown)


@override_settings(LOVABLE_REGISTER_URL="https://lovable.example.invalid/teemad")
def test_the_saabunud_note_links_only_a_configured_register(lovable_is_source, specialist):
    inbox = unescape(_client(specialist).get(reverse("matters:inbox")).content.decode())
    assert 'href="https://lovable.example.invalid/teemad"' in inbox


def test_hiding_the_buttons_costs_one_read_per_page(lovable_is_source, specialist):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    client = _client(specialist)
    client.get(reverse("matters:my_work"))
    with CaptureQueriesContext(connection) as captured:
        client.get(reverse("matters:my_work"))
    reads = [
        q for q in captured.captured_queries if "lovable_sync" in q["sql"] and "control" in q["sql"]
    ]
    assert len(reads) <= 1, [q["sql"] for q in reads]


def test_a_never_activated_install_is_not_guarded():
    assert not LovableSyncControl.objects.exists()
    assert native_creation_paused() is False


@override_settings(NATIVE_CREATION_WHILE_LOVABLE_IS_SOURCE=True)
def test_the_owner_can_lift_the_guard_while_lovable_is_the_source(lovable_is_source):
    assert native_creation_paused() is False


# ---------------------------------------------------------------------------
# The domain service: a direct call is refused too
# ---------------------------------------------------------------------------


def test_create_matter_refuses_to_take_a_number(lovable_is_source, specialist):
    before = _snapshot()
    with pytest.raises(NativeCreationPaused) as refused:
        create_matter(title="Otse loodud", actor=specialist, owner=specialist)
    assert str(refused.value) == NATIVE_CREATION_PAUSED
    assert _snapshot() == before


def test_file_new_matter_is_refused(lovable_is_source, specialist):
    before = _snapshot()
    with pytest.raises(NativeCreationPaused):
        file_new_matter(title="Otse loodud", actor=specialist, owner=specialist, seed_plan=True)
    assert _snapshot() == before


def test_the_synchronisation_and_importers_still_create_with_their_own_number(
    lovable_is_source,
):
    """The bypass is structural: a Teema carrying its source's number allocates none."""
    matter = create_imported_matter(
        title="Lovable'i teema",
        reference_year=2026,
        reference_number=275,
        record_mode=RecordMode.ARCHIVE,
    )
    assert (matter.reference_year, matter.reference_number) == (2026, 275)
    assert matter.origin == MatterOrigin.LEGACY_IMPORT
    assert MatterReferenceSequence.objects.get(year=2026).last_number == 275


def test_a_teema_without_a_number_is_not_refused(lovable_is_source):
    """OneNote-only archive Teemad and seeds that pass no number take none."""
    matter = create_matter(title="OneNote'i leht", assign_reference=False)
    assert matter.reference_number is None


def test_when_lovable_is_not_the_source_native_creation_numbers_as_before(specialist):
    _mode(SyncMode.OFF, cut_over=True)
    matter = create_matter(title="Pärast üleminekut", actor=specialist)
    assert matter.reference_number == MatterReferenceSequence.objects.get().last_number


def test_no_view_or_mcp_module_reaches_the_bypass():
    """`create_imported_matter` and ``assign_reference=False`` belong to the
    synchronisation, the importers and the seeds — never to a request."""
    offenders = []
    for path in (ROOT / "app").rglob("*.py"):
        relative = path.relative_to(ROOT).as_posix()
        request_side = (
            "views" in path.name
            or relative.startswith("app/mcp")
            or "/api" in relative
            or path.name in {"urls.py", "forms.py"}
        )
        if not request_side:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name | ast.Attribute):
                name = node.id if isinstance(node, ast.Name) else node.attr
                if name in {"create_imported_matter", "allocate_matter_reference"}:
                    offenders.append(f"{relative}: {name}")
            if isinstance(node, ast.keyword) and node.arg == "assign_reference":
                offenders.append(f"{relative}: assign_reference=")
    assert offenders == []


def test_the_shared_creation_sequence_offers_no_way_around_the_guard():
    assert "assign_reference" not in inspect.signature(file_new_matter).parameters


# ---------------------------------------------------------------------------
# Uus teema
# ---------------------------------------------------------------------------


def test_uus_teema_explains_instead_of_drawing_a_form(lovable_is_source, specialist):
    response = _client(specialist).get(CREATE)

    assert response.status_code == 200
    html = unescape(response.content.decode())
    assert creation_authority.PAUSED_HEADING in html
    for paragraph in creation_authority.PAUSED_EXPLANATION:
        assert paragraph in html
    assert 'name="intake"' not in html
    assert "Salvesta" not in html
    # No address configured, no link drawn.
    assert "Ava Lovable'i register" not in html


@override_settings(LOVABLE_REGISTER_URL="https://register.example.test/teemad")
def test_the_explanation_links_to_lovable_when_the_address_is_set(lovable_is_source, specialist):
    html = _client(specialist).get(CREATE).content.decode()
    assert 'href="https://register.example.test/teemad"' in html


@override_settings(LOVABLE_REGISTER_URL="javascript:alert(1)")
def test_only_an_https_address_is_linked(lovable_is_source, specialist):
    html = _client(specialist).get(CREATE).content.decode()
    assert "javascript:" not in html


def test_uus_teema_post_is_refused_keeping_what_was_typed(lovable_is_source, specialist):
    before = _snapshot()
    response = _client(specialist).post(
        CREATE,
        {"title": "Juba kirjutatud teema", "owner": str(specialist.pk), "notes": "Minu märge"},
    )

    assert response.status_code == 409
    assert _snapshot() == before
    html = unescape(response.content.decode())
    assert f'<p class="formerror" role="alert">{NATIVE_CREATION_PAUSED}</p>' in html
    assert 'value="Juba kirjutatud teema"' in html
    assert "Minu märge" in html


def test_uus_teema_post_is_refused_even_with_the_duplicate_confirmation(
    lovable_is_source, specialist
):
    before = _snapshot()
    response = _client(specialist).post(
        CREATE, {"title": "Kinnitusega", "owner": str(specialist.pk), "loo_siiski_uus": "1"}
    )
    assert response.status_code == 409
    assert _snapshot() == before


def test_uus_teema_creates_as_before_when_lovable_is_not_the_source(specialist):
    _mode(SyncMode.OFF)
    client = _client(specialist)
    html = client.get(CREATE).content.decode()
    token = re.search(r'name="intake" value="([^"]+)"', html).group(1)

    response = client.post(
        CREATE, {"title": "Tavaline teema", "owner": str(specialist.pk), "intake": token}
    )

    assert response.status_code == 302
    assert Matter.objects.get(title="Tavaline teema").reference_number is not None


# ---------------------------------------------------------------------------
# Saabunud → Lisa saabunud materjal
# ---------------------------------------------------------------------------


def test_saabunud_explains_instead_of_drawing_a_form(lovable_is_source, specialist):
    response = _client(specialist).get(SAABUNUD)
    assert response.status_code == 200
    assert creation_authority.PAUSED_HEADING in unescape(response.content.decode())
    assert 'name="uploads"' not in response.content.decode()


def test_saabunud_post_is_refused_writing_nothing(lovable_is_source, specialist):
    from django.core.files.uploadedfile import SimpleUploadedFile

    from tests import synthetic_corpus as corpus

    before = _snapshot()
    response = _client(specialist).post(
        SAABUNUD,
        {
            "title": "Saabunud kiri",
            "owner": str(specialist.pk),
            "uploads": SimpleUploadedFile("kiri.pdf", corpus.text_pdf(["Kiri"]), "application/pdf"),
        },
    )

    assert response.status_code == 409
    assert _snapshot() == before
    assert NATIVE_CREATION_PAUSED in [str(m) for m in get_messages(response.wsgi_request)]
    assert 'value="Saabunud kiri"' in response.content.decode()


def test_saabunud_draws_its_form_when_lovable_is_not_the_source(specialist):
    _mode(SyncMode.OFF, cut_over=True)
    response = _client(specialist).get(SAABUNUD)
    assert response.status_code == 200
    assert 'name="uploads"' in response.content.decode()


# ---------------------------------------------------------------------------
# Monitooring → «Uued eelnõud»
# ---------------------------------------------------------------------------


def test_the_candidate_row_says_where_a_teema_is_created(lovable_is_source, department_head):
    _candidate()
    html = unescape(_client(department_head).get(DRAFTS).content.decode())

    assert creation_authority.CANDIDATE_PAUSED_NOTE in html
    assert 'value="lisa"' not in html
    # Attaching to an existing Teema, and dismissing, are still offered.
    assert 'value="seo"' in html and 'value="jata"' in html


def test_the_candidates_uus_teema_is_refused_and_the_row_stays(lovable_is_source, department_head):
    candidate = _candidate()
    before = _snapshot()

    response = _client(department_head).post(
        reverse("register_watch:candidate_decide", kwargs={"pk": candidate.pk}),
        {"otsus": "lisa"},
    )

    assert response.status_code == 302
    assert response["Location"] == DRAFTS
    assert NATIVE_CREATION_PAUSED in [str(m) for m in get_messages(response.wsgi_request)]
    candidate.refresh_from_db()
    assert candidate.status == CandidateStatus.NEW
    assert _snapshot() == before


def test_a_candidate_still_attaches_to_an_existing_teema(lovable_is_source, department_head):
    teema = factories.MatterFactory(
        owner=department_head, reference_year=2026, reference_number=190
    )
    candidate = _candidate()

    _client(department_head).post(
        reverse("register_watch:candidate_decide", kwargs={"pk": candidate.pk}),
        {"otsus": "seo", "teema": "2026_190"},
    )

    candidate.refresh_from_db()
    assert candidate.status == CandidateStatus.ATTACHED
    assert candidate.matter == teema


def test_the_candidate_row_offers_uus_teema_when_lovable_is_not_the_source(department_head):
    _mode(SyncMode.OFF)
    candidate = _candidate()
    client = _client(department_head)

    assert 'value="lisa"' in client.get(DRAFTS).content.decode()
    response = client.post(
        reverse("register_watch:candidate_decide", kwargs={"pk": candidate.pk}),
        {"otsus": "lisa"},
    )
    assert response["Location"] == f"{CREATE}?kandidaat={candidate.pk}"


def test_a_register_finding_is_still_added_to_its_teema(lovable_is_source, specialist):
    """«Lisa teemale» on Registrite dokumendid writes on an existing Teema."""
    import datetime as dt

    from app.matters.models import MatterProceduralDevelopment
    from app.register_watch.models import FindingStatus, WatchFinding, WatchTarget

    matter = factories.MatterFactory(
        title="Kutse- ja oskusseaduse eelnõu (973 SE)", owner=specialist
    )
    target = WatchTarget.objects.create(
        matter=matter,
        source=WatchSource.HTM_REGISTER,
        identifier="973 SE",
        label="973 SE",
        origin="TITLE",
    )
    finding = WatchFinding.objects.create(
        target=target,
        matter=matter,
        external_id="doc:h1",
        title="Muudatusettepanekud (973 SE) eelnõule",
        occurred_on=dt.date(2026, 11, 6),
        url="https://dok.hm.ee/et/document.html?id=h1",
        detail="8-1/26/5965 · Riigikogu kultuurikomisjon",
    )

    response = _client(specialist).post(
        reverse("register_watch:decide", kwargs={"pk": finding.pk}), {"otsus": "lisa"}
    )

    assert response.status_code == 302
    assert MatterProceduralDevelopment.objects.filter(matter=matter).count() == 1
    finding.refresh_from_db()
    assert finding.status == FindingStatus.ADDED


# ---------------------------------------------------------------------------
# MCP
# ---------------------------------------------------------------------------


def test_mcp_create_is_refused_at_prepare(lovable_is_source, specialist):
    refused = refusal("create_matter", specialist, title="MCP teema")
    assert refused.code == "domain_rule"
    assert refused.message == NATIVE_CREATION_PAUSED


def test_mcp_create_prepared_before_the_switch_is_refused_at_execute(specialist):
    _mode(SyncMode.OFF)
    prepared = prepare("create_matter", specialist, title="Enne lülitit")
    _mode(SyncMode.APPLY)
    before = _snapshot()

    with pytest.raises(OperationRefused) as refused:
        commit("create_matter", specialist, prepared)

    assert refused.value.code == "domain_rule"
    assert refused.value.message == NATIVE_CREATION_PAUSED
    assert _snapshot() == before


def test_mcp_create_works_when_lovable_is_not_the_source(specialist):
    _mode(SyncMode.OFF, cut_over=True)
    executed = commit("create_matter", specialist, prepare("create_matter", specialist, title="X"))
    assert Matter.objects.filter(pk=executed.record_id).exists()


# ---------------------------------------------------------------------------
# Permissions are what they were
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("url", [CREATE, SAABUNUD])
def test_a_reader_is_refused_as_before_not_told_about_lovable(lovable_is_source, client, url):
    reader = factories.UserFactory(role=UserRole.READER)
    client.force_login(reader)

    assert client.get(url).status_code == 404
    assert client.post(url, {"title": "Lugeja teema"}).status_code == 404
    assert not Matter.objects.filter(title="Lugeja teema").exists()


def test_a_reader_never_decides_a_candidate(lovable_is_source, reader):
    candidate = _candidate()
    response = _client(reader).post(
        reverse("register_watch:candidate_decide", kwargs={"pk": candidate.pk}),
        {"otsus": "lisa"},
    )
    assert response.status_code == 404
