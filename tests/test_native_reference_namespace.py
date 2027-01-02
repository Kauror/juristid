"""Native Teemad while Lovable numbers the register: created, and numbered «J-YYYY-NNN».

The owner's decision of 2026-11-30 (docs/adr/0241, superseding the 29.11
restriction): preventing reference collisions was right, refusing native
creation was not. Numbering authority is separated from creation authority —
while Lovable is the source (APPLY, COMPARE, a paused OFF before cutover) a
Teema created here takes Juristid's own reference from
`NativeMatterReferenceSequence` («J-2026-001», `Matter.native_reference_*`),
never Lovable's ``YYYY_N`` sequence; without a Lovable register, and after the
final cutover, ``YYYY_N`` as before.

The synchronisation and concurrency halves are in
`tests/lovable_contract/test_lc_native_namespace.py` and
`tests/test_native_reference_concurrency.py`.
"""

from __future__ import annotations

import ast
import re
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from django.db import IntegrityError, transaction
from django.test import Client
from django.urls import reverse

from app.accounts.enums import UserRole
from app.legacy_import.lovable_sync_models import LovableSyncControl, LovableSyncRun, SyncMode
from app.matters.assignment_services import assign_matter
from app.matters.closure_services import close_matter, reopen_matter
from app.matters.entry_services import add_entry
from app.matters.enums import MatterDataClass, MatterOrigin, RecordMode
from app.matters.intake import file_new_matter
from app.matters.matter_create_services import create_imported_matter, create_matter
from app.matters.models import Matter, MatterReferenceSequence, NativeMatterReferenceSequence
from app.matters.reference_namespace import lovable_numbers_the_register
from app.matters.source_ownership import is_source_owned
from app.register_watch import candidates
from app.register_watch.models import CandidateItem, CandidateStatus, TopicCandidate, WatchSource
from app.workflow.enums import Disposition
from tests import factories
from tests.code_names import matter_form_files, matter_view_files
from tests.test_mcp_write_operations_support import commit, prepare

pytestmark = pytest.mark.django_db

CREATE = reverse("matters:matter_create")
SAABUNUD = reverse("matters:intake")
DRAFTS = reverse("register_watch:candidates")
ROOT = Path(__file__).resolve().parents[1]


def _mode(mode: str, *, cut_over: bool = False) -> None:
    LovableSyncControl.objects.update_or_create(pk=1, defaults={"mode": mode, "cut_over": cut_over})


def _has_run() -> None:
    from django.utils import timezone

    from app.legacy_import.lovable_sync_models import SyncTrigger

    LovableSyncRun.objects.create(
        run_key="2026-11-29",
        trigger=SyncTrigger.SCHEDULED,
        mode=SyncMode.APPLY,
        started_at=timezone.now(),
        mapping_version="test",
    )


@pytest.fixture
def lovable_is_source() -> None:
    """Production's state: the synchronisation writes (APPLY), Lovable at 2026_240."""
    _mode(SyncMode.APPLY)
    MatterReferenceSequence.objects.create(year=2026, last_number=240)


def _client(user: Any) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _lovable_sequence() -> dict[int, int]:
    return dict(MatterReferenceSequence.objects.values_list("year", "last_number"))


def _create_through_the_form(client: Client, title: str, **extra: str) -> Any:
    html = client.get(CREATE).content.decode()
    token = re.search(r'name="intake" value="([^"]+)"', html).group(1)  # type: ignore[union-attr]
    return client.post(CREATE, {"title": title, "intake": token, **extra})


