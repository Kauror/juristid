"""Filing incoming material: the file-first way into a Matter.

The property most of these defend is atomicity. A rejected file must leave
nothing behind, because a Matter with half its documents looks like real work
and quietly isn't — and the person who finds it a week later has no way to tell
what was supposed to be there.
"""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from app.core.enums import Visibility
from app.documents.enums import DocumentRole
from app.documents.models import Document, DocumentVersion
from app.matters import intake_staging
from app.matters.intake import register_incoming, role_for, title_from_filename, validate_uploads
from app.matters.matter_create_services import set_matter_visibility
from app.matters.models import Matter
from app.matters.staging import MatterIntakeSession
from app.organisations.models import Organisation, OrganisationType
from app.search.services import search_matters
from tests import factories
from tests.refusals import refused

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.4 synthetic incoming draft"
XLSX = b"PK\x03\x04synthetic annex"
MSG = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1synthetic message"


def _file(name: str, content: bytes) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, content)


def _post(client, files, **fields):
    payload = {"visibility": Visibility.NORMAL, **fields}
    payload["uploads"] = files
    return client.post(reverse("matters:intake"), payload)


# -- the service -----------------------------------------------------------


def test_one_pdf_creates_a_matter_and_its_evidence(db, specialist) -> None:
    uploads = validate_uploads([_file("eelnou.pdf", PDF)])
    result = register_incoming(uploads=uploads, actor=specialist, owner=specialist)

    assert result.documents == 1
    document = Document.objects.get(matter=result.matter)
    assert document.role == DocumentRole.INCOMING_AUTHORITY
    version = document.current_version
    assert version.original_filename == "eelnou.pdf"
    assert version.mime_type == "application/pdf"
    assert version.size_bytes == len(PDF)
    assert len(version.sha256) == 64


def test_several_files_become_one_matter_and_several_documents(db, specialist) -> None:
    """A government envelope is a covering letter, a draft and annexes.

    Each keeps its own filename, type and checksum. Concatenating them would
    destroy exactly the per-file provenance that makes this evidence.
    """
    uploads = validate_uploads(
        [_file("kaaskiri.pdf", PDF), _file("eelnou.pdf", PDF), _file("lisa.xlsx", XLSX)]
    )
    result = register_incoming(uploads=uploads, actor=specialist)

    assert Matter.objects.count() == 1
    assert result.documents == 3
    names = set(
        DocumentVersion.objects.filter(document__matter=result.matter).values_list(
            "original_filename", flat=True
        )
    )
    assert names == {"kaaskiri.pdf", "eelnou.pdf", "lisa.xlsx"}


def test_an_email_is_recorded_as_an_email(db, specialist) -> None:
    """Recorded, not parsed. Reading .msg is Stage 2B; the bytes are evidence now."""
    uploads = validate_uploads([_file("kiri.msg", MSG)])
    result = register_incoming(uploads=uploads, actor=specialist)
    assert Document.objects.get(matter=result.matter).role == DocumentRole.ORIGINAL_EMAIL


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("kiri.msg", DocumentRole.ORIGINAL_EMAIL),
        ("kiri.eml", DocumentRole.ORIGINAL_EMAIL),
        ("KIRI.EML", DocumentRole.ORIGINAL_EMAIL),
        ("eelnou.pdf", DocumentRole.INCOMING_AUTHORITY),
        ("lisa.xlsx", DocumentRole.INCOMING_AUTHORITY),
    ],
)
def test_the_role_follows_the_file(filename: str, expected: str) -> None:
    assert role_for(filename) == expected


def test_the_title_falls_back_to_the_filename(db, specialist) -> None:
    uploads = validate_uploads([_file("pakendiseaduse_muutmise_eelnou.pdf", PDF)])
    result = register_incoming(uploads=uploads, actor=specialist)
    assert result.matter.title == "pakendiseaduse muutmise eelnou"


def test_the_derived_title_invents_no_meaning() -> None:
    """Mechanical on purpose: a confident wrong title is worse than an ugly one."""
    assert title_from_filename("eelnou_v3_FINAL.pdf") == "eelnou v3 FINAL"
    assert title_from_filename("") == "Saabunud materjal"


def test_an_explicit_title_wins(db, specialist) -> None:
    uploads = validate_uploads([_file("x.pdf", PDF)])
    result = register_incoming(uploads=uploads, title="Pakendiseaduse eelnõu", actor=specialist)
    assert result.matter.title == "Pakendiseaduse eelnõu"