# ---------------------------------------------------------------------------
# Which namespace, in which state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "cut_over", "has_run", "native"),
    [
        (SyncMode.APPLY, False, True, True),
        (SyncMode.APPLY, False, False, True),
        (SyncMode.COMPARE, False, False, True),
        # A pause of an established register: Lovable still numbers.
        (SyncMode.OFF, False, True, True),
        # A fresh install (control row, never run) and the final cutover: Juristid.
        (SyncMode.OFF, False, False, False),
        (SyncMode.OFF, True, True, False),
    ],
)
def test_the_namespace_follows_the_numbering_authority(mode, cut_over, has_run, native, specialist):
    _mode(mode, cut_over=cut_over)
    if has_run:
        _has_run()
    MatterReferenceSequence.objects.create(year=2026, last_number=240)

    matter = create_matter(title="Uus töö", actor=specialist, owner=specialist, reference_year=2026)

    assert lovable_numbers_the_register() is native
    if native:
        assert matter.display_reference == "J-2026-001"
        assert (matter.reference_year, matter.reference_number) == (None, None)
        assert _lovable_sequence() == {2026: 240}
    else:
        assert matter.display_reference == "2026_241"
        assert matter.native_reference_number is None
    assert matter.reporting_year == 2026


def test_without_a_lovable_register_the_familiar_number_is_given(specialist):
    matter = create_matter(title="Uus töö", actor=specialist, reference_year=2026)
    assert matter.display_reference == "2026_1"
    assert not NativeMatterReferenceSequence.objects.exists()


def test_native_numbers_run_on_their_own_and_never_touch_lovables(lovable_is_source, specialist):
    made = [
        file_new_matter(title=f"Töö {n}", actor=specialist, owner=specialist, seed_plan=True)
        for n in range(1, 4)
    ]
    year = made[0].native_reference_year
    assert [m.display_reference for m in made] == [f"J-{year}-{n:03d}" for n in (1, 2, 3)]
    assert all(m.origin == MatterOrigin.NATIVE and m.record_mode == RecordMode.FULL for m in made)
    assert all(m.data_class == MatterDataClass.REAL for m in made)
    assert _lovable_sequence() == {2026: 240}
    assert NativeMatterReferenceSequence.objects.get(year=year).last_number == 3


def test_lovables_next_number_is_still_free_after_native_creations(lovable_is_source, specialist):
    """The 2026_241 collision (docs/adr/0203) cannot recur: Lovable's next topic imports."""
    for n in range(5):
        create_matter(title=f"Natiivne {n}", actor=specialist, reference_year=2026)

    imported = create_imported_matter(
        title="Lovable'i järgmine", reference_year=2026, reference_number=241
    )

    assert imported.display_reference == "2026_241"
    from app.legacy_import.lovable_sync import _reference_hold

    assert _reference_hold("2026_242") == ""


def test_existing_teemad_keep_their_references(lovable_is_source, specialist):
    old = factories.MatterFactory(reference_year=2026, reference_number=12)
    create_matter(title="Natiivne", actor=specialist, reference_year=2026)
    old.refresh_from_db()
    assert old.display_reference == "2026_12"
    assert old.native_reference_number is None


def test_the_database_holds_each_native_number_once(lovable_is_source, specialist):
    first = create_matter(title="Esimene", actor=specialist, reference_year=2026)
    second = create_matter(title="Teine", actor=specialist, reference_year=2026)
    with pytest.raises(IntegrityError), transaction.atomic():
        Matter.objects.filter(pk=second.pk).update(
            native_reference_number=first.native_reference_number
        )


def test_the_two_namespaces_may_hold_the_same_digits(lovable_is_source, specialist):
    lovable = factories.MatterFactory(reference_year=2026, reference_number=1)
    native = create_matter(title="Natiivne", actor=specialist, reference_year=2026)
    assert (native.native_reference_year, native.native_reference_number) == (2026, 1)
    assert lovable.display_reference == "2026_1" and native.display_reference == "J-2026-001"


def test_no_view_or_mcp_module_reaches_an_allocator():
    """Requests reach `create_matter`, which chooses the namespace; never an allocator."""
    offenders = []
    matter_files = {*matter_form_files(), *matter_view_files()}
    for path in (ROOT / "app").rglob("*.py"):
        relative = path.relative_to(ROOT).as_posix()
        if not (
            "views" in path.name
            or relative.startswith("app/mcp")
            or path.name == "forms.py"
            or path in matter_files
        ):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Name | ast.Attribute):
                name = node.id if isinstance(node, ast.Name) else node.attr
                if name in {
                    "create_imported_matter",
                    "allocate_matter_reference",
                    "allocate_native_reference",
                }:
                    offenders.append(f"{relative}: {name}")
    assert offenders == []