def test_no_stage_is_invented(db, specialist) -> None:
    """A file arriving says nothing about where the external process stands."""
    uploads = validate_uploads([_file("x.pdf", PDF)])
    result = register_incoming(uploads=uploads, actor=specialist)
    assert result.matter.stage_id is None


def test_uploading_nothing_is_refused(db, specialist) -> None:
    with refused("Vali vähemalt üks fail."):
        validate_uploads([])


# -- the view --------------------------------------------------------------


def test_the_intake_page_needs_signing_in(client) -> None:
    assert client.get(reverse("matters:intake")).status_code == 302


def test_posting_a_pdf_creates_and_opens_the_matter(client, specialist) -> None:
    client.force_login(specialist)
    response = _post(client, [_file("eelnou.pdf", PDF)], title="Saabunud eelnõu")

    assert response.status_code == 302
    matter = Matter.objects.get(title="Saabunud eelnõu")
    assert response["Location"] == reverse("matters:matter_detail", kwargs={"pk": matter.pk})
    assert Document.objects.filter(matter=matter).count() == 1


def test_an_invalid_file_leaves_no_matter_behind(client, specialist) -> None:
    """The failure this whole module is shaped around.

    A Matter created before the files were checked would survive the rejection
    and look like real work with its documents missing.
    """
    client.force_login(specialist)
    before = Matter.objects.count()

    response = _post(client, [_file("eelnou.pdf", PDF), _file("virus.exe", b"MZ")])

    assert response.status_code == 400
    assert Matter.objects.count() == before
    assert Document.objects.count() == 0


def test_a_rejected_second_file_leaves_no_partial_matter(client, specialist) -> None:
    """Validation happens before any write, so file order cannot matter."""
    client.force_login(specialist)
    response = _post(client, [_file("bad.exe", b"MZ"), _file("ok.pdf", PDF)])
    assert response.status_code == 400
    assert Matter.objects.count() == 0
    assert DocumentVersion.objects.count() == 0


def test_a_received_date_left_out_is_unknown_not_today(client, specialist) -> None:
    """D-3 (AUD-010): the box *shows* today, but a POST without a date is a date
    nobody knows. This test used to assert the opposite — the view filled the
    gap with `timezone.localdate()` on the server, which `Uus teema` never did,
    and an invented arrival date is exactly the certainty AGENTS.md forbids
    manufacturing. The visible prefill is pinned in
    tests/test_matter_creation_use_case.py."""
    client.force_login(specialist)
    _post(client, [_file("x.pdf", PDF)], title="Täna saabunud")
    assert Matter.objects.get(title="Täna saabunud").received_date is None


def test_a_received_date_given_is_stored(client, specialist) -> None:
    client.force_login(specialist)
    today = timezone.localdate()
    _post(
        client,
        [_file("x.pdf", PDF)],
        title="Täna saabunud",
        received_date=f"{today.day}.{today.month}.{today.year}",
    )
    assert Matter.objects.get(title="Täna saabunud").received_date == today


def test_intake_files_material_as_normal_and_refuses_to_be_told_otherwise(
    client, specialist, reader
) -> None:
    """`Nähtavus` is gone from this form, and a crafted value reaches nothing.

    The form used to ask, on the argument that intake is where a restricted
    letter is *first* filed. The ordinary Teema product no longer asks who may
    see a Matter anywhere, so the field is deleted rather than hidden — and a
    POST carrying `visibility=RESTRICTED` binds to a form that never cleans it
    (docs/adr/0096 §3).
    """
    client.force_login(specialist)
    _post(
        client,
        [_file("salajane.pdf", PDF)],
        title="Piiratud saadetis",
        visibility=Visibility.RESTRICTED,
    )

    matter = Matter.objects.get(title="Piiratud saadetis")
    assert matter.visibility == Visibility.NORMAL
    assert Matter.objects.visible_to(reader).filter(pk=matter.pk).exists()


def test_incoming_evidence_downloads_only_for_the_authorized(
    client, specialist, reader, administrator
) -> None:
    client.force_login(specialist)
    # An owner, deliberately. A RESTRICTED Matter with nobody on it is invisible
    # even to whoever filed it, because restricted access follows participation
    # rather than authorship — correct, and worth not tripping over here.
    #
    # Restricted through the service afterwards rather than through the form,
    # which no longer asks: what is being tested is that a restricted Matter's
    # evidence is unreachable to an outsider, and that rule is untouched by the
    # control having gone (docs/adr/0096 §3).
    _post(
        client,
        [_file("salajane.pdf", PDF)],
        title="Piiratud saadetis",
        owner=specialist.pk,
    )
    set_matter_visibility(
        matter=Matter.objects.get(title="Piiratud saadetis"),
        visibility=Visibility.RESTRICTED,
        actor=specialist,
    )
    version = DocumentVersion.objects.get()

    assert client.get(reverse("documents:download", kwargs={"pk": version.pk})).status_code == 200

    # docs/adr/0181: a READER is authorized and downloads it; the outsider is an
    # administrator without a grant.
    client.force_login(reader)
    assert client.get(reverse("documents:download", kwargs={"pk": version.pk})).status_code == 200

    client.force_login(administrator)
    # 404 rather than 403: a 403 would confirm the file exists.
    assert client.get(reverse("documents:download", kwargs={"pk": version.pk})).status_code == 404


def test_the_sender_can_be_an_organisation_created_moments_ago(client, specialist) -> None:
    client.force_login(specialist)
    ministry = Organisation.objects.create(
        name="Regionaal- ja Põllumajandusministeerium",
        organisation_type=OrganisationType.MINISTRY,
    )
    _post(
        client, [_file("x.pdf", PDF)], title="Ministeeriumist", source_organisations=[ministry.pk]
    )
    assert list(Matter.objects.get(title="Ministeeriumist").source_organisations.all()) == [
        ministry
    ]


def test_the_new_matter_is_searchable_at_once(client, specialist) -> None:
    """No reindex step: the projection maintains itself on write."""
    client.force_login(specialist)
    _post(client, [_file("x.pdf", PDF)], title="Pakendiseaduse muutmise eelnõu")

    found = [
        result.matter.title for result in search_matters(query="Pakendiseaduse", user=specialist)
    ]
    assert "Pakendiseaduse muutmise eelnõu" in found


def test_the_dashboard_sees_it_immediately(client, specialist) -> None:
    from app.matters import dashboard

    client.force_login(specialist)
    before = dashboard.active_matters(specialist).count()
    _post(client, [_file("x.pdf", PDF)], title="Uus saadetis", owner=specialist.pk)
    after = dashboard.active_matters(specialist).count()
    assert after == before + 1


def test_the_documents_tab_shows_the_incoming_files(client, specialist) -> None:
    """The arriving files are on Dokumendid, not at the top of the Teema page.

    `SAABUNUD MATERJALID` used to be the first block a reader saw. The arriving
    document has a date and an author, so it belongs to the chronology and to
    the file workspace; a third copy of it above everything else pushed the
    question the page exists to answer below the fold (Teema redesign §3).
    """
    client.force_login(specialist)
    _post(client, [_file("eelnou.pdf", PDF), _file("lisa.xlsx", XLSX)], title="Saadetis")
    matter = Matter.objects.get(title="Saadetis")

    main = client.get(reverse("matters:matter_detail", kwargs={"pk": matter.pk})).content.decode()
    assert "Saabunud materjalid" not in main

    documents = client.get(
        reverse("matters:matter_documents", kwargs={"pk": matter.pk})
    ).content.decode()
    assert "eelnou.pdf" in documents
    assert "lisa.xlsx" in documents


def test_title_only_matter_creation_still_works(client, specialist) -> None:
    """The other entry path must not become file-first by accident."""
    client.force_login(specialist)
    response = client.post(reverse("matters:matter_create"), {"title": "Ainult pealkiri"})
    assert response.status_code == 302
    assert Matter.objects.filter(title="Ainult pealkiri").exists()


def test_saabunud_offers_the_intake_action(client, specialist) -> None:
    client.force_login(specialist)
    body = client.get(reverse("matters:inbox")).content.decode()
    assert "Lisa saabunud materjal" in body
    assert reverse("matters:intake") in body


def test_the_seeded_factories_are_untouched_by_intake(client, specialist) -> None:
    """Intake adds; it never rewrites what is already filed."""
    existing = factories.MatterFactory(owner=specialist)
    client.force_login(specialist)
    _post(client, [_file("x.pdf", PDF)], title="Uus")
    existing.refresh_from_db()
    assert existing.title


# -- one drawn form files one Teema (ENG-074, docs/adr/0112) ------------------


def _drawn_token(response) -> str:
    match = re.search(r'name="intake" value="([0-9a-f-]{36})"', response.content.decode())
    assert match, "every rendered Saabunud form carries its one-time token"
    return match.group(1)