# ---------------------------------------------------------------------------
# Reading a reference: the namespaces never answer for each other
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "native"),
    [
        ("J-2026-001", True),
        ("J-2026-1", True),
        ("j 2026 1", True),
        ("J2026-001", True),
        ("2026_1", False),
        ("2026-1", False),
        ("2026 1", False),
    ],
)
def test_a_typed_reference_names_one_namespace(typed, native):
    lovable = factories.MatterFactory(reference_year=2026, reference_number=1)
    mine = factories.MatterFactory(native_reference_year=2026, native_reference_number=1)
    condition = Matter.reference_q(typed)
    assert condition is not None
    assert list(Matter.objects.filter(condition)) == [mine if native else lovable]


@pytest.mark.parametrize("typed", ["J-2026", "J-abc-1", "X-2026-001", "2026_1_2", ""])
def test_what_is_not_a_reference_is_none(typed):
    assert Matter.reference_q(typed) is None


def test_search_and_ctrl_k_find_each_namespace_exactly(lovable_is_source, specialist):
    from app.search.indexing import refresh_matter
    from app.search.services import search_matters

    lovable = factories.MatterFactory(
        title="Lovable'i teema", reference_year=2026, reference_number=1, owner=specialist
    )
    native = create_matter(title="Juristide teema", actor=specialist, reference_year=2026)
    for matter in (lovable, native):
        refresh_matter(matter)

    assert [r.matter.pk for r in search_matters(query="J-2026-001", user=specialist)] == [native.pk]
    assert [r.matter.pk for r in search_matters(query="2026_1", user=specialist)] == [lovable.pk]
    # Ctrl+K's suggestions go through the same reader (app/search/views.py).
    response = _client(specialist).get(reverse("search:suggestions"), {"q": "J-2026-001"})
    assert response.status_code == 200
    assert "Juristide teema" in unescape(response.content.decode())
    assert "Lovable'i teema" not in unescape(response.content.decode())


def test_the_register_q_finds_a_native_reference(lovable_is_source, specialist):
    from app.search.indexing import refresh_matter

    native = create_matter(title="Juristide teema", actor=specialist, reference_year=2026)
    factories.MatterFactory(title="Lovable'i teema", reference_year=2026, reference_number=1)
    refresh_matter(native)
    html = unescape(
        _client(specialist)
        .get(reverse("matters:matter_list"), {"q": "J-2026-001"})
        .content.decode()
    )
    assert "Juristide teema" in html
    assert "Lovable'i teema" not in html


def test_mcp_reads_a_native_teema_by_its_reference(lovable_is_source, specialist):
    from app.mcp_server.readers import resolve_matter

    lovable = factories.MatterFactory(reference_year=2026, reference_number=1)
    native = create_matter(title="Juristide teema", actor=specialist, reference_year=2026)
    assert resolve_matter(specialist, "J-2026-001") == native
    assert resolve_matter(specialist, "2026_1") == lovable


def test_the_test_data_purge_names_a_native_reference(lovable_is_source, department_head):
    from app.matters.purge import test_matter_queryset

    native = create_matter(
        title="Testteema",
        actor=department_head,
        reference_year=2026,
        data_class=MatterDataClass.TEST,
    )
    factories.MatterFactory(reference_year=2026, reference_number=1, data_class="TEST")
    assert list(test_matter_queryset(["J-2026-001"])) == [native]


def test_exports_carry_the_native_reference(lovable_is_source, specialist):
    from app.reporting.opinions import matter_facts

    native = create_matter(title="Juristide teema", actor=specialist, reference_year=2026)
    facts = matter_facts(specialist)
    assert facts[native.pk].reference == "J-2026-001"
    assert facts[native.pk].year == 2026