def test_the_same_saabunud_form_posted_twice_files_one_teema(client, specialist) -> None:
    """A replayed, retried or double-sent POST is not a second arrival.

    The second submission of the same drawn form writes nothing — no second
    Teema, no second register number, no second document — and lands on the
    Teema the first one filed, saying why.
    """
    from app.matters.view_support import CREATE_FORM_ALREADY_SUBMITTED

    client.force_login(specialist)
    token = _drawn_token(client.get(reverse("matters:intake")))

    first = _post(client, [_file("kiri.pdf", PDF)], title="Saabunud kord", intake=token)
    second = _post(client, [_file("kiri.pdf", PDF)], title="Saabunud kord", intake=token)

    matter = Matter.objects.get(title="Saabunud kord")
    assert first.status_code == 302
    assert second.status_code == 302
    assert second["Location"] == first["Location"]
    assert second["Location"] == reverse("matters:matter_detail", kwargs={"pk": matter.pk})
    assert Matter.objects.filter(title="Saabunud kord").count() == 1
    assert Matter.objects.filter(reference_number__isnull=False).count() == 1
    assert Document.objects.filter(matter=matter).count() == 1
    shown = [str(m) for m in client.get(second["Location"]).context["messages"]]
    assert CREATE_FORM_ALREADY_SUBMITTED in shown


def test_a_saved_saabunud_form_replayed_after_the_sweeper_ran_files_nothing(
    client, specialist
) -> None:
    """The spent token outlives the scheduled sweep (docs/adr/0112 amendment).

    Before, the intake-sweeper deleted the consumed session within fifteen
    minutes, and the same drawn form posted again — Back, a retry — filed a
    second Teema with a second register number.
    """
    from app.matters.view_support import CREATE_FORM_ALREADY_SUBMITTED

    client.force_login(specialist)
    token = _drawn_token(client.get(reverse("matters:intake")))
    first = _post(client, [_file("kiri.pdf", PDF)], title="Hiljem uuesti", intake=token)
    MatterIntakeSession.objects.filter(pk=token).update(
        consumed_at=timezone.now() - timedelta(days=1),
        expires_at=timezone.now() - timedelta(hours=12),
    )
    intake_staging.sweep_stale_sessions()

    second = _post(client, [_file("kiri.pdf", PDF)], title="Hiljem uuesti", intake=token)

    assert second.status_code == 302
    assert second["Location"] == first["Location"]
    assert Matter.objects.filter(title="Hiljem uuesti").count() == 1
    assert Matter.objects.filter(reference_number__isnull=False).count() == 1
    shown = [str(m) for m in client.get(second["Location"]).context["messages"]]
    assert CREATE_FORM_ALREADY_SUBMITTED in shown


def test_another_persons_saabunud_token_reveals_nothing(
    client, specialist, other_specialist
) -> None:
    """A token is claimed only by its owner (`owned_by`), so a stranger's is no token.

    Posting somebody else's spent token neither lands on their Teema nor
    names it: it files the poster's own Teema, as a POST with no token would.
    """
    from app.matters.view_support import CREATE_FORM_ALREADY_SUBMITTED

    client.force_login(specialist)
    token = _drawn_token(client.get(reverse("matters:intake")))
    theirs = _post(client, [_file("kiri.pdf", PDF)], title="Sandra salajane", intake=token)
    their_matter = Matter.objects.get(title="Sandra salajane")
    assert theirs["Location"] == reverse("matters:matter_detail", kwargs={"pk": their_matter.pk})

    stranger = Client()
    stranger.force_login(other_specialist)
    mine = _post(stranger, [_file("kiri.pdf", PDF)], title="Minu oma", intake=token)

    assert mine.status_code == 302
    assert mine["Location"] != theirs["Location"]
    my_matter = Matter.objects.get(title="Minu oma")
    assert mine["Location"] == reverse("matters:matter_detail", kwargs={"pk": my_matter.pk})
    shown = stranger.get(mine["Location"])
    page = shown.content.decode()
    assert "Sandra salajane" not in page
    assert their_matter.display_reference not in page
    assert str(their_matter.pk) not in page
    assert CREATE_FORM_ALREADY_SUBMITTED not in [str(m) for m in shown.context["messages"]]
    # Their token is untouched: still consumed by their Teema.
    assert MatterIntakeSession.objects.get(pk=token).matter_id == their_matter.pk


def test_a_refused_saabunud_save_keeps_its_token(client, specialist) -> None:
    """The corrected save is protected by the same token, and still saves once."""
    client.force_login(specialist)
    token = _drawn_token(client.get(reverse("matters:intake")))

    refused_save = _post(client, [_file("virus.exe", b"MZ")], title="Parandatud", intake=token)
    assert refused_save.status_code == 400
    assert _drawn_token(refused_save) == token
    assert Matter.objects.count() == 0

    saved = _post(client, [_file("kiri.pdf", PDF)], title="Parandatud", intake=token)
    again = _post(client, [_file("kiri.pdf", PDF)], title="Parandatud", intake=token)
    assert saved.status_code == 302
    assert again["Location"] == saved["Location"]
    assert Matter.objects.filter(title="Parandatud").count() == 1


def test_two_drawn_saabunud_forms_file_two_teemad(client, specialist) -> None:
    """Per form, not per content: the same words from a new form are a new Teema."""
    client.force_login(specialist)
    for _ in range(2):
        token = _drawn_token(client.get(reverse("matters:intake")))
        assert (
            _post(client, [_file("kiri.pdf", PDF)], title="Kaks", intake=token).status_code == 302
        )
    assert Matter.objects.filter(title="Kaks").count() == 2


# -- a refusal keeps the files (app/documents/pending.py) ---------------------


def test_a_refused_saabunud_save_holds_its_files_for_the_corrected_save(client, specialist) -> None:
    """An impossible date refuses the save; the PDF is not thrown away with it.

    The refused page names the held file and carries its `pending` key, the
    file input is no longer `required` (the held file is the file), and the
    corrected save files the document without the file being chosen again.
    """
    client.force_login(specialist)
    token = _drawn_token(client.get(reverse("matters:intake")))

    refused_save = _post(
        client,
        [_file("ministeeriumi-kiri.pdf", PDF)],
        title="Hoitud fail",
        response_deadline="31.02.2026",
        intake=token,
    )
    assert refused_save.status_code == 400
    assert not Matter.objects.filter(title="Hoitud fail").exists()
    held = refused_save.context["held_files"]
    assert [item.filename for item in held] == ["ministeeriumi-kiri.pdf"]
    body = refused_save.content.decode()
    assert "ministeeriumi-kiri.pdf" in body
    assert f'name="pending" value="{held[0].key}"' in body
    file_input = re.search(r'<input[^>]*id="id_intake_files"[^>]*>', body)
    assert file_input is not None
    assert "required" not in file_input.group(0)

    saved = client.post(
        reverse("matters:intake"),
        {
            "title": "Hoitud fail",
            "response_deadline": "28.02.2026",
            "intake": token,
            "pending": [held[0].key],
        },
    )
    assert saved.status_code == 302
    matter = Matter.objects.get(title="Hoitud fail")
    documents = Document.objects.filter(matter=matter)
    assert documents.count() == 1
    assert DocumentVersion.objects.filter(document__matter=matter).count() == 1
    assert "ministeeriumi-kiri" in documents.get().title


def test_a_corrected_save_of_held_files_replayed_lands_on_its_teema(client, specialist) -> None:
    """The corrected save, posted again, is a replay — not «Vali vähemalt üks fail.».

    Its only files were the held ones, and the first save released them; the
    replay then named no file it could still have, and the file-count check
    refused it before the spent token was ever read, right after the Teema
    had been filed (2026-10-23 bug-bounty, V-02).
    """
    from app.matters.view_support import CREATE_FORM_ALREADY_SUBMITTED

    client.force_login(specialist)
    token = _drawn_token(client.get(reverse("matters:intake")))
    refused_save = _post(
        client,
        [_file("kiri.pdf", PDF)],
        title="Hoitud ja kaks korda",
        response_deadline="31.02.2026",
        intake=token,
    )
    assert refused_save.status_code == 400
    corrected = {
        "title": "Hoitud ja kaks korda",
        "response_deadline": "28.02.2026",
        "intake": token,
        "pending": [item.key for item in refused_save.context["held_files"]],
    }

    saved = client.post(reverse("matters:intake"), corrected)
    again = client.post(reverse("matters:intake"), corrected)

    assert saved.status_code == 302
    assert again.status_code == 302
    assert again["Location"] == saved["Location"]
    matter = Matter.objects.get(title="Hoitud ja kaks korda")
    assert Document.objects.filter(matter=matter).count() == 1
    shown = [str(m) for m in client.get(again["Location"]).context["messages"]]
    assert CREATE_FORM_ALREADY_SUBMITTED in shown
    assert "Vali vähemalt üks fail." not in shown


def test_a_refused_file_is_named_and_the_good_one_is_held(client, specialist) -> None:
    """One bad file among good ones: the bad one is named, the good one is kept."""
    client.force_login(specialist)
    response = _post(client, [_file("hea.pdf", PDF), _file("virus.exe", b"MZ")])

    assert response.status_code == 400
    assert [item.filename for item in response.context["held_files"]] == ["hea.pdf"]
    assert any("virus.exe" in str(m) for m in response.context["messages"])
    assert Matter.objects.count() == 0