def test_monitooring_attaches_a_candidate_to_a_native_teema(lovable_is_source, department_head):
    native = create_matter(
        title="Juristide teema", actor=department_head, owner=department_head, reference_year=2026
    )
    candidate = _candidate()
    _client(department_head).post(
        reverse("register_watch:candidate_decide", kwargs={"pk": candidate.pk}),
        {"otsus": "seo", "teema": "J-2026-001"},
    )
    candidate.refresh_from_db()
    assert candidate.status == CandidateStatus.ATTACHED
    assert candidate.matter == native


# ---------------------------------------------------------------------------
# Every door creates again
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [SyncMode.APPLY, SyncMode.COMPARE, SyncMode.OFF])
def test_uus_teema_creates_a_native_teema_in_every_mode(mode, specialist):
    _mode(mode)
    _has_run()
    client = _client(specialist)
    page = unescape(client.get(reverse("matters:matter_list")).content.decode())
    assert "Uus teema" in page and f'href="{CREATE}"' in page

    response = _create_through_the_form(client, "Vormist loodud", owner=str(specialist.pk))

    assert response.status_code == 302
    matter = Matter.objects.get(title="Vormist loodud")
    assert matter.display_reference.startswith("J-")
    assert matter.reference_number is None
    assert matter.display_reference in unescape(client.get(response["Location"]).content.decode())


def test_saabunud_offers_both_buttons_and_draws_its_form(lovable_is_source, specialist):
    client = _client(specialist)
    inbox = unescape(client.get(reverse("matters:inbox")).content.decode())
    assert "+ Lisa saabunud materjal" in inbox and "+ Uus teema" in inbox
    assert 'name="uploads"' in client.get(SAABUNUD).content.decode()


def test_saabunud_files_a_native_teema(lovable_is_source, specialist):
    from django.core.files.uploadedfile import SimpleUploadedFile

    from tests import synthetic_corpus as corpus

    client = _client(specialist)
    html = client.get(SAABUNUD).content.decode()
    token = re.search(r'name="intake" value="([^"]+)"', html).group(1)  # type: ignore[union-attr]
    response = client.post(
        SAABUNUD,
        {
            "title": "Saabunud kiri",
            "owner": str(specialist.pk),
            "intake": token,
            "uploads": SimpleUploadedFile("kiri.pdf", corpus.text_pdf(["Kiri"]), "application/pdf"),
        },
    )
    assert response.status_code == 302
    matter = Matter.objects.get(title="Saabunud kiri")
    assert matter.display_reference.startswith("J-")
    assert matter.documents.count() == 1
    assert _lovable_sequence() == {2026: 240}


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


def test_uued_eelnoud_offers_uus_teema_again(lovable_is_source, department_head):
    candidate = _candidate()
    client = _client(department_head)
    assert 'value="lisa"' in client.get(DRAFTS).content.decode()
    response = client.post(
        reverse("register_watch:candidate_decide", kwargs={"pk": candidate.pk}), {"otsus": "lisa"}
    )
    assert response["Location"] == f"{CREATE}?kandidaat={candidate.pk}"


def test_mcp_creates_a_native_teema_through_prepare_and_approve(lovable_is_source, specialist):
    executed = commit("create_matter", specialist, prepare("create_matter", specialist, title="X"))
    matter = Matter.objects.get(pk=executed.record_id)
    assert matter.display_reference.startswith("J-")
    assert _lovable_sequence() == {2026: 240}


@pytest.mark.parametrize("url", [CREATE, SAABUNUD])
def test_a_reader_is_still_refused(lovable_is_source, url):
    reader = factories.UserFactory(role=UserRole.READER)
    client = _client(reader)
    assert client.get(url).status_code == 404
    assert client.post(url, {"title": "Lugeja teema"}).status_code == 404
    assert not Matter.objects.filter(title="Lugeja teema").exists()


def test_after_cutover_creation_continues_lovables_sequence(lovable_is_source, specialist):
    from django.utils import timezone

    year = timezone.localdate().year
    MatterReferenceSequence.objects.update_or_create(year=year, defaults={"last_number": 240})
    _mode(SyncMode.OFF, cut_over=True)
    response = _create_through_the_form(_client(specialist), "Pärast üleminekut")
    assert response.status_code == 302
    assert Matter.objects.get(title="Pärast üleminekut").display_reference == f"{year}_241"


# ---------------------------------------------------------------------------
# A native Teema is a full record owned by Juristid
# ---------------------------------------------------------------------------


def test_a_native_teema_lives_a_full_lifecycle(lovable_is_source, specialist, department_head):
    matter = file_new_matter(
        title="Täielik elukaar", actor=specialist, owner=specialist, seed_plan=True
    )
    assert not is_source_owned(matter)

    assign_matter(matter=matter, owner=department_head, actor=specialist)
    add_entry(matter=matter, body="Märge natiivsel teemal", author=specialist)
    close_matter(matter=matter, disposition=Disposition.COMPLETED, actor=department_head)
    reopen_matter(matter=matter, actor=department_head)

    matter.refresh_from_db()
    assert matter.is_open and matter.owner == department_head
    assert matter.entries.filter(body="Märge natiivsel teemal").exists()
    page = unescape(
        _client(department_head)
        .get(reverse("matters:matter_detail", kwargs={"pk": matter.pk}))
        .content.decode()
    )
    assert "J-" in page and "Täielik elukaar" in page


def test_a_native_teema_is_in_minu_asjad_and_osakond(
    lovable_is_source, specialist, department_head
):
    file_new_matter(title="Minu natiivne töö", actor=specialist, owner=specialist, seed_plan=True)

    mine = unescape(_client(specialist).get(reverse("matters:my_work")).content.decode())
    assert "Minu natiivne töö" in mine
    work = unescape(_client(department_head).get(reverse("matters:department")).content.decode())
    assert "Minu natiivne töö" in work


def test_a_lovable_teema_keeps_its_source_ownership(lovable_is_source):
    """Ownership keys on the synchronisation state, never on the namespace."""
    from app.legacy_import.lovable_sync_models import LovableSyncState

    lovable = factories.MatterFactory(reference_year=2026, reference_number=7)
    assert not is_source_owned(lovable)  # no state: not followed
    assert LovableSyncState.objects.filter(matter=lovable).count() == 0


# ---------------------------------------------------------------------------
# Test data (Testandmed)
# ---------------------------------------------------------------------------


def test_the_department_head_may_create_an_explicit_test_record(lovable_is_source, department_head):
    client = _client(department_head)
    assert 'name="is_test_data"' in client.get(CREATE).content.decode()

    _create_through_the_form(client, "Proovikirje", is_test_data="on")
    _create_through_the_form(client, "Päris töö")

    test = Matter.objects.get(title="Proovikirje")
    real = Matter.objects.get(title="Päris töö")
    assert test.data_class == MatterDataClass.TEST and test.display_reference.startswith("J-")
    assert real.data_class == MatterDataClass.REAL  # never auto-classified
    assert list(Matter.objects.real_data().filter(title__in=["Proovikirje", "Päris töö"])) == [real]
    assert "TEST" in unescape(
        client.get(reverse("matters:matter_detail", kwargs={"pk": test.pk})).content.decode()
    )


def test_a_specialist_has_no_test_data_box_and_a_forged_one_creates_real_work(
    lovable_is_source, specialist
):
    client = _client(specialist)
    assert 'name="is_test_data"' not in client.get(CREATE).content.decode()
    _create_through_the_form(client, "Võltsitud", is_test_data="on")
    assert Matter.objects.get(title="Võltsitud").data_class == MatterDataClass.REAL


def test_a_test_record_sends_nothing_out(lovable_is_source, department_head):
    from app.register_watch import outbound

    test = create_matter(
        title="Proovikirje",
        actor=department_head,
        reference_year=2026,
        data_class=MatterDataClass.TEST,
    )
    assert not outbound.may_send(test)
